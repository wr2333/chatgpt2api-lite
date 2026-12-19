"""图片生成/编辑的纯值对象与固定错误码。

本模块只有标准库值对象与固定上限/错误码，不做 I/O、不发起网络请求、不读取
账号凭据、不解码图片、不引入真实上游模型名：

* 生成请求：prompt 去空白后非空且有明确上限；``n`` 必须是真正的 ``int``
  1..4（排除 ``bool``）；``stream=True`` 固定拒绝；``response_format`` 未显式
  指定时保持 ``None``（不做任何全局默认），显式时只允许 ``b64_json`` / ``url``；
  ``size``/``quality`` 只接受受限的非空文本；
* 编辑请求：1..16 个非空 ``ImageInput``，mask 最多一个，filename/mime 不允许
  控制字符；
* 结果只承载图片 bytes 与可选 ``revised_prompt``，**不**生产 base64 或 URL；
* 所有错误只带固定 code，消息即 code，不包含输入内容或异常文本。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

__all__ = [
    "EDIT_UNSUPPORTED",
    "ERROR_CODES",
    "EditRequest",
    "GeneratedImage",
    "GenerationRequest",
    "ImageContractError",
    "ImageInput",
    "ImageResult",
    "INVALID_IMAGE",
    "INVALID_MASK",
    "INVALID_MODEL",
    "INVALID_N",
    "INVALID_PROMPT",
    "INVALID_QUALITY",
    "INVALID_REQUEST",
    "INVALID_RESULT",
    "INVALID_SIZE",
    "MAX_EDIT_IMAGES",
    "MAX_FILENAME_CHARS",
    "MAX_IMAGE_BYTES",
    "MAX_MIME_CHARS",
    "MAX_MODEL_ID_CHARS",
    "MAX_N",
    "MAX_PROMPT_CHARS",
    "MAX_QUALITY_CHARS",
    "MAX_RESULT_IMAGE_BYTES",
    "MAX_REVISED_PROMPT_CHARS",
    "MAX_SIZE_CHARS",
    "MODEL_NOT_FOUND",
    "N_EXCEEDS_MODEL_LIMIT",
    "RESPONSE_FORMAT_B64_JSON",
    "RESPONSE_FORMAT_UNSUPPORTED",
    "RESPONSE_FORMAT_URL",
    "SIZE_UNSUPPORTED",
    "STREAM_UNSUPPORTED",
    "SUPPORTED_RESPONSE_FORMATS",
    "SUPPORTED_OUTPUT_FORMATS",
    "SUPPORTED_BACKGROUNDS",
    "SUPPORTED_MODERATIONS",
    "MIN_OUTPUT_COMPRESSION",
    "MAX_OUTPUT_COMPRESSION",
    "validate_output_format",
    "validate_output_compression",
    "validate_background",
    "validate_moderation",
    "build_edit_request",
    "build_generation_request",
    "validate_model_id",
    "validate_n",
    "validate_prompt",
    "validate_quality",
    "validate_response_format",
    "validate_size",
    "validate_stream",
]

MAX_PROMPT_CHARS: Final = 4000
MAX_MODEL_ID_CHARS: Final = 128
MAX_SIZE_CHARS: Final = 32
MAX_QUALITY_CHARS: Final = 32
MAX_N: Final = 4
MAX_EDIT_IMAGES: Final = 16
MAX_IMAGE_BYTES: Final = 8 * 1024 * 1024
MAX_RESULT_IMAGE_BYTES: Final = 25 * 1024 * 1024
MAX_FILENAME_CHARS: Final = 128
MAX_MIME_CHARS: Final = 64
MAX_REVISED_PROMPT_CHARS: Final = 4000

RESPONSE_FORMAT_B64_JSON: Final = "b64_json"
RESPONSE_FORMAT_URL: Final = "url"
SUPPORTED_RESPONSE_FORMATS: Final = frozenset(
    {RESPONSE_FORMAT_B64_JSON, RESPONSE_FORMAT_URL}
)
SUPPORTED_OUTPUT_FORMATS: Final = frozenset({"png", "jpeg", "webp"})
SUPPORTED_BACKGROUNDS: Final = frozenset({"transparent", "opaque", "auto"})
SUPPORTED_MODERATIONS: Final = frozenset({"low", "auto"})
MIN_OUTPUT_COMPRESSION: Final = 0
MAX_OUTPUT_COMPRESSION: Final = 100

INVALID_REQUEST: Final = "invalid_request"
INVALID_PROMPT: Final = "invalid_prompt"
INVALID_MODEL: Final = "invalid_model"
INVALID_N: Final = "invalid_n"
STREAM_UNSUPPORTED: Final = "stream_unsupported"
RESPONSE_FORMAT_UNSUPPORTED: Final = "response_format_unsupported"
INVALID_SIZE: Final = "invalid_size"
INVALID_QUALITY: Final = "invalid_quality"
INVALID_IMAGE: Final = "invalid_image"
INVALID_MASK: Final = "invalid_mask"
INVALID_RESULT: Final = "invalid_result"
MODEL_NOT_FOUND: Final = "model_not_found"
EDIT_UNSUPPORTED: Final = "edit_unsupported"
N_EXCEEDS_MODEL_LIMIT: Final = "n_exceeds_model_limit"
SIZE_UNSUPPORTED: Final = "size_unsupported"

ERROR_CODES: Final = frozenset(
    {
        INVALID_REQUEST,
        INVALID_PROMPT,
        INVALID_MODEL,
        INVALID_N,
        STREAM_UNSUPPORTED,
        RESPONSE_FORMAT_UNSUPPORTED,
        INVALID_SIZE,
        INVALID_QUALITY,
        INVALID_IMAGE,
        INVALID_MASK,
        INVALID_RESULT,
        MODEL_NOT_FOUND,
        EDIT_UNSUPPORTED,
        N_EXCEEDS_MODEL_LIMIT,
        SIZE_UNSUPPORTED,
    }
)

_SAFE_CODE: Final = INVALID_REQUEST
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# prompt 允许换行与制表符，其余 C0/DEL 一律拒绝。
_PROMPT_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PATH_SEPARATORS: Final = ("/", "\\")


class ImageContractError(ValueError):
    """固定 code 的图片契约错误；消息与 repr 只含 code。"""

    def __init__(self, code: str) -> None:
        resolved = code if code in ERROR_CODES else _SAFE_CODE
        self.code = resolved
        super().__init__(resolved)

    def __repr__(self) -> str:
        return f"ImageContractError(code={self.code!r})"


def _require_text(
    value: object,
    *,
    code: str,
    max_chars: int,
    allow_newlines: bool = False,
) -> str:
    if not isinstance(value, str):
        raise ImageContractError(code)
    # 控制字符在去空白之前检查：``str.strip`` 会吃掉部分 C0 字符。
    pattern = _PROMPT_CONTROL_RE if allow_newlines else _CONTROL_RE
    if pattern.search(value) is not None:
        raise ImageContractError(code)
    text = value.strip()
    if not text or len(text) > max_chars:
        raise ImageContractError(code)
    return text


def _optional_text(value: object, *, code: str, max_chars: int) -> str | None:
    if value is None:
        return None
    return _require_text(value, code=code, max_chars=max_chars)


def validate_prompt(value: object) -> str:
    return _require_text(
        value,
        code=INVALID_PROMPT,
        max_chars=MAX_PROMPT_CHARS,
        allow_newlines=True,
    )


def validate_model_id(value: object) -> str:
    return _require_text(value, code=INVALID_MODEL, max_chars=MAX_MODEL_ID_CHARS)


def validate_n(value: object) -> int:
    # ``type(...) is int`` 排除 bool（bool 不是合法数量）。
    if type(value) is not int or not 1 <= value <= MAX_N:
        raise ImageContractError(INVALID_N)
    return value


def validate_stream(value: object) -> bool:
    """``stream`` 只接受真正的 bool；true 表示 SSE 流式返回。"""
    if type(value) is not bool:
        raise ImageContractError(INVALID_REQUEST)
    return value


def validate_response_format(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in SUPPORTED_RESPONSE_FORMATS:
        raise ImageContractError(RESPONSE_FORMAT_UNSUPPORTED)
    return value


def validate_size(value: object) -> str | None:
    return _optional_text(value, code=INVALID_SIZE, max_chars=MAX_SIZE_CHARS)


def validate_quality(value: object) -> str | None:
    return _optional_text(value, code=INVALID_QUALITY, max_chars=MAX_QUALITY_CHARS)


def validate_output_format(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ImageContractError(INVALID_REQUEST)
    normalized = value.strip().lower()
    if normalized == "jpg":
        normalized = "jpeg"
    if normalized not in SUPPORTED_OUTPUT_FORMATS:
        raise ImageContractError(INVALID_REQUEST)
    return normalized


def validate_output_compression(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not MIN_OUTPUT_COMPRESSION <= value <= MAX_OUTPUT_COMPRESSION:
        raise ImageContractError(INVALID_REQUEST)
    return value


def validate_background(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in SUPPORTED_BACKGROUNDS:
        raise ImageContractError(INVALID_REQUEST)
    return value


def validate_moderation(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in SUPPORTED_MODERATIONS:
        raise ImageContractError(INVALID_REQUEST)
    return value


def _as_tuple(value: object, *, code: str) -> tuple[object, ...]:
    if isinstance(value, (str, bytes, bytearray, dict)):
        raise ImageContractError(code)
    if not isinstance(value, Sequence):
        raise ImageContractError(code)
    return tuple(value)


@dataclass(frozen=True, slots=True)
class ImageInput:
    """单个输入图片；bytes 不进入 ``repr``。"""

    data: bytes = field(repr=False)
    filename: str | None = None
    mime: str | None = None

    def __post_init__(self) -> None:
        if type(self.data) is not bytes:
            raise ImageContractError(INVALID_IMAGE)
        if not 1 <= len(self.data) <= MAX_IMAGE_BYTES:
            raise ImageContractError(INVALID_IMAGE)
        if self.filename is not None:
            name = _require_text(
                self.filename, code=INVALID_IMAGE, max_chars=MAX_FILENAME_CHARS
            )
            if name in {".", ".."} or any(sep in name for sep in _PATH_SEPARATORS):
                raise ImageContractError(INVALID_IMAGE)
            object.__setattr__(self, "filename", name)
        if self.mime is not None:
            object.__setattr__(
                self,
                "mime",
                _require_text(self.mime, code=INVALID_IMAGE, max_chars=MAX_MIME_CHARS),
            )


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    """已校验的生成请求；不产生任何上游请求。"""

    prompt: str = field(repr=False)
    model: str = ""
    n: int = 1
    size: str | None = None
    quality: str | None = None
    response_format: str | None = None
    stream: bool = False
    output_format: str | None = None
    output_compression: int | None = None
    background: str | None = None
    moderation: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "prompt", validate_prompt(self.prompt))
        object.__setattr__(self, "model", validate_model_id(self.model))
        object.__setattr__(self, "n", validate_n(self.n))
        object.__setattr__(self, "stream", validate_stream(self.stream))
        object.__setattr__(self, "response_format", validate_response_format(self.response_format))
        object.__setattr__(self, "size", validate_size(self.size))
        object.__setattr__(self, "quality", validate_quality(self.quality))
        object.__setattr__(self, "output_format", validate_output_format(self.output_format))
        object.__setattr__(self, "output_compression", validate_output_compression(self.output_compression))
        object.__setattr__(self, "background", validate_background(self.background))
        object.__setattr__(self, "moderation", validate_moderation(self.moderation))
        if self.background == "transparent" and self.output_format == "jpeg":
            raise ImageContractError(INVALID_REQUEST)


@dataclass(frozen=True, slots=True)
class EditRequest:
    """已校验的编辑请求；图片与 mask 不进入 ``repr``。"""

    prompt: str = field(repr=False)
    model: str = ""
    images: tuple[ImageInput, ...] = field(default=(), repr=False)
    mask: ImageInput | None = field(default=None, repr=False)
    n: int = 1
    size: str | None = None
    quality: str | None = None
    response_format: str | None = None
    stream: bool = False
    output_format: str | None = None
    output_compression: int | None = None
    background: str | None = None
    moderation: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "prompt", validate_prompt(self.prompt))
        object.__setattr__(self, "model", validate_model_id(self.model))
        object.__setattr__(self, "n", validate_n(self.n))
        object.__setattr__(self, "stream", validate_stream(self.stream))
        object.__setattr__(self, "response_format", validate_response_format(self.response_format))
        object.__setattr__(self, "size", validate_size(self.size))
        object.__setattr__(self, "quality", validate_quality(self.quality))
        object.__setattr__(self, "images", _validate_images(self.images))
        object.__setattr__(self, "mask", _validate_mask(self.mask))
        object.__setattr__(self, "output_format", validate_output_format(self.output_format))
        object.__setattr__(self, "output_compression", validate_output_compression(self.output_compression))
        object.__setattr__(self, "background", validate_background(self.background))
        object.__setattr__(self, "moderation", validate_moderation(self.moderation))
        if self.background == "transparent" and self.output_format == "jpeg":
            raise ImageContractError(INVALID_REQUEST)


def _validate_images(value: object) -> tuple[ImageInput, ...]:
    items = _as_tuple(value, code=INVALID_IMAGE)
    if not 1 <= len(items) <= MAX_EDIT_IMAGES:
        raise ImageContractError(INVALID_IMAGE)
    for item in items:
        if not isinstance(item, ImageInput):
            raise ImageContractError(INVALID_IMAGE)
    return items  # type: ignore[return-value]


def _validate_mask(value: object) -> ImageInput | None:
    if value is None:
        return None
    if isinstance(value, ImageInput):
        return value
    items = _as_tuple(value, code=INVALID_MASK)
    if len(items) > 1:
        raise ImageContractError(INVALID_MASK)
    if not items:
        return None
    if not isinstance(items[0], ImageInput):
        raise ImageContractError(INVALID_MASK)
    return items[0]


def build_generation_request(
    *,
    prompt: object,
    model: object,
    n: object = 1,
    size: object = None,
    quality: object = None,
    response_format: object = None,
    stream: object = False,
    output_format: object = None,
    output_compression: object = None,
    background: object = None,
    moderation: object = None,
) -> GenerationRequest:
    return GenerationRequest(
        prompt=prompt,  # type: ignore[arg-type]
        model=model,  # type: ignore[arg-type]
        n=n,  # type: ignore[arg-type]
        size=size,  # type: ignore[arg-type]
        quality=quality,  # type: ignore[arg-type]
        response_format=response_format,  # type: ignore[arg-type]
        stream=stream,  # type: ignore[arg-type]
        output_format=output_format,  # type: ignore[arg-type]
        output_compression=output_compression,  # type: ignore[arg-type]
        background=background,  # type: ignore[arg-type]
        moderation=moderation,  # type: ignore[arg-type]
    )


def build_edit_request(
    *,
    prompt: object,
    model: object,
    images: object,
    mask: object = None,
    n: object = 1,
    size: object = None,
    quality: object = None,
    response_format: object = None,
    stream: object = False,
    output_format: object = None,
    output_compression: object = None,
    background: object = None,
    moderation: object = None,
) -> EditRequest:
    return EditRequest(
        prompt=prompt,  # type: ignore[arg-type]
        model=model,  # type: ignore[arg-type]
        images=images,  # type: ignore[arg-type]
        mask=mask,  # type: ignore[arg-type]
        n=n,  # type: ignore[arg-type]
        size=size,  # type: ignore[arg-type]
        quality=quality,  # type: ignore[arg-type]
        response_format=response_format,  # type: ignore[arg-type]
        stream=stream,  # type: ignore[arg-type]
        output_format=output_format,  # type: ignore[arg-type]
        output_compression=output_compression,  # type: ignore[arg-type]
        background=background,  # type: ignore[arg-type]
        moderation=moderation,  # type: ignore[arg-type]
    )


@dataclass(frozen=True, slots=True)
class GeneratedImage:
    """单张结果：只有 bytes 与可选改写提示词。"""

    data: bytes = field(repr=False)
    revised_prompt: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if type(self.data) is not bytes:
            raise ImageContractError(INVALID_RESULT)
        if not 1 <= len(self.data) <= MAX_RESULT_IMAGE_BYTES:
            raise ImageContractError(INVALID_RESULT)
        if self.revised_prompt is not None:
            object.__setattr__(
                self,
                "revised_prompt",
                _require_text(
                    self.revised_prompt,
                    code=INVALID_RESULT,
                    max_chars=MAX_REVISED_PROMPT_CHARS,
                    allow_newlines=True,
                ),
            )


@dataclass(frozen=True, slots=True)
class ImageResult:
    """结果集合：不携带 base64/URL 字段。"""

    images: tuple[GeneratedImage, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        items = _as_tuple(self.images, code=INVALID_RESULT)
        if not 1 <= len(items) <= MAX_N:
            raise ImageContractError(INVALID_RESULT)
        for item in items:
            if not isinstance(item, GeneratedImage):
                raise ImageContractError(INVALID_RESULT)
        object.__setattr__(self, "images", items)
