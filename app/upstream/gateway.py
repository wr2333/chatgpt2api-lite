"""生成编排：选账号 → 并发闸门 → 真实 adapter → 媒体落盘。

* 所有阻塞调用都在请求线程（FastAPI 线程池）内完成，不占事件循环；
* SQLite 连接在调用线程内打开/关闭（``check_same_thread=True`` 约束）；
* 账号失败自动切换下一个候选账号，最多 ``upstream_max_attempts`` 次；
* 401/403 先强制刷新一次 refresh token，再失败才标记 ``error``；
* 额度为 0 标记 ``quota_exhausted`` 并换号；内容策略拒绝直接返回客户端；
* 结果 bytes 只交给 :class:`app.media.service.MediaService`，不在此拼 URL。
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from app.config import Paths, Settings
from app.db import connect
from app.images.catalog import ResolvedEdit, ResolvedGeneration
from app.media.models import StoredImage
from app.media.service import MediaService
from app.runtime_settings.service import RuntimeSettingsService
from app.upstream.accounts import UpstreamAccounts
from app.upstream.adapter import ChatGPTImageAdapter
from app.upstream.errors import (
    NO_AVAILABLE_ACCOUNT,
    QUEUE_FULL,
    UpstreamContentPolicy,
    UpstreamError,
    UpstreamInvalidAccount,
    UpstreamNoImage,
    UpstreamNoQuota,
)
from app.upstream.models import plan_type_for_model
from app.upstream.runtime import open_accounts
from app.upstream.slots import GATE

__all__ = ["GenerationOutcome", "ImageGateway"]

@dataclass(frozen=True, slots=True)
class GenerationOutcome:
    """一次成功生成：媒体记录 + 原始 bytes + 稳定媒体 URL + 实际账号。"""

    images: tuple[StoredImage, ...]
    payloads: tuple[bytes, ...]
    urls: tuple[str, ...]
    account_id: str


class UpstreamUnavailable(UpstreamError):
    """没有可用账号（全部禁用/无额度/凭据不可用）。"""

    code = NO_AVAILABLE_ACCOUNT


class ImageGateway:
    """把已校验契约变成真实图片并落盘（每次请求构造一次）。"""

    def __init__(
        self,
        paths: Paths,
        settings: Settings,
        *,
        conn_factory=connect,
    ) -> None:
        self._paths = paths
        self._settings = settings
        self._conn_factory = conn_factory

    # ---------------------------------------------------------------- 对外
    def generate(
        self,
        contract: ResolvedGeneration,
        *,
        progress=None,
    ) -> GenerationOutcome:
        return self._execute("generate", contract, progress)

    def edit(self, contract: ResolvedEdit, *, progress=None) -> GenerationOutcome:
        return self._execute("edit", contract, progress)

    # ---------------------------------------------------------------- 编排
    def _execute(
        self,
        mode: str,
        contract: ResolvedGeneration | ResolvedEdit,
        progress=None,
    ) -> GenerationOutcome:
        """``n>1`` 时按参考项目并行生成：每张图一个独立任务/账号。"""
        wanted = max(1, int(contract.n))
        if wanted <= 1:
            return self._execute_single(mode, contract, progress)
        single = replace(contract, n=1)
        results: list[GenerationOutcome] = []
        errors: list[BaseException] = []
        with ThreadPoolExecutor(max_workers=wanted) as pool:
            futures = [
                pool.submit(self._execute_single, mode, single, progress)
                for _ in range(wanted)
            ]
            for future in futures:
                try:
                    results.append(future.result())
                except BaseException as exc:
                    errors.append(exc)
        if errors:
            self._discard_outcomes(results)
            raise errors[0]
        if not results:
            raise UpstreamUnavailable()
        return GenerationOutcome(
            images=tuple(image for outcome in results for image in outcome.images),
            payloads=tuple(payload for outcome in results for payload in outcome.payloads),
            urls=tuple(url for outcome in results for url in outcome.urls),
            account_id=results[0].account_id,
        )

    def _execute_single(
        self,
        mode: str,
        contract: ResolvedGeneration | ResolvedEdit,
        progress=None,
    ) -> GenerationOutcome:
        conn = self._conn_factory(self._paths.db_path)
        try:
            accounts = self._accounts(conn)
            runtime = RuntimeSettingsService(conn).resolve()
            plan_type = plan_type_for_model(contract.entry.id)
            candidates = accounts.candidate_ids(
                plan_type=plan_type, strategy=runtime.routing_strategy
            )
            if not candidates:
                raise UpstreamUnavailable()
            limit = runtime.queue_max_concurrency
            wait_seconds = runtime.queue_max_wait_seconds
            retry_after = runtime.queue_retry_after_seconds
            media = MediaService(
                conn,
                media_dir=self._paths.media_dir,
                result_max_bytes=self._settings.result_max_bytes,
                base_url=self._settings.base_url,
            )

            account_id = GATE.acquire(
                candidates,
                limit=limit,
                wait_seconds=wait_seconds,
                per_account_limit=max(
                    1, int(self._settings.image_account_concurrency)
                ),
            )
            if account_id is None:
                error = UpstreamError(QUEUE_FULL, retry_after=retry_after)
                raise error
            held_account_id: str | None = account_id
            try:
                attempts = min(
                    len(candidates), max(1, int(self._settings.upstream_max_attempts))
                )
                tried: set[str] = set()
                last_error: BaseException | None = None
                for index in range(attempts):
                    candidate = held_account_id
                    if candidate is None:
                        raise UpstreamError(QUEUE_FULL, retry_after=retry_after)
                    tried.add(candidate)
                    outcome, last_error = self._try_account(
                        accounts, media, mode, contract, candidate, progress
                    )
                    if outcome is not None:
                        return outcome
                    if index + 1 < attempts:
                        GATE.release(held_account_id)
                        held_account_id = None
                        remaining = [item for item in candidates if item not in tried]
                        acquired = GATE.acquire(
                            remaining,
                            limit=limit,
                            wait_seconds=wait_seconds,
                            per_account_limit=max(
                                1, int(self._settings.image_account_concurrency)
                            ),
                        )
                        if acquired is None:
                            raise UpstreamError(QUEUE_FULL, retry_after=retry_after)
                        held_account_id = acquired
                if isinstance(last_error, UpstreamContentPolicy):
                    raise last_error
                if isinstance(last_error, UpstreamError):
                    raise last_error
                raise UpstreamUnavailable()
            finally:
                if held_account_id is not None:
                    GATE.release(held_account_id)
        finally:
            conn.close()

    def _try_account(
        self,
        accounts: UpstreamAccounts,
        media: MediaService,
        mode: str,
        contract: ResolvedGeneration | ResolvedEdit,
        account_id: str,
        progress=None,
    ) -> tuple[GenerationOutcome | None, BaseException | None]:
        """尝试单个账号；返回 ``(成功结果, None)`` 或 ``(None, 最后错误)``。"""
        last_error: BaseException | None = None
        for refresh_attempt in (0, 1):
            try:
                try:
                    snapshot = accounts.quota(account_id)
                except UpstreamError:
                    raise
                except Exception:
                    accounts.record_failure(account_id, error_code="upstream_error")
                    return None, UpstreamError()
                quota = int(snapshot.get("quota") or 0)
                if quota == 0:
                    accounts.record_failure(
                        account_id,
                        quota_exhausted=True,
                        error_code="insufficient_quota",
                    )
                    return None, UpstreamNoQuota()
                if progress is not None:
                    try:
                        progress(f"account:{account_id}")
                    except Exception:
                        pass
                adapter = ChatGPTImageAdapter(
                    accounts,
                    poll_timeout_seconds=self._settings.upstream_poll_timeout_seconds,
                    sse_cap_seconds=self._settings.upstream_timeout_seconds,
                    remove_conversation=self._settings.upstream_remove_conversation,
                    progress=progress,
                )
                timeout = float(self._settings.upstream_timeout_seconds)
                result = (
                    adapter.generate(contract, account_id=account_id, timeout=timeout)
                    if mode == "generate"
                    else adapter.edit(contract, account_id=account_id, timeout=timeout)
                )
                stored = tuple(
                    media.store_result(image.data, account_id=account_id)
                    for image in result.images
                )
                urls = tuple(media.build_public_url(item.id) for item in stored)
                accounts.record_success(account_id)
                try:
                    accounts.quota(account_id, max_age_seconds=0)
                except Exception:
                    pass
                return (
                    GenerationOutcome(
                        images=stored,
                        payloads=tuple(image.data for image in result.images),
                        urls=urls,
                        account_id=account_id,
                    ),
                    None,
                )
            except UpstreamContentPolicy as exc:
                return None, exc
            except UpstreamInvalidAccount as exc:
                last_error = exc
                if refresh_attempt == 0:
                    try:
                        accounts.force_refresh(account_id)
                        continue
                    except UpstreamError:
                        accounts.record_failure(
                            account_id,
                            invalid=True,
                            error_code="upstream_auth_failed",
                        )
                        return None, exc
                accounts.record_failure(
                    account_id,
                    invalid=True,
                    error_code="upstream_auth_failed",
                )
                return None, exc
            except UpstreamNoQuota as exc:
                accounts.record_failure(
                    account_id,
                    quota_exhausted=True,
                    error_code="insufficient_quota",
                )
                return None, exc
            except UpstreamNoImage as exc:
                accounts.record_failure(account_id, error_code="no_image_generated")
                return None, exc
            except UpstreamError as exc:
                accounts.record_failure(account_id, error_code=exc.code)
                return None, exc
        return None, last_error

    # ---------------------------------------------------------------- 内部
    def _accounts(self, conn: sqlite3.Connection) -> UpstreamAccounts:
        return open_accounts(conn, self._paths, self._settings)

    def _discard_outcomes(self, outcomes: list[GenerationOutcome]) -> None:
        if not outcomes:
            return
        conn = self._conn_factory(self._paths.db_path)
        try:
            media = MediaService(
                conn,
                media_dir=self._paths.media_dir,
                result_max_bytes=self._settings.result_max_bytes,
                base_url=self._settings.base_url,
            )
            for outcome in outcomes:
                for image in outcome.images:
                    try:
                        media.delete_result(image.id)
                    except Exception:
                        continue
        finally:
            conn.close()

