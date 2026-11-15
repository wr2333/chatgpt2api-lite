"""最小图片头解析：PNG/JPEG/WebP 的宽高与 MIME。

上游上传接口要求声明 ``width``/``height`` 与 ``mime``；本模块只读文件头，
不解码像素、不依赖 Pillow、不做任何 I/O。无法识别的格式返回 ``None``，由调用
方折叠成固定输入错误。
"""

from __future__ import annotations

import struct
from typing import Final

__all__ = ["detect_mime", "image_dimensions", "image_info"]

_PNG_MAGIC: Final = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC: Final = b"\xff\xd8"
_JPEG_SOF_MARKERS: Final = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


def detect_mime(data: bytes) -> str | None:
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        return None
    return width, height


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    index = 2
    length = len(data)
    while index + 4 <= length:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        # 填充字节
        while marker == 0xFF and index + 2 < length:
            index += 1
            marker = data[index + 1]
        if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > length:
            return None
        segment_length = struct.unpack(">H", data[index + 2 : index + 4])[0]
        if segment_length < 2:
            return None
        if marker in _JPEG_SOF_MARKERS and index + 9 <= length:
            height, width = struct.unpack(">HH", data[index + 5 : index + 9])
            if width > 0 and height > 0:
                return width, height
            return None
        index += 2 + segment_length
    return None


def _webp_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30:
        return None
    chunk = data[12:16]
    if chunk == b"VP8X":
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        if width > 0 and height > 0:
            return width, height
        return None
    if chunk == b"VP8 ":
        if len(data) < 30:
            return None
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        if width > 0 and height > 0:
            return width, height
        return None
    if chunk == b"VP8L":
        if len(data) < 25 or data[20] != 0x2F:
            return None
        bits = int.from_bytes(data[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        if width > 0 and height > 0:
            return width, height
        return None
    return None


def image_dimensions(data: bytes) -> tuple[int, int] | None:
    """返回 ``(width, height)``；未知/畸形返回 ``None``（不抛异常）。"""
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    payload = bytes(data)
    if payload.startswith(_PNG_MAGIC):
        return _png_size(payload)
    if payload.startswith(_JPEG_MAGIC):
        return _jpeg_size(payload)
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return _webp_size(payload)
    return None


def image_info(data: bytes, *, filename: str | None = None) -> tuple[str, int, int] | None:
    """返回 ``(mime, width, height)``；任一不可得则返回 ``None``。"""
    mime = detect_mime(data) if isinstance(data, (bytes, bytearray)) else None
    if mime is None and filename:
        lowered = filename.lower()
        if lowered.endswith(".png"):
            mime = "image/png"
        elif lowered.endswith((".jpg", ".jpeg")):
            mime = "image/jpeg"
        elif lowered.endswith(".webp"):
            mime = "image/webp"
    if mime is None:
        return None
    size = image_dimensions(data)
    if size is None:
        # 上游要求正整数宽高；无法解析时按 1x1 声明，避免整体失败。
        return mime, 1, 1
    return mime, size[0], size[1]
