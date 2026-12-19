"""对外图片 API：模型列表、图片生成、图片编辑（OpenAI Images 兼容）。

边界：

* 只注册 3 条路由：模型列表、图片生成、图片编辑；任何其他对外路径都无路由；
* 每条路由先做 API Key 鉴权：同一请求内打开 SQLite 连接、构造 ``FieldCipher`` /
  ``ApiKeyService``，调用既有 ``app.api.auth.authenticate``，并在 ``finally``
  关闭连接；连接/密钥/token 都不进 ``app.state``；
* 认证失败固定 OpenAI 401 错误体，绝不回显 token、SQLite 错误或异常文本；
* 请求体严格按 ``Settings.max_body_bytes`` 限制：先看声明长度，再流式累计，
  超限固定 413；生成请求只接受 JSON object，未知字段忽略；
* 编辑请求只接受 multipart：保留重复 ``image`` / ``image[]``（合计 1..16），
  ``mask`` 最多 1 个，单图上限沿用 ``MAX_IMAGE_BYTES``；不落盘原始上传；
* 合法请求交给 :class:`app.upstream.gateway.ImageGateway`：账号选择、真实上游
  调用与媒体落盘都在线程池内完成，路由本身不直接访问网络/凭据/媒体目录；
* 所有响应（成功与错误）都带 ``Cache-Control: no-store`` 与
  ``X-Content-Type-Options: nosniff``；错误体只来自 ``app.api.errors`` 的固定
  规格，不拼接任何动态上游文本。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
from contextlib import contextmanager
from typing import Final, Iterator

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.api import errors as api_errors
from app.api.auth import AuthError, authenticate
from app.api.image_inputs import build_json_edit_request
from app.api.multipart import FormPart, MultipartError, parse_multipart
from app.api_keys.service import ApiKeyService
from app.config import DEFAULT_MAX_BODY_BYTES, Paths, Settings
from app.db import connect
from app.logs import record_call_for_paths
from app.images import models as image_models
from app.images.catalog import ResolvedEdit, ResolvedGeneration
from app.media.models import DISK_LOW, MediaStorageError
from app.security.aead import FieldCipher
from app.upstream.errors import UpstreamError, api_error_code
from app.upstream.gateway import GenerationOutcome, ImageGateway
from app.upstream.model_catalog import list_upstream_models
from app.upstream.models import IMAGE_CATALOG

__all__ = ["router"]

router = APIRouter()
logger = logging.getLogger(__name__)
_SSE_HEARTBEAT_SECONDS = 15.0

_IMAGE_FIELDS: Final = frozenset({"image", "image[]"})
_MASK_FIELD: Final = "mask"
_EDIT_TEXT_FIELDS: Final = frozenset(
    {
        "prompt", "model", "n", "size", "quality", "response_format", "stream",
        "output_format", "output_compression", "background", "moderation",
    }
)
class _PayloadTooLarge(Exception):
    """内部哨兵：请求体超过 ``Settings.max_body_bytes``（不携带实际长度）。"""


def _secure(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _json(payload: object, *, status_code: int = 200) -> Response:
    return _secure(JSONResponse(payload, status_code=status_code))


def _fixed_error(code: str, *, retry_after: int | None = None) -> Response:
    """只按固定表取错误规格；消息/参数都是常量，不回显任何输入。"""
    if retry_after is None:
        spec = api_errors.error_spec(code)
    else:
        spec = api_errors.error_spec(code, retry_after=retry_after)
    response = _json(
        api_errors.error_body(spec.code).to_dict(),
        status_code=spec.status,
    )
    if spec.retry_after is not None:
        response.headers["Retry-After"] = str(spec.retry_after)
    return response


def _settings(request: Request) -> Settings | None:
    return getattr(request.app.state, "settings", None)


def _max_body_bytes(request: Request) -> int:
    settings = _settings(request)
    if settings is not None:
        return settings.max_body_bytes
    return DEFAULT_MAX_BODY_BYTES


def _paths(request: Request) -> Paths:
    settings = _settings(request)
    if settings is not None:
        return settings.paths
    bootstrap = getattr(request.app.state, "bootstrap", None)
    paths = getattr(bootstrap, "paths", None)
    if paths is not None:
        return paths
    raise RuntimeError("API 配置不可用")


def _resolved_settings(request: Request) -> Settings:
    settings = _settings(request)
    if settings is not None:
        return settings
    raise RuntimeError("API 配置不可用")


def _open_cipher(paths: Paths) -> FieldCipher:
    """打开字段加密器（测试可替换以放宽非 POSIX 主机权限校验）。"""
    return FieldCipher.from_secrets_dir(paths.secrets_dir)


@contextmanager
def _api_key_service(request: Request) -> Iterator[ApiKeyService]:
    """单请求同步上下文：打开 SQLite/密钥，``finally`` 关闭连接。"""
    paths = _paths(request)
    conn = connect(paths.db_path)
    try:
        cipher = _open_cipher(paths)
        yield ApiKeyService(conn, cipher)
    finally:
        conn.close()


def _authenticate(request: Request) -> tuple[Response | None, object | None]:
    """成功返回 ``(None, key_view)``；失败返回固定 401/500 错误响应。"""
    try:
        with _api_key_service(request) as service:
            view = authenticate(tuple(request.headers.items()), service)
    except AuthError:
        return _fixed_error(api_errors.AUTHENTICATION_FAILED), None
    except Exception:
        return _fixed_error(api_errors.INTERNAL_ERROR), None
    return None, view


async def _read_body(request: Request, limit: int) -> bytes:
    """按声明长度与流式累计双重限制读取请求体；超限或畸形声明抛内部哨兵。"""
    declared = request.headers.get("content-length")
    if declared is not None:
        # 只接受 ASCII 十进制数字：``str.isdigit`` 对 ``²``/全角数字等也返回 True，
        # 交给 ``int`` 会抛裸 ``ValueError``，所以先拒绝一切非 ASCII 或非数字。
        if not declared.isascii() or not declared.isdigit():
            raise _PayloadTooLarge()
        # 先按位数比较，绝不把超长数字交给 ``int``（CPython 有位数上限）。
        normalized = declared.lstrip("0") or "0"
        if len(normalized) > len(str(limit)) or int(normalized) > limit:
            raise _PayloadTooLarge()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _PayloadTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_generation_payload(body: bytes) -> dict[str, object]:
    """把生成请求体解析为 JSON object；任何解析失败固定 ``invalid_request``。

    深嵌套 JSON 会触发 ``RecursionError``，畸形 UTF-8/JSON 会触发
    ``UnicodeDecodeError``/``ValueError``：这里统一折叠成固定契约错误，
    不向路由外抛出、也不携带任何输入或异常文本。只捕获解析相关的这三种
    异常：``MemoryError``/``AttributeError`` 等程序缺陷必须暴露，
    ``KeyboardInterrupt`` 等 ``BaseException`` 也天然透传。
    """
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # UnicodeDecodeError/JSONDecodeError 均为 ValueError 子类；固定 400、不泄露。
        raise image_models.ImageContractError(image_models.INVALID_REQUEST) from None
    if not isinstance(payload, dict):
        raise image_models.ImageContractError(image_models.INVALID_REQUEST)
    return payload


def _decode_form_text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise image_models.ImageContractError(image_models.INVALID_REQUEST) from None


def _form_int(
    value: str | None,
    *,
    maximum: int = image_models.MAX_N,
    code: str = image_models.INVALID_N,
) -> object:
    """Safely parse a bounded ASCII decimal form integer."""
    if value is None:
        return 1
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise image_models.ImageContractError(code)
    # 先剥前导零并按位数限长：避免触发 ``int`` 的位数上限或超大整数开销。
    digits = value.lstrip("0") or "0"
    if len(digits) > len(str(maximum)):
        raise image_models.ImageContractError(code)
    try:
        parsed = int(digits)
    except ValueError:
        raise image_models.ImageContractError(code) from None
    if parsed > maximum:
        raise image_models.ImageContractError(code)
    return parsed


def _form_stream(value: str | None) -> object:
    if value is None:
        return False
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise image_models.ImageContractError(image_models.INVALID_REQUEST)


def _image_input(part: FormPart, code: str) -> image_models.ImageInput:
    """把文件分片转成 ``ImageInput``；错误固定映射到调用方给定 code。"""
    if not part.is_file or not part.data:
        raise image_models.ImageContractError(code)
    if len(part.data) > image_models.MAX_IMAGE_BYTES:
        raise image_models.ImageContractError(code)
    try:
        return image_models.ImageInput(
            data=part.data,
            filename=part.filename,
            mime=part.mime,
        )
    except image_models.ImageContractError:
        raise image_models.ImageContractError(code) from None


def _build_edit_request(parts: tuple[FormPart, ...]) -> image_models.EditRequest:
    """把已解析分片组装成既有 ``EditRequest``；未知字段忽略。"""
    fields: dict[str, str] = {}
    images: list[image_models.ImageInput] = []
    mask: image_models.ImageInput | None = None
    for part in parts:
        if part.name in _IMAGE_FIELDS:
            images.append(_image_input(part, image_models.INVALID_IMAGE))
            continue
        if part.name == _MASK_FIELD:
            if not part.is_file:
                # 未选择文件时浏览器发空 filename：按未提供处理。
                if not part.data:
                    continue
                raise image_models.ImageContractError(image_models.INVALID_MASK)
            if mask is not None:
                raise image_models.ImageContractError(image_models.INVALID_MASK)
            mask = _image_input(part, image_models.INVALID_MASK)
            continue
        if part.is_file or part.name not in _EDIT_TEXT_FIELDS:
            continue
        if part.name in fields:
            # 已知文本字段重复出现时固定取首个，避免解析歧义。
            continue
        fields[part.name] = _decode_form_text(part.data)
    return image_models.build_edit_request(
        prompt=fields.get("prompt"),
        model=fields.get("model"),
        images=tuple(images),
        mask=mask,
        n=_form_int(fields.get("n")),
        size=fields.get("size"),
        quality=fields.get("quality"),
        response_format=fields.get("response_format"),
        stream=_form_stream(fields.get("stream")),
        output_format=fields.get("output_format"),
        output_compression=(
            _form_int(
                fields.get("output_compression"),
                maximum=image_models.MAX_OUTPUT_COMPRESSION,
                code=image_models.INVALID_REQUEST,
            )
            if fields.get("output_compression") is not None
            else None
        ),
        background=fields.get("background"),
        moderation=fields.get("moderation"),
    )


def _gateway_error(exc: BaseException) -> Response:
    """把上游/媒体异常折叠成固定错误响应（不含上游原文）。"""
    if isinstance(exc, image_models.ImageContractError):
        return _fixed_error(exc.code)
    if isinstance(exc, MediaStorageError):
        code = (
            api_errors.MEDIA_STORAGE_FULL
            if exc.code == DISK_LOW
            else api_errors.MEDIA_STORAGE_FAILED
        )
        return _fixed_error(code)
    if isinstance(exc, UpstreamError):
        return _fixed_error(api_error_code(exc), retry_after=exc.retry_after)
    return _fixed_error(api_errors.INTERNAL_ERROR)


def _error_code_of(exc: BaseException) -> str:
    if isinstance(exc, image_models.ImageContractError):
        return exc.code
    if isinstance(exc, MediaStorageError):
        return "media_storage_failed"
    if isinstance(exc, UpstreamError):
        return api_error_code(exc)
    return api_errors.INTERNAL_ERROR


def _log_unexpected_exception(endpoint: str, code: str, exc: BaseException) -> None:
    if code not in {api_errors.INTERNAL_ERROR, api_errors.INVALID_RESULT}:
        return
    frame = exc.__traceback__
    while frame is not None and frame.tb_next is not None:
        frame = frame.tb_next
    filename = frame.tb_frame.f_code.co_filename if frame is not None else "unknown"
    lineno = frame.tb_lineno if frame is not None else 0
    logger.warning(
        "unexpected API exception endpoint=%s code=%s exception=%s frame=%s:%d",
        endpoint,
        code,
        type(exc).__name__,
        filename,
        lineno,
    )


async def _log_call(
    request: Request,
    key_view: object,
    endpoint: str,
    model: str,
    status: str,
    *,
    error_code: str | None = None,
    started: float | None = None,
    image_count: int = 0,
    account_id: str | None = None,
) -> None:
    """best-effort 调用日志：失败不影响响应。"""
    try:
        key_id = str(getattr(key_view, "id", "") or "") or None
        key_name = str(getattr(key_view, "name", "") or "") or None
        duration_ms = (
            0 if started is None else max(0, int((time.monotonic() - started) * 1000))
        )
        await run_in_threadpool(
            record_call_for_paths,
            _paths(request).db_path,
            key_id=key_id,
            key_name=key_name,
            endpoint=endpoint,
            model=model,
            status=status,
            error_code=error_code,
            duration_ms=duration_ms,
            image_count=image_count,
            account_id=account_id,
        )
    except Exception:
        return


def _run_gateway(
    request: Request,
    mode: str,
    contract: ResolvedGeneration | ResolvedEdit,
) -> GenerationOutcome:
    gateway = ImageGateway(_paths(request), _resolved_settings(request))
    return gateway.generate(contract) if mode == "generate" else gateway.edit(contract)


def _images_payload(
    outcome: GenerationOutcome,
    contract: ResolvedGeneration | ResolvedEdit,
) -> dict[str, object]:
    created = int(time.time())
    data: list[dict[str, object]] = []
    for stored, payload, url in zip(
        outcome.images, outcome.payloads, outcome.urls, strict=True
    ):
        item: dict[str, object] = {}
        if contract.response_format == image_models.RESPONSE_FORMAT_B64_JSON:
            item["b64_json"] = base64.b64encode(payload).decode("ascii")
        else:
            item["url"] = url
        item["revised_prompt"] = contract.prompt
        data.append(item)
    return {"created": created, "data": data}


def _images_response(
    outcome: GenerationOutcome,
    contract: ResolvedGeneration | ResolvedEdit,
) -> Response:
    return _json(_images_payload(outcome, contract))


def _stream_images(
    request: Request,
    mode: str,
    contract: ResolvedGeneration | ResolvedEdit,
    key_view: object,
) -> Response:
    """SSE：进度 chunk + 最终 result + [DONE]；生成在线程内执行。"""
    paths = _paths(request)
    settings = _resolved_settings(request)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    cancel_event = threading.Event()

    def put(kind: str, payload: object) -> None:
        if cancel_event.is_set():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, (kind, payload))
        except RuntimeError:
            return

    endpoint = (
        "/v1/images/generations" if mode == "generate" else "/v1/images/edits"
    )

    def worker() -> None:
        started = time.monotonic()
        try:
            gateway = ImageGateway(paths, settings)
            if mode == "generate":
                outcome = gateway.generate(
                    contract, progress=lambda step: put("progress", step)  # type: ignore[arg-type]
                )
            else:
                outcome = gateway.edit(
                    contract, progress=lambda step: put("progress", step)  # type: ignore[arg-type]
                )
            record_call_for_paths(
                paths.db_path,
                key_id=str(getattr(key_view, "id", "") or "") or None,
                key_name=str(getattr(key_view, "name", "") or "") or None,
                endpoint=endpoint,
                model=contract.entry.id,
                status="success",
                duration_ms=int((time.monotonic() - started) * 1000),
                image_count=len(outcome.images),
                account_id=outcome.account_id,
            )
            put("result", outcome)
        except Exception as exc:
            code = _error_code_of(exc)
            _log_unexpected_exception(endpoint, code, exc)
            record_call_for_paths(
                paths.db_path,
                key_id=str(getattr(key_view, "id", "") or "") or None,
                key_name=str(getattr(key_view, "name", "") or "") or None,
                endpoint=endpoint,
                model=contract.entry.id,
                status="error",
                error_code=code,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            put("error", code)

    async def events():
        nl = chr(10) * 2
        thread = threading.Thread(target=worker, name="image-stream", daemon=True)
        thread.start()
        try:
            while True:
                try:
                    kind, payload = await asyncio.wait_for(
                        queue.get(), timeout=_SSE_HEARTBEAT_SECONDS
                    )
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if kind == "progress":
                    chunk = {
                        "object": "image.generation.chunk",
                        "progress_text": payload,
                    }
                    yield "data: " + json.dumps(chunk, ensure_ascii=False) + nl
                    continue
                if kind == "result":
                    body = _images_payload(payload, contract)
                    body["object"] = "image.generation.result"
                    yield "data: " + json.dumps(body, ensure_ascii=False) + nl
                    yield "data: [DONE]" + nl
                    break
                spec = api_errors.error_spec(payload)
                error_body = api_errors.error_body(spec.code).to_dict()
                yield "data: " + json.dumps(error_body, ensure_ascii=False) + nl
                yield "data: [DONE]" + nl
                break
        finally:
            cancel_event.set()
    response = StreamingResponse(events(), media_type="text/event-stream")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/v1/models")
async def list_models(request: Request) -> Response:
    failure, _view = _authenticate(request)
    if failure is not None:
        return failure
    upstream = await run_in_threadpool(
        list_upstream_models, _paths(request), _resolved_settings(request)
    )
    seen: list[str] = []
    for entry in IMAGE_CATALOG.entries:
        if entry.id not in seen:
            seen.append(entry.id)
    for model_id in upstream:
        if model_id not in seen:
            seen.append(model_id)
    data = [
        {"id": model_id, "object": "model", "created": 0, "owned_by": "chatgpt2api-lite"}
        for model_id in seen
    ]
    return _json({"object": "list", "data": data})


@router.post("/v1/images/generations")
async def create_image_generation(request: Request) -> Response:
    failure, key_view = _authenticate(request)
    if failure is not None:
        return failure
    try:
        body = await _read_body(request, _max_body_bytes(request))
    except _PayloadTooLarge:
        return _fixed_error(api_errors.PAYLOAD_TOO_LARGE)
    try:
        payload = _parse_generation_payload(body)
        generation = image_models.build_generation_request(
            prompt=payload.get("prompt"),
            model=payload.get("model"),
            n=payload.get("n", 1),
            size=payload.get("size"),
            quality=payload.get("quality"),
            response_format=payload.get("response_format"),
            stream=payload.get("stream", False),
            output_format=payload.get("output_format"),
            output_compression=payload.get("output_compression"),
            background=payload.get("background"),
            moderation=payload.get("moderation"),
        )
        contract = IMAGE_CATALOG.resolve_generation(generation)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    if contract.stream:
        return _stream_images(request, "generate", contract, key_view)
    started = time.monotonic()
    try:
        outcome = await run_in_threadpool(_run_gateway, request, "generate", contract)
    except Exception as exc:  # 统一折叠成固定错误体
        _log_unexpected_exception("/v1/images/generations", _error_code_of(exc), exc)
        await _log_call(
            request,
            key_view,
            "/v1/images/generations",
            contract.entry.id,
            "error",
            error_code=_error_code_of(exc),
            started=started,
        )
        return _gateway_error(exc)
    await _log_call(
        request,
        key_view,
        "/v1/images/generations",
        contract.entry.id,
        "success",
        started=started,
        image_count=len(outcome.images),
        account_id=outcome.account_id,
    )
    return _images_response(outcome, contract)


@router.post("/v1/images/edits")
async def create_image_edit(request: Request) -> Response:
    failure, key_view = _authenticate(request)
    if failure is not None:
        return failure
    try:
        body = await _read_body(request, _max_body_bytes(request))
    except _PayloadTooLarge:
        return _fixed_error(api_errors.PAYLOAD_TOO_LARGE)
    try:
        content_type = (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        )
        if content_type == "application/json":
            edit = build_json_edit_request(
                _parse_generation_payload(body), _resolved_settings(request)
            )
        else:
            parts = parse_multipart(request.headers.get("content-type"), body)
            edit = _build_edit_request(parts)
        contract = IMAGE_CATALOG.resolve_edit(edit)
    except MultipartError:
        return _fixed_error(image_models.INVALID_REQUEST)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    if contract.stream:
        return _stream_images(request, "edit", contract, key_view)
    started = time.monotonic()
    try:
        outcome = await run_in_threadpool(_run_gateway, request, "edit", contract)
    except Exception as exc:
        _log_unexpected_exception("/v1/images/edits", _error_code_of(exc), exc)
        await _log_call(
            request,
            key_view,
            "/v1/images/edits",
            contract.entry.id,
            "error",
            error_code=_error_code_of(exc),
            started=started,
        )
        return _gateway_error(exc)
    await _log_call(
        request,
        key_view,
        "/v1/images/edits",
        contract.entry.id,
        "success",
        started=started,
        image_count=len(outcome.images),
        account_id=outcome.account_id,
    )
    return _images_response(outcome, contract)
