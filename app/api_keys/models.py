"""API Key 领域模型与固定安全错误码（无 HTTP/网络依赖）。

安全边界：
* 明文 API Key 只在 :class:`CreatedApiKey` 中出现一次，且 ``repr`` 隐藏；
* :class:`ApiKeyView` 的 ``prefix``/``name`` 同样 ``repr=False``：展示前缀与
  用户输入名称都不应出现在调试输出中；
* 校验错误只携带固定安全码，绝不回显用户输入、密钥、hash 或前缀。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

__all__ = [
    "API_KEY_CREATE",
    "API_KEY_DIGEST_LABEL",
    "API_KEY_PREFIX",
    "API_KEY_PREFIX_LENGTH",
    "API_KEY_REVOKE",
    "API_KEY_RANDOM_BYTES",
    "API_KEY_TOKEN_MAX_BYTES",
    "AUDIT_ACTIONS",
    "ApiKeyError",
    "ApiKeyNotFound",
    "ApiKeyRejected",
    "ApiKeyValidationError",
    "ApiKeyView",
    "CreatedApiKey",
    "INVALID_FORMAT",
    "LAST_USED_MIN_INTERVAL_SECONDS",
    "LIST_MAX_LIMIT",
    "LIST_DEFAULT_LIMIT",
    "MAX_API_KEY_NAME_BYTES",
    "REVOKED_KEY",
    "UNKNOWN_KEY",
    "is_digest",
    "is_local_id",
    "require_local_id",
    "require_name",
    "require_presented_token",
    "utc_ago",
    "utc_now",
]

# 固定格式：`sk-lite-` + ≥32 个 URL-safe 随机字符。
API_KEY_PREFIX = "sk-lite-"
API_KEY_RANDOM_BYTES = 32
API_KEY_PREFIX_LENGTH = 12
API_KEY_TOKEN_MAX_BYTES = 256
MAX_API_KEY_NAME_BYTES = 64

# 域隔离摘要标签：与 account.email / oauth.* 严格分离。
API_KEY_DIGEST_LABEL = "api_key.token"

# last_used 节流：60 秒内不重复写入。
LAST_USED_MIN_INTERVAL_SECONDS = 60

# 设置页只读列表：默认/最大 100 条，按 created_at DESC, id DESC。
LIST_DEFAULT_LIMIT = 100
LIST_MAX_LIMIT = 100

API_KEY_CREATE = "api_key.create"
API_KEY_REVOKE = "api_key.revoke"

AUDIT_ACTIONS = frozenset({API_KEY_CREATE, API_KEY_REVOKE})

# 对外可统一映射，内部保持固定安全码；绝不包含输入值。
INVALID_FORMAT = "invalid_format"
UNKNOWN_KEY = "unknown_key"
REVOKED_KEY = "revoked_key"
_REJECTION_CODES = frozenset({INVALID_FORMAT, UNKNOWN_KEY, REVOKED_KEY})

_TOKEN_RE = re.compile(r"^sk-lite-[A-Za-z0-9_-]{32,}$")
_LOCAL_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

_UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class ApiKeyError(Exception):
    """API Key 领域错误基类（消息不含任何密钥、hash、前缀或名称）。"""


class ApiKeyValidationError(ApiKeyError, ValueError):
    """入参不满足白名单/上限（消息不回显输入）。"""


class ApiKeyNotFound(ApiKeyError):
    """本地 API Key ID 不存在。"""


class ApiKeyRejected(ApiKeyError):
    """校验拒绝：只携带固定安全码，调用方可统一映射为 401。"""

    def __init__(self, code: str) -> None:
        self.code = code if code in _REJECTION_CODES else UNKNOWN_KEY
        super().__init__(f"API 密钥校验失败：{self.code}")


def utc_now() -> str:
    """UTC ISO-8601（微秒精度，``Z`` 结尾）。"""
    return datetime.now(timezone.utc).strftime(_UTC_FORMAT)


def utc_ago(seconds: int) -> str:
    """当前 UTC 时间减去固定秒数（用于 last_used 节流阈值）。"""
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    return moment.strftime(_UTC_FORMAT)


def is_local_id(value: object) -> bool:
    return isinstance(value, str) and _LOCAL_ID_RE.fullmatch(value) is not None


def require_local_id(value: object) -> str:
    if not is_local_id(value):
        raise ApiKeyValidationError("API Key ID 必须是 32 位小写十六进制 UUID")
    return str(value)


def is_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST_RE.fullmatch(value) is not None


def _has_control(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def require_name(value: object) -> str:
    """名称：1..64 UTF-8 字节，禁止控制字符（含 NUL）。"""
    if not isinstance(value, str):
        raise ApiKeyValidationError("API Key 名称必须是字符串")
    if value == "":
        raise ApiKeyValidationError("API Key 名称不能为空")
    if _has_control(value):
        raise ApiKeyValidationError("API Key 名称不能包含控制字符")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise ApiKeyValidationError("API Key 名称编码非法") from None
    if len(encoded) > MAX_API_KEY_NAME_BYTES:
        raise ApiKeyValidationError("API Key 名称超过 64 字节上限")
    return value


def require_presented_token(value: object) -> str:
    """校验待验证密钥的**格式边界**，不泄漏任何输入内容。

    拒绝：非字符串/空、非 ASCII、控制字符、超过 256 字节、格式不符。
    这一步只做边界检查；命中未知/吊销由 service 在查表后给出固定码。
    """
    if not isinstance(value, str) or value == "":
        raise ApiKeyRejected(INVALID_FORMAT)
    if not value.isascii():
        raise ApiKeyRejected(INVALID_FORMAT)
    if _has_control(value):
        raise ApiKeyRejected(INVALID_FORMAT)
    if len(value) > API_KEY_TOKEN_MAX_BYTES:
        raise ApiKeyRejected(INVALID_FORMAT)
    if _TOKEN_RE.fullmatch(value) is None:
        raise ApiKeyRejected(INVALID_FORMAT)
    return value


@dataclass(frozen=True, slots=True)
class ApiKeyView:
    """安全视图：只含展示元数据，绝不含明文密钥或 hash。

    ``prefix`` 与 ``name`` 在 ``repr`` 中隐藏（需求：完整前缀/用户名称不得
    出现在调试输出中）。
    """

    id: str
    prefix: str = field(repr=False)
    name: str = field(repr=False)
    created_at: str
    last_used_at: str | None
    revoked_at: str | None


@dataclass(frozen=True, slots=True)
class CreatedApiKey:
    """创建结果：明文 ``token`` 只在这一次返回，``repr`` 中隐藏。"""

    token: str = field(repr=False)
    key: ApiKeyView
