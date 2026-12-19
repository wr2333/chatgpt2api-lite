"""JSON 图片编辑输入解析：图片 URL / data URL / base64 / mask。

* 与官方 SDK 的 multipart 并存；JSON 模式下图片字段接受
  ``images`` / ``image`` / ``image[]`` / ``image_url`` / ``image_url[]``；
* 远程 URL 只允许 http(s)，下载上限 ``MAX_IMAGE_BYTES``、超时 20 秒；
* data URL 与裸 base64 都按魔数校验 PNG/JPEG/WebP；
* 任何失败折叠为固定 ``ImageContractError``（invalid_image/invalid_mask/
  invalid_request），不包含 URL、异常或上游原文。
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import socket
from urllib.parse import unquote, urljoin, urlsplit

from app.config import Settings
from app.images.models import (
    INVALID_IMAGE,
    INVALID_MASK,
    INVALID_N,
    INVALID_REQUEST,
    MAX_EDIT_IMAGES,
    MAX_IMAGE_BYTES,
    ImageContractError,
    ImageInput,
    build_edit_request,
)
from app.upstream.http import HttpSession, ResponseTooLargeError
from app.upstream.imageinfo import detect_mime

__all__ = ["build_json_edit_request"]

_IMAGE_KEYS = ("images", "image", "image[]", "image_url", "image_url[]")
_MASK_KEYS = ("mask", "mask[]")
_DOWNLOAD_TIMEOUT = 20.0
_ALLOWED_MIME = frozenset({"image/png", "image/jpeg", "image/webp"})


def _fail(code: str) -> None:
    raise ImageContractError(code)


def _check_magic(data: bytes, code: str) -> str:
    mime = detect_mime(data)
    if mime is None or mime not in _ALLOWED_MIME:
        _fail(code)
    return mime


def _decode_data_url(value: str, code: str) -> tuple[bytes, str, str]:
    header, _, payload = value.partition(",")
    if not header.lower().startswith("data:image/") or ";base64" not in header.lower():
        _fail(code)
    mime = header[5 : header.find(";")].lower()
    if mime not in _ALLOWED_MIME:
        _fail(code)
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        _fail(code)
    if not data or len(data) > MAX_IMAGE_BYTES:
        _fail(code)
    _check_magic(data, code)
    extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[mime]
    return data, f"image.{extension}", mime


def _decode_base64(value: str, code: str) -> tuple[bytes, str, str]:
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        _fail(code)
    if not data or len(data) > MAX_IMAGE_BYTES:
        _fail(code)
    mime = _check_magic(data, code)
    extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[mime]
    return data, f"image.{extension}", mime


def _validate_remote_host(hostname: str, port: int) -> None:
    """Reject a host if any address it resolves to is not globally routable."""
    try:
        try:
            addresses = (ipaddress.ip_address(hostname),)
        except ValueError:
            addresses = tuple(
                ipaddress.ip_address(info[4][0])
                for info in socket.getaddrinfo(
                    hostname, port, type=socket.SOCK_STREAM
                )
            )
    except (OSError, ValueError, IndexError, TypeError):
        _fail(INVALID_IMAGE)
    if not addresses:
        _fail(INVALID_IMAGE)
    for address in addresses:
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
            or not address.is_global
        ):
            _fail(INVALID_IMAGE)


def _validated_remote_url(url: str):
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError:
        _fail(INVALID_IMAGE)
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not hostname
        or parts.username is not None
        or parts.password is not None
    ):
        _fail(INVALID_IMAGE)
    _validate_remote_host(hostname, port)
    return parts


def _download_remote(url: str, settings: Settings) -> tuple[bytes, str, str]:
    current_url = url
    session = HttpSession(
        proxy=settings.upstream_proxy,
        impersonate=settings.upstream_impersonate,
        verify=settings.upstream_verify_tls,
    )
    try:
        redirects = {301, 302, 303, 307, 308}
        for redirect_count in range(4):
            parts = _validated_remote_url(current_url)
            try:
                response = session.get(
                    current_url,
                    timeout=_DOWNLOAD_TIMEOUT,
                    allow_redirects=False,
                    stream=True,
                )
            except Exception:
                _fail(INVALID_IMAGE)
            if response.status_code in redirects:
                location = response.headers.get("Location")
                response.close()
                if not location or redirect_count >= 3:
                    _fail(INVALID_IMAGE)
                current_url = urljoin(current_url, str(location))
                continue
            if not 200 <= response.status_code < 300:
                response.close()
                _fail(INVALID_IMAGE)
            try:
                with response:
                    declared = str(response.headers.get("Content-Type") or "").lower()
                    payload = response.read_all(max_bytes=MAX_IMAGE_BYTES)
            except (ResponseTooLargeError, OSError, socket.error, TimeoutError):
                _fail(INVALID_IMAGE)
            except Exception:
                _fail(INVALID_IMAGE)
            if not payload:
                _fail(INVALID_IMAGE)
            if declared and not declared.startswith("image/"):
                _fail(INVALID_IMAGE)
            mime = _check_magic(payload, INVALID_IMAGE)
            name = unquote(parts.path.rsplit("/", 1)[-1]) or "image"
            if "." not in name:
                extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[mime]
                name = f"{name}.{extension}"
            return payload, name, mime
        _fail(INVALID_IMAGE)
    finally:
        session.close()


def _source_input(value: object, settings: Settings, code: str) -> ImageInput:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            _fail(code)
        lowered = text.lower()
        if lowered.startswith("data:"):
            data, name, mime = _decode_data_url(text, code)
        elif lowered.startswith(("http://", "https://")):
            data, name, mime = _download_remote(text, settings)
        else:
            data, name, mime = _decode_base64(text, code)
        try:
            return ImageInput(data=data, filename=name, mime=mime)
        except ImageContractError:
            _fail(code)
    if isinstance(value, dict):
        if value.get("file_id"):
            _fail(code)
        inline = value.get("b64_json") or value.get("base64")
        if inline is not None:
            if not isinstance(inline, str):
                _fail(code)
            data, name, mime = _decode_base64(inline.strip(), code)
            filename = str(value.get("filename") or value.get("file_name") or name)
            declared = str(value.get("mime_type") or value.get("mimeType") or mime)
            try:
                return ImageInput(data=data, filename=filename, mime=declared)
            except ImageContractError:
                _fail(code)
        url = value.get("image_url") or value.get("url")
        if isinstance(url, dict):
            url = url.get("url")
        if isinstance(url, str) and url.strip():
            return _source_input(url.strip(), settings, code)
        _fail(code)
    _fail(code)


def _expand(value: object, settings: Settings, code: str) -> list[ImageInput]:
    if value is None:
        return []
    if isinstance(value, list):
        items: list[ImageInput] = []
        for entry in value:
            items.extend(_expand(entry, settings, code))
        return items
    return [_source_input(value, settings, code)]


def _int_field(value: object) -> int:
    if value is None:
        return 1
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        try:
            return int(value)
        except ValueError:
            _fail(INVALID_N)
    _fail(INVALID_N)


def _bool_field(value: object) -> bool:
    if value is None:
        return False
    if type(value) is bool:
        return value
    _fail(INVALID_REQUEST)


def _text_field(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        _fail(INVALID_REQUEST)
    return value


def build_json_edit_request(payload: dict, settings: Settings):
    """把 JSON 编辑请求转换为已校验的 ``EditRequest``。"""
    if not isinstance(payload, dict):
        _fail(INVALID_REQUEST)
    images: list[ImageInput] = []
    for key in _IMAGE_KEYS:
        if key in payload:
            images.extend(_expand(payload.get(key), settings, INVALID_IMAGE))
    masks: list[ImageInput] = []
    for key in _MASK_KEYS:
        if key in payload:
            masks.extend(_expand(payload.get(key), settings, INVALID_MASK))
    if not 1 <= len(images) <= MAX_EDIT_IMAGES:
        _fail(INVALID_IMAGE)
    if len(masks) > 1:
        _fail(INVALID_MASK)
    return build_edit_request(
        prompt=payload.get("prompt"),
        model=payload.get("model"),
        images=tuple(images),
        mask=masks[0] if masks else None,
        n=_int_field(payload.get("n")),
        size=_text_field(payload.get("size")),
        quality=_text_field(payload.get("quality")),
        response_format=_text_field(payload.get("response_format")),
        stream=_bool_field(payload.get("stream")),
        output_format=_text_field(payload.get("output_format")),
        output_compression=payload.get("output_compression"),
        background=_text_field(payload.get("background")),
        moderation=_text_field(payload.get("moderation")),
    )
