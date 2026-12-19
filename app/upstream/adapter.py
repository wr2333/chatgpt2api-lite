"""真实上游图片适配器：把已校验契约转换成 ChatGPT 图片会话并取回 bytes。

* 只依赖 :class:`app.upstream.accounts.UpstreamAccounts` 拿凭据与客户端；
* 生成/编辑共用同一条链路：上传引用图 → sentinel/conduit → SSE → 轮询 → 下载；
* ``mask`` 作为额外的引用图上传，并在提示词中说明用途（上游没有独立 mask 参数）；
* 返回 :class:`app.images.models.ImageResult`（只有 bytes 与可选 revised_prompt），
  落盘与稳定媒体 URL 由 :mod:`app.upstream.gateway` 交给媒体服务处理；
* 所有失败折叠成 :mod:`app.upstream.errors` 的固定分类，不上抛上游原文。
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Callable, Final

from app.images.catalog import ResolvedEdit, ResolvedGeneration
from app.images.mask import compose_mask, transcode_image
from app.images.models import (
    INVALID_IMAGE,
    MAX_RESULT_IMAGE_BYTES,
    GeneratedImage,
    ImageContractError,
    ImageInput,
    ImageResult,
)
from app.upstream.accounts import UpstreamAccounts
from app.upstream.client import (
    build_image_prompt,
    is_content_policy_message,
    is_model_text_reply,
    upstream_model_for,
)
from app.upstream.errors import (
    UpstreamContentPolicy,
    UpstreamError,
    UpstreamNoImage,
    UpstreamTimeout,
)

__all__ = ["ChatGPTImageAdapter"]

_MIN_BUDGET_SECONDS: Final = 15.0


def _remaining(deadline: float) -> float:
    return deadline - time.monotonic()


class ChatGPTImageAdapter:
    """实现 :class:`app.images.adapter.UpstreamImageAdapter` 协议的真实适配器。"""

    def __init__(
        self,
        accounts: UpstreamAccounts,
        *,
        poll_timeout_seconds: float = 240.0,
        sse_cap_seconds: float = 300.0,
        remove_conversation: bool = True,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self._accounts = accounts
        self._poll_timeout = max(30.0, float(poll_timeout_seconds))
        self._sse_cap = max(30.0, float(sse_cap_seconds))
        self._remove_conversation = bool(remove_conversation)
        self._progress = progress

    def _report(self, step: str) -> None:
        if self._progress is None:
            return
        try:
            self._progress(step)
        except Exception:
            return

    # ---------------------------------------------------------------- 协议实现
    def generate(
        self,
        contract: ResolvedGeneration,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> ImageResult:
        prompt = build_image_prompt(
            contract.prompt, contract.size, contract.quality,
            background=contract.background,
        )
        wanted = max(1, int(contract.n))
        images: list[bytes] = []
        for _ in range(wanted):
            payloads = self._render(
                prompt,
                (),
                account_id=account_id,
                timeout=timeout,
                upstream_model=upstream_model_for(contract.entry.id),
            )
            images.extend(payloads)
            if len(images) >= wanted:
                break
        return _to_result(
            images[:wanted], contract.prompt,
            output_format=contract.output_format,
            output_compression=contract.output_compression,
        )

    def edit(
        self,
        contract: ResolvedEdit,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> ImageResult:
        prompt = build_image_prompt(
            contract.prompt, contract.size, contract.quality,
            background=contract.background,
        )
        inputs: list[ImageInput] = list(contract.images)
        if contract.mask is not None:
            first = inputs[0]
            composed = compose_mask(first.data, contract.mask.data)
            if len(composed) > MAX_RESULT_IMAGE_BYTES:
                raise ImageContractError(INVALID_IMAGE)
            # Composition can expand beyond the 8 MiB public input limit; it is
            # still a trusted in-memory upload and is bounded by result limits.
            inputs[0] = SimpleNamespace(
                data=composed,
                filename=first.filename or "image.png",
                mime="image/png",
            )  # type: ignore[assignment]
            prompt = prompt + chr(10) * 2 + (
                "第一张图的透明区域代表需要修改，不透明区域保持原样；"
                "其余参考图不作为蒙版。"
            )
        wanted = max(1, int(contract.n))
        images: list[bytes] = []
        for _ in range(wanted):
            payloads = self._render(
                prompt,
                tuple(inputs),
                account_id=account_id,
                timeout=timeout,
                upstream_model=upstream_model_for(contract.entry.id),
            )
            images.extend(payloads)
            if len(images) >= wanted:
                break
        return _to_result(
            images[:wanted], contract.prompt,
            output_format=contract.output_format,
            output_compression=contract.output_compression,
        )

    # ---------------------------------------------------------------- 单次渲染
    def _render(
        self,
        prompt: str,
        inputs: tuple[ImageInput, ...],
        *,
        account_id: str,
        timeout: float,
        upstream_model: str,
    ) -> list[bytes]:
        deadline = time.monotonic() + max(_MIN_BUDGET_SECONDS, float(timeout))

        def step_timeout(default: float) -> float:
            remaining = _remaining(deadline)
            if remaining <= 0:
                raise UpstreamTimeout()
            return min(default, max(1.0, remaining))

        creds = self._accounts.ensure_fresh(account_id)
        client = self._accounts.client(creds.access_token, account_id=account_id)
        conversation_id = ""
        try:
            references: list[dict[str, object]] = []
            if inputs:
                self._report("uploading")
            for index, item in enumerate(inputs, start=1):
                filename = item.filename or f"image_{index}.png"
                references.append(
                    client.upload_image(
                        item.data, filename, timeout=step_timeout(120.0)
                    )
                )
            self._report("bootstrapping")
            _, conduit_token = client.prepare(
                upstream_model=upstream_model,
                prompt=prompt,
                timeout=step_timeout(60.0),
            )
            self._report("generating")
            response = client.start_image_generation(
                prompt,
                upstream_model=upstream_model,
                references=references,  # type: ignore[arg-type]
                conduit_token=conduit_token,
                timeout=step_timeout(300.0),
            )
            scan = client.scan_stream(
                response,
                hard_cap_seconds=min(self._sse_cap, step_timeout(self._sse_cap)),
            )
            conversation_id = scan.conversation_id
            if conversation_id:
                self._report(f"conversation:{conversation_id}")
            file_ids = list(scan.file_ids)
            sediment_ids = list(scan.sediment_ids)
            if not file_ids and not sediment_ids:
                task_error = (
                    client.query_backend_tasks(conversation_id)
                    if conversation_id
                    else ""
                )
                if (
                    scan.blocked
                    or is_content_policy_message(scan.message)
                    or is_content_policy_message(task_error)
                ):
                    raise UpstreamContentPolicy()
                if not conversation_id:
                    raise UpstreamNoImage()
                poll_timeout = self._poll_timeout
                if is_model_text_reply(scan.message) or task_error:
                    poll_timeout = max(poll_timeout, 300.0)
                self._report("polling")
                file_ids, sediment_ids = client.poll_image_results(
                    conversation_id,
                    step_timeout(poll_timeout),
                    file_ids,
                    sediment_ids,
                )
            elif conversation_id:
                file_ids, sediment_ids = client.poll_image_results(
                    conversation_id,
                    step_timeout(self._poll_timeout),
                    file_ids,
                    sediment_ids,
                )
            urls = client.resolve_image_urls(
                conversation_id,
                file_ids,
                sediment_ids,
                timeout=step_timeout(60.0),
            )
            if not urls:
                raise UpstreamNoImage()
            self._report("receiving_image")
            payloads = client.download_image_bytes(
                urls, timeout=step_timeout(120.0)
            )
            if self._remove_conversation and conversation_id:
                client.delete_conversation(conversation_id)
            return payloads
        except UpstreamError:
            raise
        except Exception:
            raise UpstreamError() from None
        finally:
            client.close()


def _to_result(
    images: list[bytes],
    prompt: str,
    *,
    output_format: str | None = None,
    output_compression: int | None = None,
) -> ImageResult:
    if not images:
        raise UpstreamNoImage()
    try:
        generated = tuple(
            GeneratedImage(
                data=transcode_image(
                    data,
                    output_format=output_format,
                    output_compression=output_compression,
                ),
                revised_prompt=prompt or None,
            )
            for data in images
        )
        return ImageResult(images=generated)
    except Exception:
        raise UpstreamError() from None
