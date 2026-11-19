"""导入编排：受限解析 → 只读预览（含重复依据）→ 整批原子确认入库。

边界（Phase 2 子阶段）：

* **无 HTTP/API 路由、无网络、无队列、无 import_sessions 持久化**：本模块
  不保存任何服务端会话状态；预览与确认之间只靠 ``PreparedImport`` 里的
  HMAC 绑定/确认令牌；
* ``confirm`` / ``confirm_staged`` / ``cancel_staged`` **必须**由调用者显式传入
  ``confirmation_token``：先按私有绑定重算 token，再用 ``hmac.compare_digest``
  做恒定时间比较（supplied token、``PreparedImport`` token、重算 token 三者）；
  ``PreparedImport`` 构造时的格式检查**不等于安全性**，真正安全性来自 HMAC，
  因此**不声称**“无状态对象本身能防恶意 Python 调用”；
* 已验证的暂存确认在**执行 DB 整批创建之前**消费删除暂存明文：成功/DB 失败/
  异常均不留明文暂存；删除失败则不进入 DB 写入并返回固定安全错误；
* 预览只输出结构性索引、计数与固定安全码；重复依据按固定优先级
  account_id → jwt_sub → email 首次命中，**绝不以 access token 作为持久
  或数据库去重键**；
* 账户/密码器/预览异常统一映射为固定安全错误，不泄露 SQLite/cipher/原始
  异常文本；不捕获 ``KeyboardInterrupt``/``SystemExit`` 并改写；
* 公开对象/异常的 ``repr``、消息均不含候选、token、email、真实路径或原始
  JSON；本模块不写日志。
"""

from __future__ import annotations

import hmac
import re
from collections.abc import Iterable
from typing import Final, Protocol

from app.accounts.models import (
    AccountCandidate,
    DuplicateAccount,
    canonical_quota_snapshot,
)
from app.imports.adapters import parse_import
from app.imports.models import (
    DEFAULT_LIMITS,
    DUPLICATE_REASONS,
    ERROR_COMMIT_CONTRACT,
    ERROR_COMMIT_FAILED,
    ERROR_DUPLICATE_CONFLICT,
    ERROR_INVALID_OPAQUE_ID,
    ERROR_PREPARED_INVALID,
    ERROR_PREVIEW_EXPIRED,
    ERROR_PREVIEW_FAILED,
    ERROR_SELECTION_INVALID,
    ERROR_STAGED_DELETE_FAILED,
    ERROR_STAGING_REQUIRED,
    ImportCommitFailure,
    ImportCommitResult,
    ImportFailure,
    ImportKind,
    ImportLimits,
    ImportPreview,
    ParseMode,
    PreparedEntry,
    PreparedImport,
    PreviewRecord,
)
from app.imports.staging import LocalImportStaging, StagedImport

__all__ = [
    "BINDING_LABEL",
    "CANDIDATE_LABEL",
    "TOKEN_LABEL",
    "AccountServiceLike",
    "DigestCipherLike",
    "ImportService",
]

# 域标签固定：绑定摘要与确认令牌互相独立，且与 accounts 的 email 摘要不同域。
BINDING_LABEL: Final = "import.binding"
TOKEN_LABEL: Final = "import.confirmation"
CANDIDATE_LABEL: Final = "import.candidate"

_BINDING_VERSION: Final = "import-v1"
_SEPARATOR: Final = "\x1f"
_SAFE_DIGEST: Final = re.compile(r"^[0-9a-f]{64}$")


class AccountServiceLike(Protocol):
    """导入所需的账户层最小接口（只读查重 + 整批原子创建）。"""

    def preview_duplicate_bases(
        self, candidates: Iterable[AccountCandidate]
    ) -> tuple[str | None, ...]: ...

    def create_accounts(
        self,
        candidates: Iterable[AccountCandidate],
        *,
        actor: str = "admin",
        ip: str | None = None,
    ) -> tuple[str, ...]: ...


class DigestCipherLike(Protocol):
    """只用密钥化摘要（不暴露 key、不做加解密）。"""

    def sealed_digest(self, value: str, label: str) -> str: ...


class ImportService:
    """无状态导入服务：预览返回公开摘要，确认时再整体校验绑定。"""

    __slots__ = ("_accounts", "_cipher", "_limits", "_staging")

    def __init__(
        self,
        account_service: AccountServiceLike,
        cipher: DigestCipherLike,
        *,
        limits: ImportLimits = DEFAULT_LIMITS,
        staging: LocalImportStaging | None = None,
    ) -> None:
        if not all(
            callable(getattr(account_service, name, None))
            for name in ("preview_duplicate_bases", "create_accounts")
        ):
            raise ValueError("account_service 不符合导入所需的账户接口")
        if not callable(getattr(cipher, "sealed_digest", None)):
            raise ValueError("cipher 必须提供 sealed_digest")
        if not isinstance(limits, ImportLimits):
            raise ValueError("limits 必须是 ImportLimits")
        if staging is not None and not isinstance(staging, LocalImportStaging):
            raise ValueError("staging 必须是 LocalImportStaging")
        self._accounts = account_service
        self._cipher = cipher
        self._limits = limits
        self._staging = staging

    def __repr__(self) -> str:
        return (
            f"ImportService(max_bytes={self._limits.max_bytes}, "
            f"staging={self._staging is not None})"
        )

    # ---------------------------------------------------------------- 预览
    def prepare_bytes(
        self,
        data: object,
        kind: ImportKind,
        mode: ParseMode = ParseMode.AUTO,
    ) -> tuple[ImportPreview, PreparedImport]:
        """纯内存预览：返回 (公开预览, 私有准备)。不涉及文件。"""
        result = parse_import(
            data,
            ImportKind.parse(kind),
            ParseMode.parse(mode),
            self._limits,
        )
        return self._build(result, staged_id=None)

    def prepare_staged(
        self,
        staged: StagedImport | str,
        kind: ImportKind,
        mode: ParseMode = ParseMode.AUTO,
    ) -> tuple[ImportPreview, PreparedImport]:
        """安全读取暂存文件并生成准备结果；确认/取消成功前不删除暂存。

        ``kind``/``mode`` 解析、读取、解析、预览与密码器异常都在删除保护内：
        **任何异常都消费删除暂存**（避免明文残留），然后原样传播异常。
        """
        staging = self._require_staging()
        opaque_id = self._opaque_id(staged)
        try:
            resolved_kind = ImportKind.parse(kind)
            resolved_mode = ParseMode.parse(mode)
            data = staging.read(opaque_id)
            result = parse_import(data, resolved_kind, resolved_mode, self._limits)
            return self._build(result, staged_id=opaque_id)
        except BaseException:
            # 解析/读取/预览/密码器异常都立即删除暂存，避免残留。
            self._discard_staged_quietly(opaque_id)
            raise

    # ---------------------------------------------------------------- 确认
    def confirm(
        self,
        prepared: PreparedImport,
        selected_indexes: Iterable[int] | None = None,
        *,
        confirmation_token: str,
        actor: str = "admin",
        ip: str | None = None,
    ) -> ImportCommitResult:
        """确认入库：默认选全部 valid；重校验绑定+令牌后整批原子创建。

        ``confirmation_token`` 必须由调用者显式传入（预览对象的 token），与
        ``PreparedImport`` 内的 token 及由私有绑定重算的 token 做恒定时间比较。
        若该准备对象带暂存文件（``staged_id``），验证通过后**立即**删除暂存明文
        （在 DB 写入之前）；纯内存准备的确认不触碰文件。
        """
        if not isinstance(prepared, PreparedImport):
            raise ImportCommitFailure(ERROR_PREPARED_INVALID)
        self._verify(prepared, confirmation_token)
        if prepared.staged_id is not None:
            # 已验证的暂存确认：先删明文暂存，再校验选择并写库。
            # 这样成功 / 选择非法 / DB 失败 / 异常均不留明文暂存。
            self._consume_staged(prepared.staged_id)
        chosen = self._resolve_selection(prepared, selected_indexes)
        entries = {entry.index: entry for entry in prepared.entries}
        candidates = tuple(entries[index].candidate for index in chosen)
        try:
            local_ids = self._accounts.create_accounts(candidates, actor=actor, ip=ip)
        except DuplicateAccount:
            raise ImportCommitFailure(ERROR_DUPLICATE_CONFLICT) from None
        except ImportCommitFailure:
            raise
        except Exception:
            # 任何写入/加密/约束异常：账户层已整批回滚，只回固定安全错误。
            raise ImportCommitFailure(ERROR_COMMIT_FAILED) from None
        if type(local_ids) is not tuple or len(local_ids) != len(chosen):
            # 账户层已提交成功：固定错误，但**不**误称“未写入”。
            raise ImportCommitFailure(ERROR_COMMIT_CONTRACT)
        return ImportCommitResult(
            created=len(chosen),
            selected=len(chosen),
            created_indexes=chosen,
            skipped_duplicate=prepared.duplicate_count,
            skipped_invalid=prepared.invalid_count,
        )

    def confirm_staged(
        self,
        prepared: PreparedImport,
        selected_indexes: Iterable[int] | None = None,
        *,
        confirmation_token: str,
        actor: str = "admin",
        ip: str | None = None,
    ) -> ImportCommitResult:
        """暂存导入确认：验证绑定+令牌，删除暂存后再整批原子入库。"""
        if not isinstance(prepared, PreparedImport) or prepared.staged_id is None:
            raise ImportCommitFailure(ERROR_STAGING_REQUIRED)
        return self.confirm(
            prepared,
            selected_indexes,
            confirmation_token=confirmation_token,
            actor=actor,
            ip=ip,
        )

    def cancel_staged(
        self, prepared: PreparedImport, *, confirmation_token: str
    ) -> bool:
        """取消暂存导入：**先**验证绑定+令牌，通过后才删除暂存文件。

        返回 ``True`` 表示本次删除了文件；``False`` 是明确结果，表示文件
        已不存在/非普通文件（未删除任何内容，不伪装已删除）。删除本身失败
        （I/O 错误）一律返回固定安全错误，不默默吞掉。
        """
        if not isinstance(prepared, PreparedImport) or prepared.staged_id is None:
            raise ImportCommitFailure(ERROR_STAGING_REQUIRED)
        self._verify(prepared, confirmation_token)
        staging = self._require_staging()
        try:
            return bool(staging.remove(prepared.staged_id))
        except ImportFailure:
            raise ImportCommitFailure(ERROR_STAGED_DELETE_FAILED) from None
        except Exception:
            raise ImportCommitFailure(ERROR_STAGED_DELETE_FAILED) from None

    # ---------------------------------------------------------------- 内部
    def _build(
        self, result, staged_id: str | None
    ) -> tuple[ImportPreview, PreparedImport]:
        candidates = tuple(item.candidate for item in result.candidates)
        bases = self._preview_bases(candidates)

        source_type = result.source_type
        entries: list[PreparedEntry] = []
        records: list[PreviewRecord] = []
        for item, basis in zip(result.candidates, bases):
            state = "duplicate" if basis is not None else "valid"
            entries.append(
                PreparedEntry(
                    index=item.index,
                    state=state,
                    source_type=item.source_type,
                    reason=basis,
                    path=item.path,
                    candidate=item.candidate,
                    warnings=item.warnings,
                    discarded_field_count=item.discarded_field_count,
                )
            )
            records.append(
                PreviewRecord(
                    index=item.index,
                    path=item.path,
                    state=state,
                    source_type=item.source_type,
                    reason=basis,
                    warnings=item.warnings,
                    discarded_field_count=item.discarded_field_count,
                )
            )
        for item in result.invalid:
            entries.append(
                PreparedEntry(
                    index=item.index,
                    state="invalid",
                    source_type=source_type,
                    reason=item.code,
                    path=item.path,
                )
            )
            records.append(
                PreviewRecord(
                    index=item.index,
                    path=item.path,
                    state="invalid",
                    source_type=source_type,
                    reason=item.code,
                    warnings=(),
                    discarded_field_count=0,
                )
            )
        entries.sort(key=lambda entry: entry.index)
        records.sort(key=lambda record: record.index)

        warning_counts: dict[str, int] = {}
        discarded = 0
        unknown = 0
        for item in result.candidates:
            for code in item.warnings:
                warning_counts[code] = warning_counts.get(code, 0) + 1
            discarded += item.discarded_field_count
            unknown += item.unknown_discarded_count

        duplicate_count = sum(1 for basis in bases if basis is not None)
        binding = self._binding(
            result.kind, result.mode, staged_id, entries, ERROR_PREVIEW_FAILED
        )
        token = self._sealed_digest(binding, TOKEN_LABEL, ERROR_PREVIEW_FAILED)
        preview = ImportPreview(
            source_type=source_type,
            kind=result.kind,
            mode=result.mode,
            total=len(records),
            valid=len(candidates) - duplicate_count,
            duplicate=duplicate_count,
            invalid=result.invalid_count,
            records=tuple(records),
            confirmation_token=token,
            warnings=tuple(sorted(warning_counts)),
            warning_count=sum(warning_counts.values()),
            discarded_field_count=discarded,
            unknown_discarded_count=unknown,
            skipped=result.skipped,
        )
        prepared = PreparedImport(
            kind=result.kind,
            mode=result.mode,
            binding=binding,
            confirmation_token=token,
            entries=tuple(entries),
            staged_id=staged_id,
        )
        return preview, prepared

    def _binding(
        self,
        kind: ImportKind,
        mode: ParseMode,
        staged_id: str | None,
        entries: Iterable[PreparedEntry],
        failure_code: str = ERROR_PREVIEW_FAILED,
    ) -> str:
        parts = [_BINDING_VERSION, kind.value, mode.value, staged_id or "-"]
        for entry in entries:
            digest = (
                self._candidate_digest(entry.candidate, failure_code)
                if entry.candidate is not None
                else "-"
            )
            parts.append(
                f"{entry.index}|{entry.state}|{entry.reason or '-'}|"
                f"{entry.source_type.value}|{digest}"
            )
        return self._sealed_digest(
            _SEPARATOR.join(parts), BINDING_LABEL, failure_code
        )

    def _candidate_digest(
        self, candidate: AccountCandidate, failure_code: str = ERROR_PREVIEW_FAILED
    ) -> str:
        quota = canonical_quota_snapshot(candidate.quota_snapshot) or ""
        parts = (
            candidate.source_type.value,
            candidate.access_token,
            candidate.refresh_token or "",
            candidate.id_token or "",
            candidate.email or "",
            candidate.password or "",
            candidate.totp_secret or "",
            candidate.account_id or "",
            candidate.plan_type or "",
            "1" if candidate.disabled else "0",
            candidate.quota_reset_at or "",
            quota,
        )
        return self._sealed_digest(_SEPARATOR.join(parts), CANDIDATE_LABEL, failure_code)

    def _sealed_digest(self, value: str, label: str, failure_code: str) -> str:
        """密码器异常一律映射为固定安全错误，不泄露原始异常文本。"""
        try:
            digest = self._cipher.sealed_digest(value, label)
        except ImportFailure:
            raise
        except Exception:
            raise ImportCommitFailure(failure_code) from None
        if not isinstance(digest, str) or _SAFE_DIGEST.fullmatch(digest) is None:
            raise ImportCommitFailure(failure_code)
        return digest

    def _preview_bases(
        self, candidates: tuple[AccountCandidate, ...]
    ) -> tuple[str | None, ...]:
        """只读查重；账户层/数据库异常固定为安全错误（不泄露异常文本）。"""
        if not candidates:
            return ()
        try:
            bases = tuple(self._accounts.preview_duplicate_bases(candidates))
        except ImportFailure:
            raise
        except Exception:
            raise ImportCommitFailure(ERROR_PREVIEW_FAILED) from None
        if len(bases) != len(candidates) or any(
            basis is not None and basis not in DUPLICATE_REASONS for basis in bases
        ):
            # 契约不符：不属于“写入失败”，也绝不回传 basis 之外的内容。
            raise ImportCommitFailure(ERROR_PREVIEW_FAILED)
        return bases

    def _verify(self, prepared: PreparedImport, supplied_token: object) -> None:
        """恒定时间校验：重算 token、准备对象 token、调用者 token 三者。"""
        if not isinstance(supplied_token, str) or not supplied_token:
            raise ImportCommitFailure(ERROR_PREPARED_INVALID)
        expected = self._binding(
            prepared.kind,
            prepared.mode,
            prepared.staged_id,
            prepared.entries,
            ERROR_PREVIEW_EXPIRED,
        )
        token = self._sealed_digest(expected, TOKEN_LABEL, ERROR_PREVIEW_EXPIRED)
        binding_ok = hmac.compare_digest(expected, prepared.binding)
        prepared_token_ok = hmac.compare_digest(token, prepared.confirmation_token)
        supplied_ok = hmac.compare_digest(token, supplied_token)
        if not (binding_ok and prepared_token_ok and supplied_ok):
            raise ImportCommitFailure(ERROR_PREVIEW_EXPIRED)

    @staticmethod
    def _resolve_selection(
        prepared: PreparedImport,
        selected_indexes: Iterable[int] | None,
    ) -> tuple[int, ...]:
        valid = {entry.index for entry in prepared.valid_entries}
        if selected_indexes is None:
            chosen = tuple(sorted(valid))
        else:
            if isinstance(selected_indexes, (str, bytes, bytearray)):
                raise ImportCommitFailure(ERROR_SELECTION_INVALID)
            try:
                raw = tuple(selected_indexes)
            except TypeError:
                raise ImportCommitFailure(ERROR_SELECTION_INVALID) from None
            seen: set[int] = set()
            picked: list[int] = []
            for value in raw:
                # 只接受真正的 int：bool/float/字符串等一律拒绝。
                if type(value) is not int or value < 0:
                    raise ImportCommitFailure(ERROR_SELECTION_INVALID)
                if value in seen or value not in valid:
                    raise ImportCommitFailure(ERROR_SELECTION_INVALID)
                seen.add(value)
                picked.append(value)
            chosen = tuple(sorted(picked))
        if not chosen:
            raise ImportCommitFailure(ERROR_SELECTION_INVALID)
        return chosen

    def _require_staging(self) -> LocalImportStaging:
        if self._staging is None:
            raise ImportCommitFailure(ERROR_STAGING_REQUIRED)
        return self._staging

    @staticmethod
    def _opaque_id(staged: StagedImport | str) -> str:
        if isinstance(staged, StagedImport):
            return staged.opaque_id
        if isinstance(staged, str):
            return staged
        raise ImportFailure(ERROR_INVALID_OPAQUE_ID)

    def _consume_staged(self, opaque_id: str) -> None:
        """已验证的暂存确认：进入 DB 写入前删除明文。

        删除本身失败（I/O 异常）一律返回固定安全错误并且**不进入 DB 写入**；
        ``remove`` 返回 False 表示文件已不存在（无明文残留），可以继续。
        """
        staging = self._require_staging()
        try:
            staging.remove(opaque_id)
        except ImportFailure:
            raise ImportCommitFailure(ERROR_STAGED_DELETE_FAILED) from None
        except Exception:
            raise ImportCommitFailure(ERROR_STAGED_DELETE_FAILED) from None

    def _discard_staged_quietly(self, opaque_id: str | None) -> None:
        """准备失败时的**尽力**清理。

        仅用于 :meth:`prepare_staged` 已经要抛出的异常场景，不能掩盖原始错误；
        删除不成功时由启动/每次暂存前的 TTL 清理兑底。确认/取消路径不使用本方法。
        """
        if self._staging is None or not isinstance(opaque_id, str):
            return
        try:
            self._staging.remove(opaque_id)
        except Exception:
            return
