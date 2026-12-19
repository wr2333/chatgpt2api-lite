"""显式模型目录：空默认目录 + 严格模型条目 + 能力校验。

安全边界：

* 目录里没有任何默认真实模型名：:data:`EMPTY_CATALOG` 为空，未知模型固定
  ``model_not_found``；
* :class:`ModelEntry` 的公共 ID、允许尺寸、``max_n``、编辑能力与默认响应格式
  全部**由条目显式声明**并严格校验；模块不内置任何模型名/尺寸/上游默认格式，
  只有解析已校验 DTO 时才使用条目自己的默认响应格式；
* 目录只校验已校验 DTO 的模型能力（存在性、``n`` 上限、尺寸、编辑能力）并给出
  解析后的契约；不生成上游请求、不读取凭据、不产生图片；
* :class:`ResolvedGeneration` / :class:`ResolvedEdit` 是 public frozen 契约，**直接
  构造**时也复用 DTO 的 prompt / images / mask 校验规则（不只依赖
  ``ModelCatalog.resolve_*`` 路径）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from app.images.models import (
    EDIT_UNSUPPORTED,
    EditRequest,
    GenerationRequest,
    ImageContractError,
    ImageInput,
    INVALID_REQUEST,
    MODEL_NOT_FOUND,
    N_EXCEEDS_MODEL_LIMIT,
    RESPONSE_FORMAT_UNSUPPORTED,
    SIZE_UNSUPPORTED,
    validate_model_id,
    validate_n,
    validate_prompt,
    validate_quality,
    validate_output_format,
    validate_output_compression,
    validate_background,
    validate_moderation,
    validate_response_format,
    validate_size,
    # 与 GenerationRequest/EditRequest 共用同一套 images/mask 规则（含
    # ``MAX_EDIT_IMAGES`` 上限与 ``ImageInput`` 类型），避免两套实现漂移。
    _validate_images,
    _validate_mask,
)

__all__ = [
    "EMPTY_CATALOG",
    "ModelCatalog",
    "ModelEntry",
    "ResolvedEdit",
    "ResolvedGeneration",
]


@dataclass(frozen=True, slots=True)
class ModelEntry:
    """一个显式模型条目；不含真实上游模型标识。"""

    id: str
    allowed_sizes: tuple[str, ...]
    # 必填：每个条目必须显式声明自己的默认响应格式。
    default_response_format: str
    max_n: int = 1
    supports_edit: bool = False
    # 上游按自然语言提示解释尺寸：允许任意 ``WxH``（仍受 validate_size 限长）。
    allow_any_size: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", validate_model_id(self.id))
        sizes = self.allowed_sizes
        if isinstance(sizes, (str, bytes, bytearray, dict)) or not isinstance(
            sizes, Sequence
        ):
            raise ImageContractError(INVALID_REQUEST)
        cleaned = tuple(validate_size(item) for item in sizes)
        if not cleaned or any(item is None for item in cleaned):
            raise ImageContractError(INVALID_REQUEST)
        if len(set(cleaned)) != len(cleaned):
            raise ImageContractError(INVALID_REQUEST)
        object.__setattr__(self, "allowed_sizes", cleaned)
        object.__setattr__(self, "max_n", validate_n(self.max_n))
        if type(self.supports_edit) is not bool:
            raise ImageContractError(INVALID_REQUEST)
        if type(self.allow_any_size) is not bool:
            raise ImageContractError(INVALID_REQUEST)
        default_format = validate_response_format(self.default_response_format)
        if default_format is None:
            raise ImageContractError(RESPONSE_FORMAT_UNSUPPORTED)
        object.__setattr__(self, "default_response_format", default_format)

    def allows_size(self, size: str | None) -> bool:
        if size is None or self.allow_any_size:
            return True
        return size in self.allowed_sizes


@dataclass(frozen=True, slots=True)
class ResolvedGeneration:
    """目录校验后的生成契约（由目录产出，不构造上游请求）。"""

    entry: ModelEntry
    prompt: str = field(repr=False)
    n: int
    size: str | None
    response_format: str
    quality: str | None = None
    stream: bool = False
    output_format: str | None = None
    output_compression: int | None = None
    background: str | None = None
    moderation: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.entry, ModelEntry):
            raise ImageContractError(INVALID_REQUEST)
        object.__setattr__(self, "prompt", validate_prompt(self.prompt))
        object.__setattr__(self, "n", validate_n(self.n))
        object.__setattr__(self, "output_format", validate_output_format(self.output_format))
        object.__setattr__(self, "output_compression", validate_output_compression(self.output_compression))
        object.__setattr__(self, "background", validate_background(self.background))
        object.__setattr__(self, "moderation", validate_moderation(self.moderation))
        if self.background == "transparent" and self.output_format == "jpeg":
            raise ImageContractError(INVALID_REQUEST)
        if self.n > self.entry.max_n:
            raise ImageContractError(N_EXCEEDS_MODEL_LIMIT)
        size = validate_size(self.size)
        if not self.entry.allows_size(size):
            raise ImageContractError(SIZE_UNSUPPORTED)
        object.__setattr__(self, "size", size)
        object.__setattr__(self, "quality", validate_quality(self.quality))
        if type(self.stream) is not bool:
            raise ImageContractError(INVALID_REQUEST)
        response_format = validate_response_format(self.response_format)
        if response_format is None:
            raise ImageContractError(RESPONSE_FORMAT_UNSUPPORTED)
        object.__setattr__(self, "response_format", response_format)


@dataclass(frozen=True, slots=True)
class ResolvedEdit:
    """目录校验后的编辑契约；图片与 mask 不进入 ``repr``。"""

    entry: ModelEntry
    prompt: str = field(repr=False)
    images: tuple[ImageInput, ...] = field(repr=False)
    response_format: str
    n: int = 1
    size: str | None = None
    quality: str | None = None
    stream: bool = False
    mask: ImageInput | None = field(default=None, repr=False)
    output_format: str | None = None
    output_compression: int | None = None
    background: str | None = None
    moderation: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.entry, ModelEntry):
            raise ImageContractError(INVALID_REQUEST)
        if not self.entry.supports_edit:
            raise ImageContractError(EDIT_UNSUPPORTED)
        object.__setattr__(self, "prompt", validate_prompt(self.prompt))
        object.__setattr__(self, "images", _validate_images(self.images))
        object.__setattr__(self, "mask", _validate_mask(self.mask))
        object.__setattr__(self, "output_format", validate_output_format(self.output_format))
        object.__setattr__(self, "output_compression", validate_output_compression(self.output_compression))
        object.__setattr__(self, "background", validate_background(self.background))
        object.__setattr__(self, "moderation", validate_moderation(self.moderation))
        if self.background == "transparent" and self.output_format == "jpeg":
            raise ImageContractError(INVALID_REQUEST)
        object.__setattr__(self, "n", validate_n(self.n))
        if self.n > self.entry.max_n:
            raise ImageContractError(N_EXCEEDS_MODEL_LIMIT)
        size = validate_size(self.size)
        if not self.entry.allows_size(size):
            raise ImageContractError(SIZE_UNSUPPORTED)
        object.__setattr__(self, "size", size)
        object.__setattr__(self, "quality", validate_quality(self.quality))
        if type(self.stream) is not bool:
            raise ImageContractError(INVALID_REQUEST)
        response_format = validate_response_format(self.response_format)
        if response_format is None:
            raise ImageContractError(RESPONSE_FORMAT_UNSUPPORTED)
        object.__setattr__(self, "response_format", response_format)


@dataclass(frozen=True, slots=True)
class ModelCatalog:
    """显式模型目录；默认构造为空目录（无默认真实模型）。"""

    entries: tuple[ModelEntry, ...] = ()

    def __post_init__(self) -> None:
        entries = self.entries
        if isinstance(entries, (str, bytes, bytearray, dict)) or not isinstance(
            entries, Sequence
        ):
            raise ImageContractError(INVALID_REQUEST)
        items = tuple(entries)
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, ModelEntry):
                raise ImageContractError(INVALID_REQUEST)
            if item.id in seen:
                raise ImageContractError(INVALID_REQUEST)
            seen.add(item.id)
        object.__setattr__(self, "entries", items)

    def ids(self) -> tuple[str, ...]:
        return tuple(entry.id for entry in self.entries)

    def find(self, model_id: object) -> ModelEntry | None:
        if not isinstance(model_id, str):
            return None
        for entry in self.entries:
            if entry.id == model_id:
                return entry
        return None

    def require(self, model_id: object) -> ModelEntry:
        entry = self.find(model_id)
        if entry is None:
            raise ImageContractError(MODEL_NOT_FOUND)
        return entry

    def resolve_generation(self, request: object) -> ResolvedGeneration:
        if not isinstance(request, GenerationRequest):
            raise ImageContractError(INVALID_REQUEST)
        entry = self.require(request.model)
        return ResolvedGeneration(
            entry=entry,
            prompt=request.prompt,
            n=request.n,
            size=request.size,
            quality=request.quality,
            stream=request.stream,
            response_format=(
                entry.default_response_format
                if request.response_format is None
                else request.response_format
            ),
            output_format=request.output_format,
            output_compression=request.output_compression,
            background=request.background,
            moderation=request.moderation,
        )

    def resolve_edit(self, request: object) -> ResolvedEdit:
        if not isinstance(request, EditRequest):
            raise ImageContractError(INVALID_REQUEST)
        entry = self.require(request.model)
        if not entry.supports_edit:
            raise ImageContractError(EDIT_UNSUPPORTED)
        return ResolvedEdit(
            entry=entry,
            prompt=request.prompt,
            images=request.images,
            response_format=(
                entry.default_response_format
                if request.response_format is None
                else request.response_format
            ),
            n=request.n,
            size=request.size,
            quality=request.quality,
            stream=request.stream,
            mask=request.mask,
            output_format=request.output_format,
            output_compression=request.output_compression,
            background=request.background,
            moderation=request.moderation,
        )


EMPTY_CATALOG: Final = ModelCatalog()
