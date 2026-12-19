"""图片领域的纯 Python 契约：DTO、空模型目录与适配器协议。

本包不含真实模型名、上游请求、凭据读取、图片生成或媒体读写；对外暴露面
只有值对象、固定错误码与占位适配器。
"""

from __future__ import annotations

from app.images.adapter import (
    LOCAL_ACCOUNT_ID_PATTERN,
    MAX_TIMEOUT_SECONDS,
    UnconfiguredImageAdapter,
    UpstreamImageAdapter,
    UpstreamNotConfigured,
    is_local_account_id,
    is_valid_timeout,
)
from app.images.catalog import (
    EMPTY_CATALOG,
    ModelCatalog,
    ModelEntry,
    ResolvedEdit,
    ResolvedGeneration,
)
from app.images.models import (
    EditRequest,
    GeneratedImage,
    GenerationRequest,
    ImageContractError,
    ImageInput,
    ImageResult,
    MAX_EDIT_IMAGES,
    MAX_IMAGE_BYTES,
    MAX_N,
    MAX_PROMPT_CHARS,
    RESPONSE_FORMAT_B64_JSON,
    RESPONSE_FORMAT_URL,
    SUPPORTED_RESPONSE_FORMATS,
    SUPPORTED_OUTPUT_FORMATS,
    SUPPORTED_BACKGROUNDS,
    SUPPORTED_MODERATIONS,
    MIN_OUTPUT_COMPRESSION,
    MAX_OUTPUT_COMPRESSION,
    validate_output_format,
    validate_output_compression,
    validate_background,
    validate_moderation,
    build_edit_request,
    build_generation_request,
)

__all__ = [
    "EMPTY_CATALOG",
    "EditRequest",
    "GeneratedImage",
    "GenerationRequest",
    "ImageContractError",
    "ImageInput",
    "ImageResult",
    "LOCAL_ACCOUNT_ID_PATTERN",
    "MAX_EDIT_IMAGES",
    "MAX_IMAGE_BYTES",
    "MAX_N",
    "MAX_PROMPT_CHARS",
    "MAX_TIMEOUT_SECONDS",
    "ModelCatalog",
    "ModelEntry",
    "RESPONSE_FORMAT_B64_JSON",
    "RESPONSE_FORMAT_URL",
    "ResolvedEdit",
    "ResolvedGeneration",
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
    "UnconfiguredImageAdapter",
    "UpstreamImageAdapter",
    "UpstreamNotConfigured",
    "build_edit_request",
    "build_generation_request",
    "is_local_account_id",
    "is_valid_timeout",
]
