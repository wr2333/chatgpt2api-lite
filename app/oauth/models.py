"""OAuth 领域值对象与固定安全错误码（无 HTTP/网络依赖）。

本模块只定义：
* 固定错误码与安全异常文本（绝不包含 URL/state/verifier/code/身份明文）；
* 公开视图（``repr`` 隐藏授权 URL，且视图本身不含 state/verifier/code）；
* UTC 时间戳/长度等纯校验辅助。

本阶段是**安全骨架**：没有 token 兑换器、没有账号写入、没有 HTTP 路由。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

__all__ = [
    "ADMIN_MISMATCH",
    "ADMIN_SUBJECT_LABEL",
    "CONSUMED_MODE_CALLBACK",
    "CONSUMED_MODE_RAW_CODE",
    "DUPLICATE_PARAMETER",
    "INVALID_CALLBACK",
    "INVALID_INPUT",
    "MAX_ADMIN_SUBJECT_BYTES",
    "MAX_PASTED_INPUT_BYTES",
    "OAuthCompletionView",
    "OAuthDisabled",
    "OAuthError",
    "OAuthSessionConflict",
    "OAuthSessionConsumed",
    "OAuthSessionExpired",
    "OAuthSessionLimited",
    "OAuthSessionNotFound",
    "OAuthStartView",
    "OUTCOME_VALIDATED_NO_EXCHANGE",
    "PROVIDER_ERROR",
    "RECORD_TYPE",
    "REDIRECT_MISMATCH",
    "REDIRECT_URI_LABEL",
    "SESSION_INVALID",
    "STATE_LABEL",
    "STATE_MISMATCH",
    "STORE_ERROR",
    "VERIFIER_FIELD",
    "add_seconds",
    "format_utc",
    "is_local_id",
    "parse_utc",
    "require_admin_subject",
    "utc_now",
]

# 固定错误码：对外只暴露这些值，消息不含任何输入内容。
OAUTH_DISABLED = "oauth_disabled"
INVALID_INPUT = "invalid_input"
INVALID_CALLBACK = "invalid_callback"
REDIRECT_MISMATCH = "redirect_mismatch"
STATE_MISMATCH = "state_mismatch"
PROVIDER_ERROR = "provider_error"
DUPLICATE_PARAMETER = "duplicate_parameter"
SESSION_NOT_FOUND = "session_not_found"
SESSION_EXPIRED = "session_expired"
SESSION_CONSUMED = "session_consumed"
ADMIN_MISMATCH = "admin_mismatch"
SESSION_LIMIT = "session_limit"
SESSION_CONFLICT = "session_conflict"
SESSION_INVALID = "session_invalid"
STORE_ERROR = "store_error"

MESSAGES: dict[str, str] = {
    OAUTH_DISABLED: "OAuth 未配置或未通过官方授权，已禁用",
    INVALID_INPUT: "粘贴内容无效",
    INVALID_CALLBACK: "回调 URL 无效",
    REDIRECT_MISMATCH: "回调 URL 与配置的重定向地址不一致",
    STATE_MISMATCH: "回调 state 校验失败",
    PROVIDER_ERROR: "官方授权返回错误",
    DUPLICATE_PARAMETER: "回调参数重复",
    SESSION_NOT_FOUND: "OAuth 会话不存在",
    SESSION_EXPIRED: "OAuth 会话已过期",
    SESSION_CONSUMED: "OAuth 会话已使用",
    ADMIN_MISMATCH: "OAuth 会话不属于当前管理员",
    SESSION_LIMIT: "OAuth 会话数量已达上限",
    SESSION_CONFLICT: "OAuth 会话写入冲突",
    SESSION_INVALID: "OAuth 会话状态无效",
    STORE_ERROR: "OAuth 会话存储失败",
}

RECORD_TYPE = "oauth_session"
VERIFIER_FIELD = "pkce_verifier"

# 域隔离摘要标签：不同用途的相同输入也必须得到不同 hash。
STATE_LABEL = "oauth.state"
ADMIN_SUBJECT_LABEL = "oauth.admin_subject"
REDIRECT_URI_LABEL = "oauth.redirect_uri"

CONSUMED_MODE_CALLBACK = "callback"
CONSUMED_MODE_RAW_CODE = "raw_code"

# 本阶段没有真实兑换：成功只表示“本地校验通过”，不表示已获得 token。
OUTCOME_VALIDATED_NO_EXCHANGE = "validated_no_exchange"

MAX_PASTED_INPUT_BYTES = 4_096
MAX_ADMIN_SUBJECT_BYTES = 512

_LOCAL_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class OAuthError(Exception):
    """OAuth 领域错误基类。``str`` 只返回固定安全文案。"""

    def __init__(self, code: str) -> None:
        self.code = code if code in MESSAGES else STORE_ERROR
        super().__init__(MESSAGES[self.code])


class OAuthDisabled(OAuthError):
    def __init__(self) -> None:
        super().__init__(OAUTH_DISABLED)


class OAuthSessionNotFound(OAuthError):
    def __init__(self) -> None:
        super().__init__(SESSION_NOT_FOUND)


class OAuthSessionExpired(OAuthError):
    def __init__(self) -> None:
        super().__init__(SESSION_EXPIRED)


class OAuthSessionConsumed(OAuthError):
    def __init__(self) -> None:
        super().__init__(SESSION_CONSUMED)


class OAuthSessionLimited(OAuthError):
    def __init__(self) -> None:
        super().__init__(SESSION_LIMIT)


class OAuthSessionConflict(OAuthError):
    def __init__(self) -> None:
        super().__init__(SESSION_CONFLICT)


@dataclass(frozen=True, slots=True)
class OAuthStartView:
    """公开启动视图：只有本地 session id/过期时间/授权 URL。

    ``authorization_url`` 含一次性 state，因此 ``repr`` 永远隐藏，避免误日志。
    视图中**没有** state/verifier/code 字段。
    """

    session_id: str
    expires_at: str
    authorization_url: str = field(repr=False)

    def __repr__(self) -> str:
        return (
            f"OAuthStartView(session_id={self.session_id!r}, "
            f"expires_at={self.expires_at!r}, authorization_url=<hidden>)"
        )


@dataclass(frozen=True, slots=True)
class OAuthCompletionView:
    """消费结果：不含 token/code/state/verifier，也不表示已兑换 token。"""

    session_id: str
    consumed_mode: str
    outcome_code: str
    state_verified: bool
    consumed_at: str

    def __repr__(self) -> str:
        return (
            f"OAuthCompletionView(session_id={self.session_id!r}, "
            f"consumed_mode={self.consumed_mode!r}, "
            f"outcome_code={self.outcome_code!r}, "
            f"state_verified={self.state_verified!r})"
        )


def utc_now() -> str:
    """UTC ISO-8601（微秒精度，``Z`` 结尾）。"""
    return format_utc(datetime.now(timezone.utc))


def format_utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise OAuthError(SESSION_INVALID)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_utc(value: object) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z") or len(value) > 64:
        raise OAuthError(SESSION_INVALID)
    for pattern in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            parsed = datetime.strptime(value, pattern)
        except ValueError:
            continue
        return parsed.replace(tzinfo=timezone.utc)
    raise OAuthError(SESSION_INVALID)


def add_seconds(timestamp: str, seconds: int) -> str:
    if type(seconds) is not int or seconds <= 0:
        raise OAuthError(SESSION_INVALID)
    return format_utc(parse_utc(timestamp) + timedelta(seconds=seconds))


def is_local_id(value: object) -> bool:
    return isinstance(value, str) and _LOCAL_ID_RE.fullmatch(value) is not None


def require_admin_subject(value: object) -> str:
    """管理员 subject 只接受非空、无控制字符的短字符串（不校验业务语义）。"""
    if not isinstance(value, str):
        raise OAuthError(ADMIN_MISMATCH)
    text = value.strip()
    if not text:
        raise OAuthError(ADMIN_MISMATCH)
    if len(text.encode("utf-8")) > MAX_ADMIN_SUBJECT_BYTES:
        raise OAuthError(ADMIN_MISMATCH)
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise OAuthError(ADMIN_MISMATCH)
    return text
