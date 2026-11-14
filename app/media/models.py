"""媒体结果元数据内核（Phase 5B）：纯函数，无 I/O。

边界：

* 只接受 PNG/JPEG/WebP 的**固定魔数**，声明格式必须与魔数一致；
* 大小只由调用方传入的 ``limit``（生产为 ``Settings.result_max_bytes``）约束；
* 随机 opaque ID 为 32 位小写十六进制；相对路径只允许
  ``images/<32hex>.<png|jpg|webp>`` 一种形态，杜绝绝对路径与 ``..`` 穿越；
* ``StoredImage`` 的 ``repr`` 与全部错误消息只包含固定 code/公开元数据，
  **绝不携带图片字节、文件系统路径或 sha256**；
* 本模块不读写文件、不访问数据库/网络、不记录日志。
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Final, Mapping

__all__ = [
    "ACTIVE_FORMATS",
    "CLEANUP_FAILED",
    "DEFAULT_RETENTION_DAYS",
    "DOWNLOAD_TOKEN_BYTES",
    "DOWNLOAD_TOKEN_PURPOSE",
    "DOWNLOAD_TOKEN_TTL_SECONDS",
    "EXTENSIONS",
    "FORMAT_JPEG",
    "FORMAT_PNG",
    "FORMAT_WEBP",
    "IMAGE_DIRNAME",
    "MAX_URL_TTL_SECONDS",
    "MIME_TYPES",
    "MediaStorageError",
    "StoredImage",
    "detect_format",
    "expires_at_for",
    "format_utc",
    "is_image_id",
    "media_error",
    "mime_for_format",
    "new_download_token",
    "new_image_id",
    "relative_path",
    "require_download_token",
    "require_account_id",
    "require_format",
    "require_image_id",
    "require_image_bytes",
    "sha256_hex",
    "utc_now",
]

FORMAT_PNG: Final = "png"
FORMAT_JPEG: Final = "jpeg"
FORMAT_WEBP: Final = "webp"
ACTIVE_FORMATS: Final = (FORMAT_PNG, FORMAT_JPEG, FORMAT_WEBP)

# 相对路径扩展名（只影响文件名，不改变存储格式判定）。
EXTENSIONS: Final = {FORMAT_PNG: "png", FORMAT_JPEG: "jpg", FORMAT_WEBP: "webp"}
MIME_TYPES: Final = {
    FORMAT_PNG: "image/png",
    FORMAT_JPEG: "image/jpeg",
    FORMAT_WEBP: "image/webp",
}

IMAGE_DIRNAME: Final = "images"
DEFAULT_RETENTION_DAYS: Final = 30
MAX_URL_TTL_SECONDS: Final = 3_600

# 一次性下载令牌：明文长度下限 32 字节（随机）、固定 300 秒有效期、
# 用途标签固定；明文绝不落库，DB 只存域隔离的密钥化摘要。
DOWNLOAD_TOKEN_BYTES: Final = 32
DOWNLOAD_TOKEN_TTL_SECONDS: Final = 300
DOWNLOAD_TOKEN_PURPOSE: Final = "download"
MAX_DOWNLOAD_TOKEN_LENGTH: Final = 128

PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"
JPEG_SIGNATURE: Final = b"\xff\xd8\xff"
WEBP_RIFF: Final = b"RIFF"
WEBP_TAG: Final = b"WEBP"

# 固定安全错误码：消息与 repr 只含 code，不含任何输入内容。
INVALID_INPUT: Final = "invalid_input"
INVALID_FORMAT: Final = "invalid_format"
TOO_LARGE: Final = "too_large"
DISK_LOW: Final = "disk_low"
DISK_USAGE_FAILED: Final = "disk_usage_failed"
WRITE_FAILED: Final = "write_failed"
DB_FAILED: Final = "db_failed"
DELETE_FAILED: Final = "delete_failed"
CLEANUP_FAILED: Final = "cleanup_failed"
NOT_FOUND: Final = "not_found"

ERROR_CODES: Final = frozenset(
    {
        INVALID_INPUT,
        INVALID_FORMAT,
        TOO_LARGE,
        DISK_LOW,
        DISK_USAGE_FAILED,
        WRITE_FAILED,
        DB_FAILED,
        DELETE_FAILED,
        CLEANUP_FAILED,
        NOT_FOUND,
    }
)

_IMAGE_ID_RE: Final = re.compile(r"\A[0-9a-f]{32}\Z")
# 明文令牌只允许 URL-safe base64 字符（无空白/分隔符/引号），长度有上限。
_DOWNLOAD_TOKEN_RE: Final = re.compile(r"\A[A-Za-z0-9_-]{32,128}\Z")
_RELATIVE_PATH_RE: Final = re.compile(
    r"\Aimages/(?P<id>[0-9a-f]{32})\.(?P<ext>png|jpg|webp)\Z"
)
_SHA256_RE: Final = re.compile(r"\A[0-9a-f]{64}\Z")
_UTC_FORMAT: Final = "%Y-%m-%dT%H:%M:%S.%fZ"


class MediaStorageError(RuntimeError):
    """固定 code 的媒体错误；消息与 ``repr`` 只包含 code。"""

    def __init__(self, code: str) -> None:
        resolved = code if code in ERROR_CODES else INVALID_INPUT
        self.code = resolved
        super().__init__(resolved)

    def __repr__(self) -> str:  # pragma: no cover - 仅用于隐藏细节
        return f"MediaStorageError(code={self.code!r})"


def media_error(code: str = INVALID_INPUT) -> MediaStorageError:
    return MediaStorageError(code)


@dataclass(frozen=True, slots=True)
class StoredImage:
    """一条图片元数据（``repr`` 不包含 bytes/path/sha256/账号关联）。"""

    id: str
    account_id: str | None
    format: str
    bytes: int
    sha256: str
    path: str
    created_at: str
    expires_at: str | None
    deleted_at: str | None

    def __repr__(self) -> str:  # pragma: no cover - 仅用于隐藏细节
        return "StoredImage()"

    @property
    def mime_type(self) -> str:
        return mime_for_format(self.format)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_utc(moment: datetime) -> str:
    """UTC ISO-8601（微秒精度，``Z`` 结尾）；同一格式保证字符串可比。"""
    if not isinstance(moment, datetime):
        raise media_error(INVALID_INPUT)
    if moment.tzinfo is None:
        raise media_error(INVALID_INPUT)
    return moment.astimezone(timezone.utc).strftime(_UTC_FORMAT)


def expires_at_for(created: datetime, retention_days: int) -> datetime:
    if type(retention_days) is not int or retention_days <= 0:
        raise media_error(INVALID_INPUT)
    return created + timedelta(days=retention_days)


def is_image_id(value: object) -> bool:
    return isinstance(value, str) and _IMAGE_ID_RE.fullmatch(value) is not None


def require_image_id(value: object) -> str:
    if not is_image_id(value):
        raise media_error(INVALID_INPUT)
    return value  # type: ignore[return-value]


def new_image_id() -> str:
    """随机 32 位小写十六进制 ID（不可枚举，不暴露宿主路径）。"""
    return secrets.token_hex(16)


def new_download_token() -> str:
    """随机 URL-safe 明文下载令牌（32 字节熵；仅在 ``303 Location`` 出现一次）。"""
    return secrets.token_urlsafe(DOWNLOAD_TOKEN_BYTES)


def is_download_token(value: object) -> bool:
    return isinstance(value, str) and _DOWNLOAD_TOKEN_RE.fullmatch(value) is not None


def require_download_token(value: object) -> str:
    """严格校验明文令牌形态（URL-safe、32..128 字符）；非法固定 ``invalid_input``。"""
    if not is_download_token(value):
        raise media_error(INVALID_INPUT)
    return value  # type: ignore[return-value]


def require_account_id(value: object) -> str | None:
    """账号 ID 可为 None；非 None 必须是本地 32hex（不读取任何账号凭据）。"""
    if value is None:
        return None
    if not is_image_id(value):
        raise media_error(INVALID_INPUT)
    return value  # type: ignore[return-value]


def require_format(value: object) -> str:
    if not isinstance(value, str) or value not in ACTIVE_FORMATS:
        raise media_error(INVALID_FORMAT)
    return value


def mime_for_format(value: object) -> str:
    fmt = require_format(value)
    return MIME_TYPES[fmt]


def detect_format(data: object) -> str:
    """只按魔数判定格式；未知/空/截断一律 ``invalid_format``。"""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise media_error(INVALID_INPUT)
    payload = bytes(data)
    if len(payload) == 0:
        raise media_error(INVALID_FORMAT)
    if payload.startswith(PNG_SIGNATURE):
        return FORMAT_PNG
    if payload.startswith(JPEG_SIGNATURE):
        return FORMAT_JPEG
    if (
        len(payload) >= 12
        and payload[0:4] == WEBP_RIFF
        and payload[8:12] == WEBP_TAG
    ):
        return FORMAT_WEBP
    raise media_error(INVALID_FORMAT)


def require_image_bytes(data: object, *, limit: int) -> bytes:
    """校验字节数与大小上限，返回不可变 ``bytes``（不复制调用方对象）。"""
    if type(limit) is not int or limit <= 0:
        raise media_error(INVALID_INPUT)
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise media_error(INVALID_INPUT)
    payload = bytes(data)
    if len(payload) == 0:
        raise media_error(INVALID_INPUT)
    if len(payload) > limit:
        raise media_error(TOO_LARGE)
    return payload


def sha256_hex(data: bytes) -> str:
    if not isinstance(data, bytes):
        raise media_error(INVALID_INPUT)
    return hashlib.sha256(data).hexdigest()


def require_sha256(value: object) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise media_error(INVALID_INPUT)
    return value


def relative_path(image_id: object, fmt: object) -> str:
    clean_id = require_image_id(image_id)
    clean_format = require_format(fmt)
    return f"{IMAGE_DIRNAME}/{clean_id}.{EXTENSIONS[clean_format]}"


def parse_relative_path(value: object) -> tuple[str, str]:
    """严格解析相对路径，返回 ``(image_id, ext)``；任何其他形态都拒绝。"""
    if not isinstance(value, str):
        raise media_error(INVALID_INPUT)
    match = _RELATIVE_PATH_RE.fullmatch(value)
    if match is None:
        raise media_error(INVALID_INPUT)
    return match.group("id"), match.group("ext")


def image_from_row(values: Mapping[str, object]) -> StoredImage:
    """由数据库行构造元数据对象（不做额外 I/O；非法行视为内部错误）。"""
    try:
        image_id = require_image_id(values["id"])
        fmt = require_format(values["format"])
        size = values["bytes"]
        if type(size) is not int or size <= 0:
            raise media_error(INVALID_INPUT)
        digest = require_sha256(values["sha256"])
        path = values["path"]
        parse_relative_path(path)
        created_at = values["created_at"]
        if not isinstance(created_at, str) or not created_at:
            raise media_error(INVALID_INPUT)
        expires_at = values["expires_at"]
        deleted_at = values["deleted_at"]
        for moment in (expires_at, deleted_at):
            if moment is not None and not isinstance(moment, str):
                raise media_error(INVALID_INPUT)
    except (KeyError, TypeError):
        raise media_error(INVALID_INPUT) from None
    return StoredImage(
        id=image_id,
        account_id=values["account_id"],  # type: ignore[arg-type]
        format=fmt,
        bytes=size,
        sha256=digest,
        path=path,  # type: ignore[arg-type]
        created_at=created_at,
        expires_at=expires_at,  # type: ignore[arg-type]
        deleted_at=deleted_at,  # type: ignore[arg-type]
    )
