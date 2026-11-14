"""图片领域的纯 Python 契约：DTO、空模型目录、适配器协议与媒体签名。

本包不含真实模型名、上游请求、凭据读取、图片生成或媒体读写；对外暴露面
只有值对象、固定错误码、占位适配器与签名纯函数。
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
    build_edit_request,
    build_generation_request,
)
from app.images.signing import (
    KEY_BYTES,
    MEDIA_PATH_PREFIX,
    MediaSignatureError,
    SIGNATURE_VERSION,
    build_media_path,
    build_media_url,
    normalize_public_base_url,
    parse_media_path,
    sign_image_id,
    verify_image_id,
    verify_media_path,
)

__all__ = [
    "EMPTY_CATALOG",
    "EditRequest",
    "GeneratedImage",
    "GenerationRequest",
    "ImageContractError",
    "ImageInput",
    "ImageResult",
    "KEY_BYTES",
    "LOCAL_ACCOUNT_ID_PATTERN",
    "MAX_EDIT_IMAGES",
    "MAX_IMAGE_BYTES",
    "MAX_N",
    "MAX_PROMPT_CHARS",
    "MAX_TIMEOUT_SECONDS",
    "MEDIA_PATH_PREFIX",
    "MediaSignatureError",
    "ModelCatalog",
    "ModelEntry",
    "RESPONSE_FORMAT_B64_JSON",
    "RESPONSE_FORMAT_URL",
    "ResolvedEdit",
    "ResolvedGeneration",
    "SIGNATURE_VERSION",
    "SUPPORTED_RESPONSE_FORMATS",
    "UnconfiguredImageAdapter",
    "UpstreamImageAdapter",
    "UpstreamNotConfigured",
    "build_edit_request",
    "build_generation_request",
    "build_media_path",
    "build_media_url",
    "is_local_account_id",
    "is_valid_timeout",
    "normalize_public_base_url",
    "parse_media_path",
    "sign_image_id",
    "verify_image_id",
    "verify_media_path",
]
