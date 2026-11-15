"""管理面图片库安全视图（Phase 5C）：纯数据模型，无 I/O。

边界：

* 只描述可以安全展示的元数据：``id``（页面只显示掩码）、``format``、
  ``bytes``、``created_at``/``expires_at``/``deleted_at`` 与派生 ``state``；
  **绝不包含**账号关联、相对/绝对路径、SHA-256、令牌摘要或任何明文令牌；
* 完整本地 ID 只为已批准的表单 ``action`` 路径存在，页面可见文本始终是
  :attr:`AdminImageListItem.masked_id`；``repr`` 也只保留掩码与状态；
* 批量选择固定上限 100、严格 32hex 且不允许重复；任何非法输入都抛固定
  ``invalid_input``（路由层映射固定 400），绝不静默丢弃或去重；
* 本模块不读写文件/数据库、不访问网络、不记录日志。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from app.media.models import (
    INVALID_INPUT,
    require_format,
    require_image_id,
    media_error,
)

__all__ = [
    "ADMIN_IMAGE_PAGE_SIZE",
    "AdminImageListItem",
    "MAX_TAGS",
    "MAX_ZIP_IMAGES",
    "normalize_tag",
    "normalize_tags",
    "AdminImagePage",
    "ImageState",
    "MAX_BATCH_IMAGES",
    "image_state_for",
    "mask_image_id",
    "require_batch_ids",
]

ADMIN_IMAGE_PAGE_SIZE = 25
MAX_BATCH_IMAGES = 100
MASKED_ID_HEAD_LENGTH = 6
MASKED_ID_TAIL_LENGTH = 6
MASKED_ID_ELLIPSIS = "..."


class ImageState(str, Enum):
    """派生状态：只由 ``deleted_at``/``expires_at`` 与当前时间决定。"""

    ACTIVE = "active"
    EXPIRED = "expired"
    DELETED = "deleted"

    @classmethod
    def parse(cls, value: object) -> "ImageState":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            for member in cls:
                if member.value == value:
                    return member
        raise media_error(INVALID_INPUT)


def image_state_for(
    *, expires_at: str | None, deleted_at: str | None, now: str
) -> ImageState:
    """派生状态；未被删除且未过期（含永久）为 ``active``。"""
    if deleted_at is not None:
        return ImageState.DELETED
    if expires_at is not None and expires_at <= now:
        return ImageState.EXPIRED
    return ImageState.ACTIVE


def mask_image_id(value: object) -> str:
    """把 32hex 图片 ID 掩码成固定前/后 6 位（结果永远短于完整 ID）。"""
    image_id = require_image_id(value)
    return (
        image_id[:MASKED_ID_HEAD_LENGTH]
        + MASKED_ID_ELLIPSIS
        + image_id[-MASKED_ID_TAIL_LENGTH:]
    )


_TAG_RE = re.compile(r"\A[a-z0-9_-]{1,32}\Z")
MAX_TAGS = 10
MAX_ZIP_IMAGES = 20


def normalize_tag(value: object) -> str:
    """规范化标签：小写 + 1..32 位 ``[a-z0-9_-]``。"""
    if not isinstance(value, str):
        raise media_error(INVALID_INPUT)
    tag = value.strip().lower()
    if _TAG_RE.fullmatch(tag) is None:
        raise media_error(INVALID_INPUT)
    return tag


def normalize_tags(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items: object = (value,)
    else:
        try:
            items = tuple(value)  # type: ignore[arg-type]
        except TypeError:
            raise media_error(INVALID_INPUT) from None
    tags: list[str] = []
    for item in items:
        tag = normalize_tag(item)
        if tag not in tags:
            tags.append(tag)
    if len(tags) > MAX_TAGS:
        raise media_error(INVALID_INPUT)
    return tuple(tags)


@dataclass(frozen=True, slots=True)
class AdminImageListItem:
    """一条只读安全列表项（页面只展示掩码 ID 与公开元数据）。"""

    id: str
    format: str
    bytes: int
    created_at: str
    expires_at: str | None
    deleted_at: str | None
    state: ImageState
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", require_image_id(self.id))
        object.__setattr__(self, "format", require_format(self.format))
        if type(self.bytes) is not int or self.bytes <= 0:
            raise media_error(INVALID_INPUT)
        if not isinstance(self.created_at, str) or not self.created_at:
            raise media_error(INVALID_INPUT)
        for name in ("expires_at", "deleted_at"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value):
                raise media_error(INVALID_INPUT)
        object.__setattr__(self, "state", ImageState.parse(self.state))
        object.__setattr__(self, "tags", normalize_tags(self.tags))

    @property
    def masked_id(self) -> str:
        return mask_image_id(self.id)

    def __repr__(self) -> str:  # 只保留掩码与状态，避免完整 ID 进入日志/调试输出
        return (
            f"AdminImageListItem(masked_id={self.masked_id!r}, "
            f"state={self.state.value!r})"
        )


@dataclass(frozen=True, slots=True)
class AdminImagePage:
    """管理面分页结果：页面大小固定、页码从 1 开始。"""

    items: tuple[AdminImageListItem, ...]
    page: int
    page_size: int
    total: int

    def __post_init__(self) -> None:
        if not isinstance(self.items, tuple):
            raise media_error(INVALID_INPUT)
        for item in self.items:
            if not isinstance(item, AdminImageListItem):
                raise media_error(INVALID_INPUT)
        if type(self.page) is not int or self.page < 1:
            raise media_error(INVALID_INPUT)
        if type(self.page_size) is not int or self.page_size < 1:
            raise media_error(INVALID_INPUT)
        if type(self.total) is not int or self.total < 0:
            raise media_error(INVALID_INPUT)

    @property
    def total_pages(self) -> int:
        """空结果也算 1 页，保证页码恒在 ``1..total_pages``。"""
        return max(1, (self.total + self.page_size - 1) // self.page_size)

    @property
    def has_previous(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.total_pages


def require_batch_ids(values: object) -> tuple[str, ...]:
    """批量选择：1..100 个严格唯一 32hex 本地 ID；任何非法输入固定错误。"""
    if not isinstance(values, (list, tuple)):
        raise media_error(INVALID_INPUT)
    if not values or len(values) > MAX_BATCH_IMAGES:
        raise media_error(INVALID_INPUT)
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        image_id = require_image_id(value)
        if image_id in seen:
            raise media_error(INVALID_INPUT)
        seen.add(image_id)
        cleaned.append(image_id)
    return tuple(cleaned)
