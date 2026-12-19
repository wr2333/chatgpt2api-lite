"""管理员领域模型：固定安全错误、公开视图与输入边界。

本模块无 HTTP/网络/日志依赖：
* 任何公共 ``repr`` / 异常都不包含密码、verifier、salt、digest 或 token；
* 错误消息是固定安全文本，不回显输入；
* 只做纯 UTC/长度/格式校验，不接触数据库或文件系统。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

__all__ = [
    "ADMIN_CSRF_LABEL",
    "ADMIN_INITIAL_PASSWORD_FILENAME",
    "ADMIN_PRELOGIN_CSRF_LABEL",
    "ADMIN_SESSION_DIGEST_LABEL",
    "AdminAuthenticationError",
    "AdminError",
    "AdminInitialFileError",
    "AdminInitializationError",
    "AdminPasswordPolicyError",
    "AdminSessionInvalid",
    "AdminUsernamePolicyError",
    "LoginResult",
    "LOGIN_LOCKOUT_SECONDS",
    "LOGIN_MAX_FAILED_ATTEMPTS",
    "DEFAULT_ADMIN_PASSWORD",
    "DEFAULT_ADMIN_USERNAME",
    "MAX_PASSWORD_BYTES",
    "MAX_USERNAME_CHARS",
    "MIN_PASSWORD_BYTES",
    "SESSION_ABSOLUTE_TTL_SECONDS",
    "SESSION_IDLE_TTL_SECONDS",
    "SESSION_TOKEN_BYTES",
    "SessionAuth",
    "add_seconds",
    "format_utc",
    "is_digest",
    "is_session_token",
    "min_utc",
    "parse_utc",
    "require_password",
    "require_username",
    "require_session_token",
    "utc_now",
]

# 域隔离摘要标签：与 account.email / oauth.* / api_key.token 严格分离。
ADMIN_SESSION_DIGEST_LABEL = "admin.session"
ADMIN_CSRF_LABEL = "admin.csrf"
# 登录前 CSRF 与已认证会话 CSRF 使用不同域标签，两者不可互换。
ADMIN_PRELOGIN_CSRF_LABEL = "admin.prelogin_csrf"

# 初始密码文件位于密钥卷内；文件名是代码常量，不随环境变化。
ADMIN_INITIAL_PASSWORD_FILENAME = "admin-initial-password.txt"

# 会话：闲置与绝对有效期均为 30 天，管理员登录默认持久化。
SESSION_IDLE_TTL_SECONDS = 30 * 24 * 3600
SESSION_ABSOLUTE_TTL_SECONDS = 30 * 24 * 3600
LOGIN_MAX_FAILED_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 900
SESSION_TOKEN_BYTES = 32
SESSION_TOKEN_MIN_LENGTH = 32
SESSION_TOKEN_MAX_LENGTH = 128

# 用户名与密码：用户名 1..64 位 [A-Za-z0-9._-]；密码 8..32 UTF-8 字节。
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"
MAX_USERNAME_CHARS = 64
MIN_PASSWORD_BYTES = 8
MAX_PASSWORD_BYTES = 32

_UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_SESSION_TOKEN_RE = re.compile(
    rf"^[A-Za-z0-9_-]{{{SESSION_TOKEN_MIN_LENGTH},{SESSION_TOKEN_MAX_LENGTH}}}$"
)
_USERNAME_RE = re.compile(rf"^[A-Za-z0-9._-]{{1,{MAX_USERNAME_CHARS}}}$")


class AdminError(Exception):
    """管理员领域错误基类（消息不含任何凭据值）。"""


class AdminAuthenticationError(AdminError):
    """登录失败：锁定/不存在/密码错误统一使用同一安全消息。"""

    def __init__(self) -> None:
        super().__init__("管理员认证失败")


class AdminSessionInvalid(AdminError):
    """会话缺失/过期/格式非法：统一固定安全消息。"""

    def __init__(self) -> None:
        super().__init__("管理员会话无效")


class AdminPasswordPolicyError(AdminError, ValueError):
    """密码不满足 8..32 UTF-8 字节 / 无控制字符。"""

    def __init__(self, message: str = "密码不符合安全策略") -> None:
        super().__init__(message)


class AdminUsernamePolicyError(AdminError, ValueError):
    """用户名不满足 1..64 位 [A-Za-z0-9._-]。"""

    def __init__(self, message: str = "用户名不符合策略") -> None:
        super().__init__(message)


class AdminInitialFileError(AdminError):
    """初始密码文件清理/读取失败（消息不含路径或内容）。"""


class AdminInitializationError(AdminError):
    """管理员初始化失败（消息固定且安全）。"""

    def __init__(self, message: str = "管理员初始化失败") -> None:
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class LoginResult:
    """登录成功结果：raw token / CSRF 只返回一次，``repr`` 隐藏。"""

    session_id: str
    session_token: str = field(repr=False)
    csrf_token: str = field(repr=False)
    must_change: bool


@dataclass(frozen=True, slots=True)
class SessionAuth:
    """已认证会话的安全视图；CSRF 只在内存返回，``repr`` 隐藏。"""

    session_id: str
    csrf_token: str = field(repr=False)
    must_change: bool
    username: str = ""


def utc_now() -> str:
    """UTC ISO-8601（微秒精度，``Z`` 结尾）。"""
    return datetime.now(timezone.utc).strftime(_UTC_FORMAT)


def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_UTC_FORMAT)


def parse_utc(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("UTC 时间戳必须是字符串")
    return datetime.strptime(value, _UTC_FORMAT).replace(tzinfo=timezone.utc)


def add_seconds(seconds: int, *, base: str | None = None) -> str:
    if type(seconds) is not int:
        raise ValueError("seconds 必须是整数")
    start = parse_utc(base) if base is not None else datetime.now(timezone.utc)
    return format_utc(start + timedelta(seconds=seconds))


def min_utc(left: str, right: str) -> str:
    return left if left <= right else right


def is_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST_RE.fullmatch(value) is not None


def is_session_token(value: object) -> bool:
    return isinstance(value, str) and _SESSION_TOKEN_RE.fullmatch(value) is not None


def require_session_token(value: object) -> str:
    if not is_session_token(value):
        raise AdminSessionInvalid()
    return str(value)


def _has_control(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def require_username(value: object) -> str:
    """用户名边界：1..64 位 ASCII 字母/数字/点/下划线/连字符。"""
    if not isinstance(value, str):
        raise AdminUsernamePolicyError("用户名必须是字符串")
    text = value.strip()
    if _USERNAME_RE.fullmatch(text) is None:
        raise AdminUsernamePolicyError("用户名必须为 1..64 位字母、数字、点、下划线或连字符")
    return text


def require_password(value: object) -> str:
    """密码边界：8..32 UTF-8 字节，拒绝控制字符（含 NUL）。"""
    if not isinstance(value, str):
        raise AdminPasswordPolicyError("密码必须是字符串")
    if _has_control(value):
        raise AdminPasswordPolicyError("密码不能包含控制字符")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise AdminPasswordPolicyError("密码编码非法") from None
    if not (MIN_PASSWORD_BYTES <= len(encoded) <= MAX_PASSWORD_BYTES):
        raise AdminPasswordPolicyError(
            f"密码长度必须为 {MIN_PASSWORD_BYTES}..{MAX_PASSWORD_BYTES} UTF-8 字节"
        )
    return value
