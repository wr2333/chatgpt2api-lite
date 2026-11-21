"""对外图片模型目录：把 OpenAI 风格模型名映射到同一条 ChatGPT 图片链路。

* 目录条目显式声明尺寸策略、``max_n``、编辑能力与默认响应格式；
* 尺寸交给上游按自然语言提示解释，因此 ``allow_any_size=True``（仍受
  ``MAX_SIZE_CHARS`` 限长与去空白校验）；
* 目录 ID 就是实际上游模型 ID；计划前缀（``plus-`` / ``team-`` / ``pro-``）
  只用于挑选账号套餐，并在发送上游请求前剥离。
"""

from __future__ import annotations

from typing import Final

from app.images.catalog import ModelCatalog, ModelEntry
from app.images.models import RESPONSE_FORMAT_B64_JSON

__all__ = [
    "DEFAULT_IMAGE_MODEL",
    "IMAGE_CATALOG",
    "IMAGE_MODEL_IDS",
    "plan_type_for_model",
]

DEFAULT_IMAGE_MODEL: Final = "gpt-image-2"

_COMMON_SIZES: Final = (
    "auto",
    "512x512",
    "1024x1024",
    "1024x1536",
    "1536x1024",
    "1024x1792",
    "1792x1024",
)

IMAGE_CATALOG: Final = ModelCatalog(
    entries=(
        ModelEntry(
            id="gpt-image-2",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-2.5-flare",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-2.5-sunburst",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-2.5",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-2.6-flare",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-2.6-sunburst",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-2.6",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-1",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="gpt-image-1-mini",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="dall-e-3",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=1,
            supports_edit=False,
        ),
        ModelEntry(
            id="plus-gpt-image-2",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="team-gpt-image-2",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
        ModelEntry(
            id="pro-gpt-image-2",
            allowed_sizes=_COMMON_SIZES,
            allow_any_size=True,
            default_response_format=RESPONSE_FORMAT_B64_JSON,
            max_n=4,
            supports_edit=True,
        ),
    )
)

IMAGE_MODEL_IDS: Final = IMAGE_CATALOG.ids()


def plan_type_for_model(model: str) -> str | None:
    """``plus-gpt-image-2`` → ``plus``；普通模型返回 ``None``。"""
    value = str(model or "").strip().lower()
    for prefix in ("plus-", "team-", "pro-"):
        if value.startswith(prefix):
            return prefix[:-1]
    return None
