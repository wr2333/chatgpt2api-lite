"""图片用量的本地计算（不联网、不依赖 tiktoken）。

移植参考项目 ``utils/image_tokens.py`` 的输出图片 token 公式；输入文本 token 使用
保守估算（CJK 每字 1 token，其它字符约 4 字符 1 token），用于返回 OpenAI 兼容的
``usage`` 字段。数值只用于展示/计费参考，不参与上游请求。
"""

from __future__ import annotations

import math
import re
from typing import Any

__all__ = [
    "count_generated_image_tokens",
    "count_image_inputs_tokens",
    "count_image_output_items_tokens",
    "estimate_text_tokens",
    "image_usage",
    "parse_image_size",
    "token_usage",
]

DEFAULT_IMAGE_SIZE = (1024, 1024)
PATCH_SIZE = 32

_SIZE_RE = re.compile(r"(\d{2,5})\D+(\d{2,5})")


def parse_image_size(size: object, default: tuple[int, int] = DEFAULT_IMAGE_SIZE) -> tuple[int, int]:
    if isinstance(size, (tuple, list)) and len(size) >= 2:
        try:
            width = int(size[0])
            height = int(size[1])
            if width > 0 and height > 0:
                return width, height
        except (TypeError, ValueError):
            pass
    match = _SIZE_RE.search(str(size or ""))
    if not match:
        return default
    width, height = int(match.group(1)), int(match.group(2))
    return (width, height) if width > 0 and height > 0 else default


def _patch_count(width: float, height: float) -> int:
    return math.ceil(width / PATCH_SIZE) * math.ceil(height / PATCH_SIZE)


def count_generated_image_tokens(width: int, height: int, quality: str = "auto") -> int:
    if width <= 0 or height <= 0:
        return 0
    patches = _patch_count(width, height)
    level = str(quality or "auto").strip().lower()
    if level in {"low", "l"}:
        return math.ceil(patches * 17 / 64)
    if level in {"high", "hd", "h"}:
        return math.ceil(patches * 65 / 16)
    return math.ceil(patches * 33 / 32)


def count_image_output_tokens(
    size: object = None, quality: str = "auto", count: int = 1
) -> int:
    width, height = parse_image_size(size)
    return max(0, int(count or 0)) * count_generated_image_tokens(width, height, quality)


def count_image_output_items_tokens(
    items: object,
    size: object = None,
    quality: str = "auto",
) -> int:
    if not isinstance(items, list) or not items:
        return 0
    fallback = parse_image_size(size)
    total = 0
    from app.upstream.imageinfo import image_dimensions

    for item in items:
        image_size = None
        if isinstance(item, dict):
            data = item.get("_bytes")
            if isinstance(data, (bytes, bytearray)):
                image_size = image_dimensions(bytes(data))
        width, height = image_size or fallback
        total += count_generated_image_tokens(width, height, quality)
    return total


def count_image_inputs_tokens(images: object, model: str = "") -> int:
    """输入图片 token（参考公式的简化版）：按 1024x1024 基准与尺寸线性缩放。"""
    if not images:
        return 0
    from app.upstream.imageinfo import image_dimensions

    total = 0
    entries = images if isinstance(images, (list, tuple)) else [images]
    for image in entries:
        data = image[0] if isinstance(image, tuple) and image else image
        if not isinstance(data, (bytes, bytearray)):
            continue
        size = image_dimensions(bytes(data))
        if size:
            # 参考项目按 patch 预算计算；这里用同一 patch 口径的保守近似。
            total += max(1, _patch_count(size[0], size[1]) // 4)
    return total


def estimate_text_tokens(text: object) -> int:
    value = str(text or "")
    if not value:
        return 0
    tokens = 0.0
    for char in value:
        code = ord(char)
        if code < 128:
            tokens += 0.25
        elif 0x4E00 <= code <= 0x9FFF or 0x3040 <= code <= 0x30FF:
            tokens += 1.0
        else:
            tokens += 0.5
    return max(1, math.ceil(tokens))


def token_usage(
    input_text_tokens: int = 0,
    input_image_tokens: int = 0,
    output_text_tokens: int = 0,
    output_image_tokens: int = 0,
) -> dict[str, Any]:
    input_tokens = max(0, int(input_text_tokens or 0)) + max(
        0, int(input_image_tokens or 0)
    )
    output_tokens = max(0, int(output_text_tokens or 0)) + max(
        0, int(output_image_tokens or 0)
    )
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "input_tokens_details": {
            "text_tokens": max(0, int(input_text_tokens or 0)),
            "image_tokens": max(0, int(input_image_tokens or 0)),
            "cached_tokens": 0,
        },
        "output_tokens_details": {
            "text_tokens": max(0, int(output_text_tokens or 0)),
            "image_tokens": max(0, int(output_image_tokens or 0)),
            "reasoning_tokens": 0,
        },
    }


def image_usage(
    input_text_tokens: int = 0,
    input_image_tokens: int = 0,
    output_tokens: int = 0,
) -> dict[str, Any]:
    return token_usage(
        input_text_tokens=input_text_tokens,
        input_image_tokens=input_image_tokens,
        output_image_tokens=output_tokens,
    )
