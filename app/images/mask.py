"""蒙版合成：按 OpenAI Images 语义把 mask 的 alpha 合入**第一张**参考图。

* 透明/低 alpha 区域 = 需要编辑，不透明 = 保留；
* 只作用于第一张输入图；第二张及之后的参考图原样上传（不会被当作蒙版）；
* 合成失败固定 ``ImageContractError(INVALID_MASK)``，由路由映射 400；
* 本模块只做内存图片处理，不落盘、不联网。
"""

from __future__ import annotations

from io import BytesIO

from app.images.models import INVALID_MASK, ImageContractError

__all__ = ["compose_mask", "transcode_image"]


def transcode_image(
    data: bytes,
    *,
    output_format: str | None = None,
    output_compression: int | None = None,
) -> bytes:
    """Convert a generated image to the requested public output encoding."""
    if output_format is None and output_compression is None:
        return data
    from PIL import Image

    formats = {"PNG": "png", "JPEG": "jpeg", "WEBP": "webp"}
    with Image.open(BytesIO(data)) as source:
        source_format = formats.get(str(source.format or "").upper())
        if source_format is None:
            raise ValueError("unsupported image format")
        target = output_format or source_format
        if output_format is None and target == "png":
            return data
        image = source.copy()
    buffer = BytesIO()
    if target == "jpeg":
        if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
            image = image.convert("RGBA")
            background = Image.new("RGB", image.size, (255, 255, 255))
            background.paste(image, mask=image.getchannel("A"))
            image = background
        else:
            image = image.convert("RGB")
        image.save(
            buffer,
            format="JPEG",
            quality=output_compression if output_compression is not None else 85,
        )
    elif target == "webp":
        has_alpha = "A" in image.getbands() or "transparency" in image.info
        image = image.convert("RGBA" if has_alpha else "RGB")
        image.save(
            buffer,
            format="WEBP",
            quality=output_compression if output_compression is not None else 85,
        )
    elif target == "png":
        image.save(buffer, format="PNG")
    else:
        raise ValueError("unsupported image format")
    return buffer.getvalue()


def compose_mask(first_image: bytes, mask: bytes) -> bytes:
    """把 mask 合入首图并返回 PNG bytes。

    RGBA masks use their alpha channel (transparent means editable). Other
    Pillow-readable modes use luminance as the mask (black/low means editable,
    white/high means preserved). The mask is resized to the first image; its
    RGB channels are ignored when an alpha channel is present.
    """
    try:
        from PIL import Image
    except Exception:  # pragma: no cover - 生产依赖缺失
        raise ImageContractError(INVALID_MASK) from None
    try:
        with Image.open(BytesIO(first_image)) as source:
            image = source.convert("RGBA")
        with Image.open(BytesIO(mask)) as mask_source:
            if mask_source.mode == "RGBA":
                alpha = mask_source.split()[3]
            elif mask_source.mode in {"L", "LA"}:
                alpha = mask_source.convert("L")
            else:
                alpha = mask_source.convert("L")
            alpha = alpha.resize(image.size, Image.LANCZOS)
        image.putalpha(alpha)
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        payload = buffer.getvalue()
    except ImageContractError:
        raise
    except Exception:
        raise ImageContractError(INVALID_MASK) from None
    if not payload:
        raise ImageContractError(INVALID_MASK)
    return payload
