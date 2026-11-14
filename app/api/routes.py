"""Phase 4D 图片 API transport shell（唯一允许的对外 API 路由集合）。

边界：

* 只注册 3 条路由：模型列表、图片生成、图片编辑；任何其他对外路径都无路由；
* 每条路由都先做 API Key 鉴权：同一请求内打开 SQLite 连接、构造
  ``FieldCipher`` / ``ApiKeyService``，调用既有 ``app.api.auth.authenticate``，
  并在 ``finally`` 关闭连接；连接/密钥/token 都不进 ``app.state``；
* 认证失败固定 OpenAI 401 错误体，绝不回显 token、SQLite 错误或异常文本；
* 请求体严格按 ``Settings.max_body_bytes`` 限制：先看声明的长度，再流式累计，
  超限固定 413；生成请求只接受 JSON object，未知字段忽略；
* 编辑请求只接受 multipart：保留重复 ``image`` / ``image[]``（合计 1..16），
  ``mask`` 最多 1 个，单图上限沿用 ``MAX_IMAGE_BYTES``；不落库、不落盘、
  不保存临时文件、不支持图片 URL/file_id/任意路径，也不打印文件名或内容；
* 合法请求在 transport shell 内固定返回 503 ``upstream_not_configured``：
  不创建 job、不读账号、不调用任何上游 adapter、不产生 data；
* 所有响应（成功与错误）都带 ``Cache-Control: no-store`` 与
  ``X-Content-Type-Options: nosniff``；错误体只来自 ``app.api.errors`` 的固定
  规格，不拼接任何动态上游文本。
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Final, Iterator

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.api import errors as api_errors
from app.api.auth import AuthError, authenticate
from app.api.multipart import FormPart, MultipartError, parse_multipart
from app.api_keys.service import ApiKeyService
from app.config import DEFAULT_MAX_BODY_BYTES, Paths, Settings
from app.db import connect
from app.images import models as image_models
from app.images.catalog import EMPTY_CATALOG
from app.security.aead import FieldCipher

__all__ = ["router"]

router = APIRouter()

_IMAGE_FIELDS: Final = frozenset({"image", "image[]"})
_MASK_FIELD: Final = "mask"
_EDIT_TEXT_FIELDS: Final = frozenset(
    {"prompt", "model", "n", "size", "response_format", "stream"}
)
# 合法 ``n`` 的十进制位数上限（``MAX_N`` 之外的超长数字直接拒绝）。
_MAX_FORM_INT_DIGITS: Final = len(str(image_models.MAX_N))


class _PayloadTooLarge(Exception):
    """内部哨兵：请求体超过 ``Settings.max_body_bytes``（不携带实际长度）。"""


def _secure(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _json(payload: object, *, status_code: int = 200) -> Response:
    return _secure(JSONResponse(payload, status_code=status_code))


def _fixed_error(code: str) -> Response:
    """只按固定表取错误规格；消息/参数都是常量，不回显任何输入。"""
    spec = api_errors.error_spec(code)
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


@contextmanager
def _api_key_service(request: Request) -> Iterator[ApiKeyService]:
    """单请求同步上下文：打开 SQLite/密钥，``finally`` 关闭连接。"""
    paths = _paths(request)
    conn = connect(paths.db_path)
    try:
        cipher = FieldCipher.from_secrets_dir(paths.secrets_dir)
        yield ApiKeyService(conn, cipher)
    finally:
        conn.close()


def _authenticate(request: Request) -> Response | None:
    """成功返回 ``None``；失败返回固定 401/500 错误响应（不泄露细节）。"""
    try:
        with _api_key_service(request) as service:
            authenticate(tuple(request.headers.items()), service)
    except AuthError:
        return _fixed_error(api_errors.AUTHENTICATION_FAILED)
    except Exception:
        return _fixed_error(api_errors.INTERNAL_ERROR)
    return None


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


def _form_int(value: str | None) -> object:
    """把表单文本 ``n`` 安全转成整数；任何畸形/超长输入固定 ``invalid_n``。"""
    if value is None:
        return 1
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise image_models.ImageContractError(image_models.INVALID_N)
    # 先剥前导零并按位数限长：避免触发 ``int`` 的位数上限或超大整数开销。
    digits = value.lstrip("0") or "0"
    if len(digits) > _MAX_FORM_INT_DIGITS:
        raise image_models.ImageContractError(image_models.INVALID_N)
    try:
        return int(digits)
    except ValueError:
        raise image_models.ImageContractError(image_models.INVALID_N) from None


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
        response_format=fields.get("response_format"),
        stream=_form_stream(fields.get("stream")),
    )


@router.get("/v1/models")
async def list_models(request: Request) -> Response:
    failure = _authenticate(request)
    if failure is not None:
        return failure
    # EMPTY_CATALOG 恒为空：不虚构任何模型名。
    data = [
        {"id": entry.id, "object": "model", "owned_by": "chatgpt2api-lite"}
        for entry in EMPTY_CATALOG.entries
    ]
    return _json({"object": "list", "data": data})


@router.post("/v1/images/generations")
async def create_image_generation(request: Request) -> Response:
    failure = _authenticate(request)
    if failure is not None:
        return failure
    try:
        body = await _read_body(request, _max_body_bytes(request))
    except _PayloadTooLarge:
        return _fixed_error(api_errors.PAYLOAD_TOO_LARGE)
    try:
        payload = _parse_generation_payload(body)
        image_models.build_generation_request(
            prompt=payload.get("prompt"),
            model=payload.get("model"),
            n=payload.get("n", 1),
            size=payload.get("size"),
            quality=payload.get("quality"),
            response_format=payload.get("response_format"),
            stream=payload.get("stream", False),
        )
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    # transport shell：合法请求固定 503；不建 job、不读账号、不调 adapter、无 data。
    return _fixed_error(api_errors.UPSTREAM_NOT_CONFIGURED)


@router.post("/v1/images/edits")
async def create_image_edit(request: Request) -> Response:
    failure = _authenticate(request)
    if failure is not None:
        return failure
    try:
        body = await _read_body(request, _max_body_bytes(request))
    except _PayloadTooLarge:
        return _fixed_error(api_errors.PAYLOAD_TOO_LARGE)
    try:
        parts = parse_multipart(request.headers.get("content-type"), body)
        _build_edit_request(parts)
    except MultipartError:
        return _fixed_error(image_models.INVALID_REQUEST)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    # transport shell：合法请求固定 503；不建 job、不读账号、不调 adapter、无 data。
    return _fixed_error(api_errors.UPSTREAM_NOT_CONFIGURED)
