"""账号领域模型、白名单与受限状态机（无 HTTP/网络依赖）。

本模块只定义值对象与校验规则，不做任何 I/O：
* 凭据字段只以明文出现在 :class:`AccountCandidate`（``repr`` 已隐藏），
  由 service 负责立即加密；
* 状态迁移表显式列出，非法迁移一律拒绝且不产生写入/审计；
* 审计动作与 actor 使用固定白名单。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from urllib.parse import parse_qs, urlsplit

__all__ = [
    "ACCOUNT_REFRESH_APPLY",
    "ACCOUNT_CREDENTIALS_UPDATE",
    "ACCOUNT_CREATE",
    "ACCOUNT_DELETE",
    "ACCOUNT_STATUS_CHANGE",
    "ACCOUNT_REFRESH_REQUEST",
    "ALLOWED_TRANSITIONS",
    "AUDIT_ACTIONS",
    "AUDIT_ACTORS",
    "ACCOUNT_LIST_PAGE_SIZE",
    "AdminAccountListItem",
    "AdminAccountPage",
    "AccountCandidate",
    "AccountError",
    "AccountNotFound",
    "AccountStatus",
    "AccountView",
    "DuplicateAccount",
    "EMAIL_DIGEST_LABEL",
    "InvalidTransition",
    "MANUAL_REFRESH_NOT_IMPLEMENTED",
    "MAX_QUOTA_SNAPSHOT_BYTES",
    "MAX_SECRET_BYTES",
    "ManualRefreshResult",
    "RefreshMetadata",
    "SECRET_FIELDS",
    "SecretAccessError",
    "SourceType",
    "TOTP_SECRET_MAX_LENGTH",
    "TOTP_SECRET_MIN_LENGTH",
    "ValidationError",
    "can_transition",
    "canonical_quota_snapshot",
    "ensure_transition",
    "is_local_id",
    "mask_local_id",
    "mask_email",
    "normalize_email",
    "normalize_totp_secret",
    "optional_secret_text",
    "require_local_id",
    "require_secret_text",
    "utc_now",
    "validate_error_code",
    "validate_utc_timestamp",
]

MAX_SECRET_BYTES = 8192
MAX_QUOTA_SNAPSHOT_BYTES = 4096
MAX_ACCOUNT_ID_LENGTH = 255
MAX_JWT_SUB_LENGTH = 512
MAX_PLAN_TYPE_LENGTH = 255
MAX_EMAIL_LENGTH = 254
MAX_IP_LENGTH = 45
# TOTP secret 规范化后的 Base32 长度区间（8 字符起可解码，128 字符上限防滥用）。
TOTP_SECRET_MIN_LENGTH = 8
TOTP_SECRET_MAX_LENGTH = 128

# 管理面只读列表：固定页面大小 25（不接受调用方自定义，避免一次扫描过多行）。
ACCOUNT_LIST_PAGE_SIZE = 25
# 本地 ID 掩码：固定保留前/后 6 位，中间省略，绝不显示完整 ID。
MASKED_ID_HEAD_LENGTH = 6
MASKED_ID_TAIL_LENGTH = 6
MASKED_ID_ELLIPSIS = "…"

EMAIL_DIGEST_LABEL = "account.email"
MANUAL_REFRESH_NOT_IMPLEMENTED = "not_implemented"

SECRET_FIELDS: tuple[str, ...] = (
    "access_token",
    "refresh_token",
    "id_token",
    "email",
    "password",
    "totp_secret",
)

ACCOUNT_CREATE = "account.create"
ACCOUNT_CREDENTIALS_UPDATE = "account.credentials.update"
ACCOUNT_STATUS_CHANGE = "account.status.change"
ACCOUNT_REFRESH_APPLY = "account.refresh.apply"
ACCOUNT_REFRESH_REQUEST = "account.refresh.request"
ACCOUNT_DELETE = "account.delete"

AUDIT_ACTIONS = frozenset(
    {
        ACCOUNT_CREATE,
        ACCOUNT_CREDENTIALS_UPDATE,
        ACCOUNT_STATUS_CHANGE,
        ACCOUNT_REFRESH_APPLY,
        ACCOUNT_REFRESH_REQUEST,
        ACCOUNT_DELETE,
    }
)
AUDIT_ACTORS = frozenset({"admin", "system"})

_LOCAL_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_UTC_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")


class AccountError(Exception):
    """账号领域错误基类（消息不含任何凭据、email 明文或密文片段）。"""


class ValidationError(AccountError, ValueError):
    """入参不满足白名单/上限。"""


class AccountNotFound(AccountError):
    """本地账号 ID 不存在。"""


class DuplicateAccount(AccountError):
    """按固定优先级命中重复账号。``reason`` 仅取 account_id/jwt_sub/email。"""

    _REASONS = frozenset({"account_id", "jwt_sub", "email", "unknown"})

    def __init__(self, reason: str) -> None:
        self.reason = reason if reason in self._REASONS else "unknown"
        super().__init__(f"重复账号：{self.reason}")


class InvalidTransition(AccountError):
    """状态迁移不在白名单内（无写入、无审计）。"""


class SecretAccessError(AccountError):
    """密文读取/解密失败（不含密文与明文）。"""


class SourceType(str, Enum):
    TOTP = "totp"
    CPA = "cpa"
    SUB2API = "sub2api"
    GENERIC_JSON = "generic_json"
    TXT = "txt"
    SESSION = "session"
    CODEX = "codex"
    OAUTH = "oauth"

    @classmethod
    def parse(cls, value: object) -> "SourceType":
        if isinstance(value, cls):
            return value
        try:
            return cls(value)
        except (TypeError, ValueError):
            raise ValidationError("source_type 不在白名单") from None


class AccountStatus(str, Enum):
    ACTIVE = "active"
    QUOTA_EXHAUSTED = "quota_exhausted"
    PENDING_MANUAL_OAUTH = "pending_manual_oauth"
    ERROR = "error"
    DISABLED = "disabled"

    @classmethod
    def parse(cls, value: object) -> "AccountStatus":
        if isinstance(value, cls):
            return value
        try:
            return cls(value)
        except (TypeError, ValueError):
            raise ValidationError("status 不在白名单") from None


# 冻结的状态机：只允许下列边；同态由 service 判定为 no-op（无写入/无审计）。
ALLOWED_TRANSITIONS: dict[AccountStatus, frozenset[AccountStatus]] = {
    AccountStatus.ACTIVE: frozenset(
        {
            AccountStatus.QUOTA_EXHAUSTED,
            AccountStatus.PENDING_MANUAL_OAUTH,
            AccountStatus.DISABLED,
            AccountStatus.ERROR,
        }
    ),
    AccountStatus.QUOTA_EXHAUSTED: frozenset(
        {
            AccountStatus.ACTIVE,
            AccountStatus.PENDING_MANUAL_OAUTH,
            AccountStatus.DISABLED,
            AccountStatus.ERROR,
        }
    ),
    AccountStatus.PENDING_MANUAL_OAUTH: frozenset(
        {
            AccountStatus.ACTIVE,
            AccountStatus.DISABLED,
            AccountStatus.ERROR,
        }
    ),
    AccountStatus.ERROR: frozenset(
        {
            AccountStatus.ACTIVE,
            AccountStatus.QUOTA_EXHAUSTED,
            AccountStatus.PENDING_MANUAL_OAUTH,
            AccountStatus.DISABLED,
        }
    ),
    AccountStatus.DISABLED: frozenset({AccountStatus.ACTIVE}),
}


def can_transition(current: AccountStatus, target: AccountStatus) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def ensure_transition(current: AccountStatus, target: AccountStatus) -> AccountStatus:
    if not can_transition(current, target):
        raise InvalidTransition(f"非法状态迁移：{current.value} -> {target.value}")
    return target


def utc_now() -> str:
    """UTC ISO-8601（微秒精度，``Z`` 结尾），用于所有 created/updated 时间。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def is_local_id(value: object) -> bool:
    return isinstance(value, str) and _LOCAL_ID_RE.fullmatch(value) is not None


def require_local_id(value: object) -> str:
    if not is_local_id(value):
        raise ValidationError("账号 ID 必须是 32 位小写十六进制 UUID")
    return str(value)


def mask_local_id(value: object) -> str:
    """把本地 32hex ID 掩码成固定前/后 6 位（结果永远短于完整 ID）。"""
    local_id = require_local_id(value)
    return (
        local_id[:MASKED_ID_HEAD_LENGTH]
        + MASKED_ID_ELLIPSIS
        + local_id[-MASKED_ID_TAIL_LENGTH:]
    )


_ERROR_CODE_RE = re.compile(r"\A[a-z0-9_]{1,64}\Z")
_EMAIL_HINT_RE = re.compile(r"\A[^@\s]{1,64}\*\*\*@[^@\s]{1,190}\Z")


def mask_email(value: object) -> str:
    """把规范 email 转成展示用掩码（保留首字符与域名）。"""
    normalized = normalize_email(value)
    local, _, domain = normalized.partition("@")
    return f"{local[:1]}***@{domain}"


def _validate_email_hint(value: object) -> str:
    if not isinstance(value, str) or _EMAIL_HINT_RE.fullmatch(value) is None:
        raise ValidationError("email_hint 必须是掩码邮箱")
    return value


def validate_error_code(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or _ERROR_CODE_RE.fullmatch(value) is None:
        raise ValidationError("last_error 必须是固定小写错误码")
    return value


def normalize_email(value: object) -> str:
    """规范化 email：``trim`` + 小写；只做最小结构校验，不猜测修复。"""
    if not isinstance(value, str):
        raise ValidationError("email 必须是字符串")
    normalized = value.strip().lower()
    if not normalized:
        raise ValidationError("email 不能为空")
    if len(normalized.encode("utf-8")) > MAX_EMAIL_LENGTH:
        raise ValidationError("email 超过最大长度")
    if normalized.count("@") != 1:
        raise ValidationError("email 格式非法")
    local, _, domain = normalized.partition("@")
    if not local or not domain:
        raise ValidationError("email 格式非法")
    if any(ch.isspace() for ch in normalized):
        raise ValidationError("email 不能包含空白字符")
    return normalized


_OTPAUTH_PREFIX = "otpauth://"
_TOTP_SECRET_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


def _totp_secret_from_uri(value: str) -> str:
    """只取 ``otpauth://`` URI 的 ``secret`` 参数；其余参数一律忽略。"""
    try:
        query = urlsplit(value).query
    except ValueError:
        raise ValidationError("totp_secret URI 格式非法") from None
    for key, values in parse_qs(query, keep_blank_values=True).items():
        if key.lower() == "secret":
            return values[0]
    raise ValidationError("totp_secret URI 缺少 secret 参数")


def normalize_totp_secret(value: object) -> str | None:
    """规范化 Base32 TOTP secret：``None``/空串 → ``None``。

    去空白、去连字符、转大写，可接受 ``otpauth://`` URI 的 ``secret`` 参数；
    只接受可解码的 Base32，长度受限。错误消息不含 secret 原文。
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("totp_secret 必须是字符串或 None")
    text = value.strip()
    if not text:
        return None
    if text.lower().startswith(_OTPAUTH_PREFIX):
        text = _totp_secret_from_uri(text)
    normalized = "".join(text.split()).replace("-", "").upper().rstrip("=")
    if not normalized:
        raise ValidationError("totp_secret 不能为空")
    if not TOTP_SECRET_MIN_LENGTH <= len(normalized) <= TOTP_SECRET_MAX_LENGTH:
        raise ValidationError("totp_secret 长度不在允许范围")
    if any(ch not in _TOTP_SECRET_ALPHABET for ch in normalized):
        raise ValidationError("totp_secret 必须是合法 Base32")
    padded = normalized + "=" * (-len(normalized) % 8)
    try:
        base64.b32decode(padded, casefold=False)
    except (binascii.Error, ValueError):
        raise ValidationError("totp_secret 必须是合法 Base32") from None
    return normalized


def canonical_quota_snapshot(value: object) -> str | None:
    """校验并规范化额度快照：只接受 JSON object 或 None，最大 4 KiB。"""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValidationError("quota_snapshot 必须是 JSON object 或 None")
    if not all(isinstance(key, str) for key in value):
        raise ValidationError("quota_snapshot 的键必须是字符串")
    try:
        text = json.dumps(
            dict(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ValidationError("quota_snapshot 不是可序列化的 JSON object") from None
    if len(text.encode("utf-8")) > MAX_QUOTA_SNAPSHOT_BYTES:
        raise ValidationError("quota_snapshot 超过 4 KiB")
    return text


def validate_utc_timestamp(value: object, name: str) -> str | None:
    """只接受 ``YYYY-MM-DDTHH:MM:SS[.ffffff]Z`` 的 UTC 时间戳或 None。"""
    if value is None or value == "":
        # 空字符串与 None 同义：恢复时间/刷新时间未知
        return None
    if not isinstance(value, str) or _UTC_TS_RE.fullmatch(value) is None:
        raise ValidationError(f"{name} 必须是 UTC ISO-8601 时间戳（Z 结尾）")
    try:
        datetime.strptime(value.rstrip("Z")[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise ValidationError(f"{name} 不是合法日历时间") from None
    return value


def require_secret_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} 必须是非空字符串")
    if len(value.encode("utf-8")) > MAX_SECRET_BYTES:
        raise ValidationError(f"{name} 超过 8 KiB 上限")
    return value


def optional_secret_text(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{name} 必须是字符串或 None")
    if not value.strip():
        return None
    return require_secret_text(value, name)


def _optional_label(value: object, name: str, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{name} 必须是字符串或 None")
    normalized = value.strip()
    if not normalized:
        raise ValidationError(f"{name} 不能为空")
    if len(normalized.encode("utf-8")) > max_length:
        raise ValidationError(f"{name} 超过最大长度")
    return normalized


@dataclass(frozen=True, slots=True)
class AccountCandidate:
    """统一导入候选（Phase 2 adapter 的唯一输出形状）。

    敏感字段 ``repr=False``，避免异常/调试输出泄露明文。

    **JWT sub 不接受候选输入**：本服务只从 ``access_token`` 本地无验签解析
    payload 的 ``sub``，作为 best-effort 去重提示；任何导入格式声称的
    ``jwt_sub``/``sub`` 字段都不得写入或覆盖该值。

    ``disabled`` 只接受真正的 ``bool``；create 直接据此写 ``status``/``disabled``，
    不接受任意状态文本。
    """

    source_type: SourceType
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    id_token: str | None = field(default=None, repr=False)
    email: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    totp_secret: str | None = field(default=None, repr=False)
    account_id: str | None = None
    plan_type: str | None = None
    quota_snapshot: Mapping[str, Any] | None = None
    quota_reset_at: str | None = None
    disabled: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_type", SourceType.parse(self.source_type))
        object.__setattr__(
            self, "access_token", require_secret_text(self.access_token, "access_token")
        )
        for name in ("refresh_token", "id_token", "email", "password"):
            object.__setattr__(
                self, name, optional_secret_text(getattr(self, name), name)
            )
        if self.email is not None:
            object.__setattr__(self, "email", normalize_email(self.email))
        object.__setattr__(
            self, "totp_secret", normalize_totp_secret(self.totp_secret)
        )
        object.__setattr__(
            self,
            "account_id",
            _optional_label(self.account_id, "account_id", MAX_ACCOUNT_ID_LENGTH),
        )
        object.__setattr__(
            self,
            "plan_type",
            _optional_label(self.plan_type, "plan_type", MAX_PLAN_TYPE_LENGTH),
        )
        canonical_quota_snapshot(self.quota_snapshot)
        object.__setattr__(
            self,
            "quota_reset_at",
            validate_utc_timestamp(self.quota_reset_at, "quota_reset_at"),
        )
        if type(self.disabled) is not bool:
            raise ValidationError("disabled 必须是布尔值")


@dataclass(frozen=True, slots=True)
class AccountView:
    """安全账号视图：绝不含任何凭据明/密文。"""

    id: str
    account_id: str | None
    jwt_sub: str | None
    email_hash: str | None
    source_type: SourceType
    status: AccountStatus
    disabled: bool
    plan_type: str | None
    quota_snapshot: Mapping[str, Any] | None
    quota_reset_at: str | None
    last_refresh_at: str | None
    consecutive_failures: int
    created_at: str
    updated_at: str
    email_hint: str | None = None
    success_count: int = 0
    fail_count: int = 0
    last_used_at: str | None = None
    last_error: str | None = None


_UNSET = object()


@dataclass(frozen=True, slots=True)
class AdminAccountListItem:
    """管理面只读列表项：**只**包含可以安全展示的元数据。

    绝不包含外部 ``account_id``、``jwt_sub``、``email_hash``、quota 快照 JSON、
    任何 token/secret；本地 ``id`` 只为已批准的管理操作路径而存在，页面上
    只展示 :attr:`masked_id`。
    """

    id: str
    source_type: SourceType
    status: AccountStatus
    plan_type: str | None
    quota_reset_at: str | None
    last_refresh_at: str | None
    created_at: str
    has_quota_snapshot: bool
    # 从 quota_snapshot 派生的剩余额度（-1 = 未知；None = 无快照）。
    quota_remaining: int | None = None
    email_hint: str | None = None
    success_count: int = 0
    fail_count: int = 0
    last_used_at: str | None = None
    last_error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", require_local_id(self.id))
        object.__setattr__(self, "source_type", SourceType.parse(self.source_type))
        object.__setattr__(self, "status", AccountStatus.parse(self.status))
        if type(self.has_quota_snapshot) is not bool:
            raise ValidationError("has_quota_snapshot 必须是布尔值")
        if self.quota_remaining is not None and (
            type(self.quota_remaining) is not int or self.quota_remaining < -1
        ):
            raise ValidationError("quota_remaining 必须是非负整数、-1 或 None")
        if self.email_hint is not None:
            _validate_email_hint(self.email_hint)
        for name in ("success_count", "fail_count"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValidationError(f"{name} 必须是非负整数")
        for name in ("last_used_at", "last_error"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValidationError(f"{name} 必须是字符串或 None")
        validate_error_code(self.last_error)
        validate_utc_timestamp(self.last_used_at, "last_used_at")
        for name in ("plan_type", "quota_reset_at", "last_refresh_at"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValidationError(f"{name} 必须是字符串或 None")
        if not isinstance(self.created_at, str) or not self.created_at:
            raise ValidationError("created_at 必须是非空字符串")

    @property
    def masked_id(self) -> str:
        return mask_local_id(self.id)

    def __repr__(self) -> str:  # 只保留掩码与状态，避免完整 ID 进入日志/调试输出
        return (
            f"AdminAccountListItem(masked_id={self.masked_id!r}, "
            f"status={self.status.value!r})"
        )


@dataclass(frozen=True, slots=True)
class AdminAccountPage:
    """管理面分页结果：页面大小固定、页码从 1 开始。"""

    items: tuple[AdminAccountListItem, ...]
    page: int
    page_size: int
    total: int

    def __post_init__(self) -> None:
        if not isinstance(self.items, tuple):
            raise ValidationError("items 必须是 AdminAccountListItem 元组")
        for item in self.items:
            if not isinstance(item, AdminAccountListItem):
                raise ValidationError("items 必须是 AdminAccountListItem 元组")
        if type(self.page) is not int or self.page < 1:
            raise ValidationError("page 必须是正整数")
        if type(self.page_size) is not int or self.page_size < 1:
            raise ValidationError("page_size 必须是正整数")
        if type(self.total) is not int or self.total < 0:
            raise ValidationError("total 必须是非负整数")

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


@dataclass(frozen=True, slots=True)
class RefreshMetadata:
    """上游刷新结果（本地应用，不发起网络请求）。

    未提供的字段用 ``_UNSET`` 区分「保持原值」；显式 ``None`` 表示清空/未知。
    """

    quota_snapshot: Any = _UNSET
    quota_reset_at: Any = _UNSET
    consecutive_failures: Any = _UNSET
    last_refresh_at: Any = _UNSET
    plan_type: Any = _UNSET

    def __post_init__(self) -> None:
        if self.provided() == {}:
            raise ValidationError("RefreshMetadata 至少需要一项")
        if "quota_snapshot" in self.provided():
            canonical_quota_snapshot(self.quota_snapshot)
        if "quota_reset_at" in self.provided():
            validate_utc_timestamp(self.quota_reset_at, "quota_reset_at")
        if "consecutive_failures" in self.provided():
            value = self.consecutive_failures
            if type(value) is not int or value < 0:
                raise ValidationError("consecutive_failures 必须是非负整数")
        if "last_refresh_at" in self.provided():
            validate_utc_timestamp(self.last_refresh_at, "last_refresh_at")
        if "plan_type" in self.provided():
            _optional_label(self.plan_type, "plan_type", MAX_PLAN_TYPE_LENGTH)

    def provided(self) -> dict[str, Any]:
        names = (
            "quota_snapshot",
            "quota_reset_at",
            "consecutive_failures",
            "last_refresh_at",
            "plan_type",
        )
        return {name: getattr(self, name) for name in names if getattr(self, name) is not _UNSET}


@dataclass(frozen=True, slots=True)
class ManualRefreshResult:
    """手动刷新的本地结果：Phase 1 明确为未实现（零网络）。"""

    account_id: str
    status: str
    requested_at: str
