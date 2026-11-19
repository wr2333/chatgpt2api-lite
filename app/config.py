"""Phase 0 运行配置。

只用标准库读取环境变量，不引入 pydantic-settings。
安全约束：
* ``PUBLIC_BASE_URL`` 必须显式提供、必须 https、不得带 query/fragment/userinfo，
  并且**绝不**从请求的 ``Host``/``X-Forwarded-Host`` 头推导。
* 所有数值型配置必须是正整数。
* 任何错误消息只描述变量名与规则，不回显取值（避免把敏感字符串写进日志）。
* Phase 3 的 ``OAuthSettings`` 只读取显式 ``OAUTH_*`` 非秘密配置；缺/非法一律
  降级为 disabled，绝不从默认值或 ``PUBLIC_BASE_URL`` 推导端点，也绝不读取
  ``client_secret``。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

__all__ = [
    "ADMIN_INITIAL_PASSWORD_FILENAME",
    "ConfigError",
    "OAuthAvailability",
    "OAuthConfigError",
    "OAuthSettings",
    "Paths",
    "Settings",
    "load_oauth_settings",
    "load_paths",
    "load_settings",
    "parse_public_base_url",
    "positive_int",
]

DEFAULT_DATA_DIR = "/data"
DEFAULT_MAX_BODY_BYTES = 26_214_400  # 与 deploy/standalone/config.example.json / 独立程序默认值一致
DEFAULT_RESULT_MAX_BYTES = 8_388_608
DEFAULT_APP_UID = 10_001
DEFAULT_APP_GID = 10_001

# OAuth 仅能在官方允许的参数显式提供时启用；这里只定义边界，不提供任何
# 默认/猜测端点或 client_id（本文件不含 client_secret 概念）。
OAUTH_DEFAULT_SESSION_TTL_SECONDS = 600
OAUTH_MIN_SESSION_TTL_SECONDS = 60
OAUTH_MAX_SESSION_TTL_SECONDS = 1_800
OAUTH_DEFAULT_MAX_SESSIONS = 8
OAUTH_MIN_MAX_SESSIONS = 1
OAUTH_MAX_MAX_SESSIONS = 32
OAUTH_MAX_CLIENT_ID_BYTES = 512
OAUTH_MAX_SCOPE_BYTES = 1_024

DB_DIRNAME = "db"
MEDIA_DIRNAME = "media"
MEDIA_TMP_DIRNAME = "tmp"
CONFIG_DIRNAME = "config"
SECRETS_DIRNAME = "secrets"
BACKUP_DIRNAME = "backup"
DB_FILENAME = "app.sqlite3"
# Phase 4C：密钥卷内固定初始管理员密码文件（文件名不随环境变化）。
ADMIN_INITIAL_PASSWORD_FILENAME = "admin-initial-password.txt"


class ConfigError(ValueError):
    """配置非法。消息只含变量名与规则，不含取值。"""


def positive_int(environ: Mapping[str, str], name: str, default: int) -> int:
    """读取正整数环境变量；非法时抛 :class:`ConfigError`（不回显取值）。"""
    raw = environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    text = raw.strip()
    if not text.isdigit():
        raise ConfigError(f"{name} 必须是正整数")
    value = int(text)
    if value <= 0:
        raise ConfigError(f"{name} 必须是正整数")
    return value


def parse_public_base_url(raw: str | None) -> str:
    """校验并规范化 ``PUBLIC_BASE_URL``（origin[+path]，无尾斜杠）。"""
    if raw is None or raw.strip() == "":
        raise ConfigError("PUBLIC_BASE_URL 未设置（必填，须与 Caddy 域名/TLS 一致）")
    text = raw.strip()
    parts = urlsplit(text)
    if parts.scheme.lower() != "https":
        raise ConfigError("PUBLIC_BASE_URL 必须是 https URL")
    if not parts.hostname:
        raise ConfigError("PUBLIC_BASE_URL 缺少主机名")
    if parts.username or parts.password:
        raise ConfigError("PUBLIC_BASE_URL 不得包含用户信息")
    if parts.query or parts.fragment:
        raise ConfigError("PUBLIC_BASE_URL 不得包含 query 或 fragment")
    if any(ch.isspace() for ch in text):
        raise ConfigError("PUBLIC_BASE_URL 不得包含空白字符")
    try:
        port = parts.port
    except ValueError:
        raise ConfigError("PUBLIC_BASE_URL 端口非法") from None
    if port is not None and not (0 < port < 65_536):
        raise ConfigError("PUBLIC_BASE_URL 端口非法")
    path = parts.path.rstrip("/") if parts.path != "/" else ""
    if "//" in path:
        raise ConfigError("PUBLIC_BASE_URL 路径非法")
    host = parts.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return f"https://{netloc}{path}"


def _bounded_int(
    environ: Mapping[str, str], name: str, default: int, *, minimum: int, maximum: int
) -> int:
    """读取区间内整数（允许 0 的项用 minimum=0）；非法时抛 ConfigError。"""
    raw = environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    text = raw.strip()
    if not text.isascii() or not text.isdigit():
        raise ConfigError(f"{name} 必须是整数")
    value = int(text)
    if value < minimum or value > maximum:
        raise ConfigError(f"{name} 必须在 {minimum}..{maximum} 之间")
    return value


def _flag(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    text = raw.strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} 必须是 0/1/true/false")


def _upstream_text(
    environ: Mapping[str, str], name: str, default: str, *, max_chars: int
) -> str:
    raw = environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    text = raw.strip()
    if len(text) > max_chars or any(ch.isspace() for ch in text):
        raise ConfigError(f"{name} 非法（长度或字符不合法）")
    return text


def _upstream_proxy(environ: Mapping[str, str]) -> str | None:
    raw = environ.get("UPSTREAM_PROXY")
    if raw is None or raw.strip() == "":
        return None
    text = raw.strip()
    if len(text) > 512:
        raise ConfigError("UPSTREAM_PROXY 过长")
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https", "socks4", "socks5", "socks5h"}:
        raise ConfigError("UPSTREAM_PROXY 必须是 http/https/socks 代理 URL")
    if not parts.hostname:
        raise ConfigError("UPSTREAM_PROXY 缺少主机名")
    return text


@dataclass(frozen=True, slots=True)
class Paths:
    """数据目录内的固定目录结构（独立程序由 config.json 的 data_dir 指定）。"""

    data_dir: Path
    db_dir: Path
    media_dir: Path
    media_tmp_dir: Path
    config_dir: Path
    secrets_dir: Path
    backup_dir: Path
    db_path: Path

    @classmethod
    def under(cls, data_dir: str | os.PathLike[str]) -> "Paths":
        root = Path(data_dir)
        db_dir = root / DB_DIRNAME
        media_dir = root / MEDIA_DIRNAME
        return cls(
            data_dir=root,
            db_dir=db_dir,
            media_dir=media_dir,
            media_tmp_dir=media_dir / MEDIA_TMP_DIRNAME,
            config_dir=root / CONFIG_DIRNAME,
            secrets_dir=root / SECRETS_DIRNAME,
            backup_dir=root / BACKUP_DIRNAME,
            db_path=db_dir / DB_FILENAME,
        )

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> "Paths":
        env = os.environ if environ is None else environ
        raw = env.get("APP_DATA_DIR")
        data_dir = raw.strip() if raw and raw.strip() else DEFAULT_DATA_DIR
        return cls.under(data_dir)

    def required_dirs(self) -> tuple[Path, ...]:
        """bootstrap/readiness 需要存在的目录（不含 secrets 的特殊权限）。"""
        return (
            self.data_dir,
            self.db_dir,
            self.media_dir,
            self.media_tmp_dir,
            self.config_dir,
            self.secrets_dir,
            self.backup_dir,
        )

    def writable_dirs(self) -> tuple[Path, ...]:
        """就绪检查需要可写的目录。"""
        return (self.db_dir, self.media_dir, self.media_tmp_dir, self.backup_dir)

    @property
    def admin_initial_password_path(self) -> Path:
        """初始管理员密码文件路径（密钥卷内固定文件名）。"""
        return self.secrets_dir / ADMIN_INITIAL_PASSWORD_FILENAME


@dataclass(frozen=True, slots=True)
class Settings:
    """一次性、不可变的运行配置。"""

    base_url: str
    max_body_bytes: int
    result_max_bytes: int
    app_uid: int
    app_gid: int
    paths: Paths
    # ---- 上游图片链路（可选；默认值即可工作）----
    upstream_proxy: str | None = None
    upstream_impersonate: str = "chrome110"
    upstream_model: str = "auto"
    upstream_timeout_seconds: int = 300
    upstream_poll_timeout_seconds: int = 240
    upstream_max_attempts: int = 2
    upstream_remove_conversation: bool = False
    upstream_verify_tls: bool = True
    upstream_client_version: str = ""
    upstream_client_build_number: str = ""
    upstream_oauth_client_id: str = "app_EMoamEEZ73f0CkXaXp7hrann"
    # ---- 账号维护 / 并发 / 清理（默认关闭，from_environment 给生产默认值）----
    refresh_account_interval_minutes: int = 0
    refresh_account_batch: int = 20
    refresh_token_keepalive_days: int = 3
    image_account_concurrency: int = 3
    media_cleanup_interval_minutes: int = 0

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        return cls(
            base_url=parse_public_base_url(env.get("PUBLIC_BASE_URL")),
            max_body_bytes=positive_int(env, "MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES),
            result_max_bytes=positive_int(env, "RESULT_MAX_BYTES", DEFAULT_RESULT_MAX_BYTES),
            app_uid=positive_int(env, "APP_UID", DEFAULT_APP_UID),
            app_gid=positive_int(env, "APP_GID", DEFAULT_APP_GID),
            paths=Paths.from_environment(env),
            upstream_proxy=_upstream_proxy(env),
            upstream_impersonate=_upstream_text(
                env, "UPSTREAM_IMPERSONATE", "chrome110", max_chars=64
            ),
            upstream_model=_upstream_text(
                env, "UPSTREAM_MODEL", "auto", max_chars=64
            ),
            upstream_timeout_seconds=_bounded_int(
                env, "UPSTREAM_TIMEOUT_SECONDS", 300, minimum=30, maximum=900
            ),
            upstream_poll_timeout_seconds=_bounded_int(
                env, "UPSTREAM_POLL_TIMEOUT_SECONDS", 240, minimum=30, maximum=900
            ),
            upstream_max_attempts=_bounded_int(
                env, "UPSTREAM_MAX_ATTEMPTS", 2, minimum=1, maximum=10
            ),
            upstream_remove_conversation=_flag(
                env, "UPSTREAM_REMOVE_CONVERSATION", False
            ),
            upstream_verify_tls=_flag(env, "UPSTREAM_VERIFY_TLS", True),
            upstream_client_version=_upstream_text(
                env, "UPSTREAM_CLIENT_VERSION", "", max_chars=128
            ),
            upstream_client_build_number=_upstream_text(
                env, "UPSTREAM_CLIENT_BUILD_NUMBER", "", max_chars=32
            ),
            upstream_oauth_client_id=_upstream_text(
                env,
                "UPSTREAM_OAUTH_CLIENT_ID",
                "app_EMoamEEZ73f0CkXaXp7hrann",
                max_chars=128,
            ),
            refresh_account_interval_minutes=_bounded_int(
                env, "REFRESH_ACCOUNT_INTERVAL_MINUTES", 30, minimum=0, maximum=1440
            ),
            refresh_account_batch=_bounded_int(
                env, "REFRESH_ACCOUNT_BATCH", 20, minimum=1, maximum=200
            ),
            refresh_token_keepalive_days=_bounded_int(
                env, "REFRESH_TOKEN_KEEPALIVE_DAYS", 3, minimum=1, maximum=30
            ),
            image_account_concurrency=_bounded_int(
                env, "IMAGE_ACCOUNT_CONCURRENCY", 3, minimum=1, maximum=10
            ),
            media_cleanup_interval_minutes=_bounded_int(
                env, "MEDIA_CLEANUP_INTERVAL_MINUTES", 30, minimum=0, maximum=1440
            ),
        )


def load_paths(environ: Mapping[str, str] | None = None) -> Paths:
    return Paths.from_environment(environ)


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    return Settings.from_environment(environ)


class OAuthConfigError(ConfigError):
    """OAuth 显式配置非法。消息只描述变量名/规则，不回显取值。"""


class OAuthAvailability(str, Enum):
    """OAuth 可用性：只有 ``enabled`` 才允许创建授权 URL/会话。"""

    ENABLED = "enabled"
    NOT_CONFIGURED = "not_configured"
    INVALID_CONFIG = "invalid_config"


def _oauth_text(value: object, name: str, *, max_bytes: int) -> str:
    if not isinstance(value, str):
        raise OAuthConfigError(f"{name} 必须是字符串")
    text = value.strip()
    if not text:
        raise OAuthConfigError(f"{name} 未设置")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise OAuthConfigError(f"{name} 不得包含空白或控制字符")
    if len(text.encode("utf-8")) > max_bytes:
        raise OAuthConfigError(f"{name} 超过最大长度")
    return text


def _oauth_https_url(value: object, name: str, *, allow_query: bool) -> str:
    """只接受 https、无 fragment/userinfo 的显式 URL；不回显取值。"""
    text = _oauth_text(value, name, max_bytes=2_048)
    try:
        parts = urlsplit(text)
    except ValueError:
        # 畸形 IPv6 等解析异常统一为固定配置错误，绝不回显原始 URL。
        raise OAuthConfigError(f"{name} URL 非法") from None
    if parts.scheme.lower() != "https":
        raise OAuthConfigError(f"{name} 必须是 https URL")
    if not parts.hostname:
        raise OAuthConfigError(f"{name} 缺少主机名")
    if parts.username or parts.password:
        raise OAuthConfigError(f"{name} 不得包含用户信息")
    if parts.fragment:
        raise OAuthConfigError(f"{name} 不得包含 fragment")
    if not allow_query and parts.query:
        raise OAuthConfigError(f"{name} 不得包含 query")
    if "\\" in text:
        raise OAuthConfigError(f"{name} 含非法字符")
    try:
        port = parts.port
    except ValueError:
        raise OAuthConfigError(f"{name} 端口非法") from None
    if port is not None and not (0 < port < 65_536):
        raise OAuthConfigError(f"{name} 端口非法")
    return text


def _oauth_scope(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise OAuthConfigError("OAUTH_SCOPE 必须是字符串")
    text = value.strip()
    if not text:
        raise OAuthConfigError("OAUTH_SCOPE 不能为空")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise OAuthConfigError("OAUTH_SCOPE 不得包含控制字符")
    if len(text.encode("utf-8")) > OAUTH_MAX_SCOPE_BYTES:
        raise OAuthConfigError("OAUTH_SCOPE 超过最大长度")
    return text


def _oauth_int(value: object, name: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        raise OAuthConfigError(f"{name} 必须是整数")
    if value < minimum or value > maximum:
        raise OAuthConfigError(f"{name} 超出允许范围")
    return value


def _env_required(environ: Mapping[str, str], name: str) -> str | None:
    raw = environ.get(name)
    if raw is None:
        return None
    text = raw.strip()
    return text or None


def _env_oauth_int(
    environ: Mapping[str, str],
    name: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    raw = environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    text = raw.strip()
    if not text.isdigit():
        raise OAuthConfigError(f"{name} 必须是整数")
    return _oauth_int(int(text), name, minimum=minimum, maximum=maximum)


@dataclass(frozen=True, slots=True)
class OAuthSettings:
    """OAuth 显式配置（无任何秘密）。

    * 缺省/未完整配置时 ``availability`` 为 ``not_configured``/``invalid_config``；
      **绝不**由默认值或 ``PUBLIC_BASE_URL`` 推导端点/重定向地址；
    * 只有 ``enabled`` 才允许创建授权 URL 与会话；
    * 不含 ``client_secret`` 字段，也不读取任何 secret 环境变量。
    """

    availability: OAuthAvailability = OAuthAvailability.NOT_CONFIGURED
    client_id: str | None = None
    redirect_uri: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    scope: str | None = None
    session_ttl_seconds: int = OAUTH_DEFAULT_SESSION_TTL_SECONDS
    max_sessions: int = OAUTH_DEFAULT_MAX_SESSIONS

    def __post_init__(self) -> None:
        availability = OAuthAvailability(self.availability)
        object.__setattr__(self, "availability", availability)
        _oauth_int(
            self.session_ttl_seconds,
            "OAUTH_SESSION_TTL_SECONDS",
            minimum=OAUTH_MIN_SESSION_TTL_SECONDS,
            maximum=OAUTH_MAX_SESSION_TTL_SECONDS,
        )
        _oauth_int(
            self.max_sessions,
            "OAUTH_MAX_SESSIONS",
            minimum=OAUTH_MIN_MAX_SESSIONS,
            maximum=OAUTH_MAX_MAX_SESSIONS,
        )
        if availability is OAuthAvailability.ENABLED:
            if not all(
                (self.client_id, self.redirect_uri, self.authorization_endpoint, self.token_endpoint)
            ):
                raise OAuthConfigError("OAuth 配置不完整")
            # 直接构造也必须经过与 enabled_for 相同的 URL/长度校验。
            _oauth_text(self.client_id, "OAUTH_CLIENT_ID", max_bytes=OAUTH_MAX_CLIENT_ID_BYTES)
            _oauth_https_url(self.redirect_uri, "OAUTH_REDIRECT_URI", allow_query=False)
            _oauth_https_url(
                self.authorization_endpoint,
                "OAUTH_AUTHORIZATION_ENDPOINT",
                allow_query=True,
            )
            _oauth_https_url(self.token_endpoint, "OAUTH_TOKEN_ENDPOINT", allow_query=True)
            _oauth_scope(self.scope)
        elif any(
            (self.client_id, self.redirect_uri, self.authorization_endpoint, self.token_endpoint, self.scope)
        ):
            raise OAuthConfigError("未启用时不得携带 OAuth 配置字段")

    @property
    def enabled(self) -> bool:
        return self.availability is OAuthAvailability.ENABLED

    @property
    def disabled(self) -> bool:
        return not self.enabled

    @classmethod
    def not_configured(cls) -> "OAuthSettings":
        return cls(availability=OAuthAvailability.NOT_CONFIGURED)

    @classmethod
    def invalid_config(cls) -> "OAuthSettings":
        return cls(availability=OAuthAvailability.INVALID_CONFIG)

    @classmethod
    def enabled_for(
        cls,
        *,
        client_id: object,
        redirect_uri: object,
        authorization_endpoint: object,
        token_endpoint: object,
        scope: object = None,
        session_ttl_seconds: int = OAUTH_DEFAULT_SESSION_TTL_SECONDS,
        max_sessions: int = OAUTH_DEFAULT_MAX_SESSIONS,
    ) -> "OAuthSettings":
        return cls(
            availability=OAuthAvailability.ENABLED,
            client_id=_oauth_text(client_id, "OAUTH_CLIENT_ID", max_bytes=OAUTH_MAX_CLIENT_ID_BYTES),
            redirect_uri=_oauth_https_url(
                redirect_uri, "OAUTH_REDIRECT_URI", allow_query=False
            ),
            authorization_endpoint=_oauth_https_url(
                authorization_endpoint, "OAUTH_AUTHORIZATION_ENDPOINT", allow_query=True
            ),
            token_endpoint=_oauth_https_url(
                token_endpoint, "OAUTH_TOKEN_ENDPOINT", allow_query=True
            ),
            scope=_oauth_scope(scope),
            session_ttl_seconds=_oauth_int(
                session_ttl_seconds,
                "OAUTH_SESSION_TTL_SECONDS",
                minimum=OAUTH_MIN_SESSION_TTL_SECONDS,
                maximum=OAUTH_MAX_SESSION_TTL_SECONDS,
            ),
            max_sessions=_oauth_int(
                max_sessions,
                "OAUTH_MAX_SESSIONS",
                minimum=OAUTH_MIN_MAX_SESSIONS,
                maximum=OAUTH_MAX_MAX_SESSIONS,
            ),
        )

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> "OAuthSettings":
        """从环境读取；任何缺失/非法值都降级为 disabled，**绝不抛出**。

        全部必填变量都不存在/为空 → ``not_configured``；只提供了一部分或取值
        非法 → ``invalid_config``。OAuth 问题不得导致 APP 主启动失败。
        """
        env = os.environ if environ is None else environ
        required_names = (
            "OAUTH_CLIENT_ID",
            "OAUTH_REDIRECT_URI",
            "OAUTH_AUTHORIZATION_ENDPOINT",
            "OAUTH_TOKEN_ENDPOINT",
        )
        values = {name: _env_required(env, name) for name in required_names}
        present = [name for name, value in values.items() if value is not None]
        optional_names = ("OAUTH_SCOPE", "OAUTH_SESSION_TTL_SECONDS", "OAUTH_MAX_SESSIONS")
        optional_present = any(
            (env.get(name) or "").strip() for name in optional_names
        )
        if not present and not optional_present:
            return cls.not_configured()
        if len(present) != len(required_names):
            return cls.invalid_config()
        try:
            return cls.enabled_for(
                client_id=values["OAUTH_CLIENT_ID"],
                redirect_uri=values["OAUTH_REDIRECT_URI"],
                authorization_endpoint=values["OAUTH_AUTHORIZATION_ENDPOINT"],
                token_endpoint=values["OAUTH_TOKEN_ENDPOINT"],
                scope=(env.get("OAUTH_SCOPE") or "").strip() or None,
                session_ttl_seconds=_env_oauth_int(
                    env,
                    "OAUTH_SESSION_TTL_SECONDS",
                    OAUTH_DEFAULT_SESSION_TTL_SECONDS,
                    minimum=OAUTH_MIN_SESSION_TTL_SECONDS,
                    maximum=OAUTH_MAX_SESSION_TTL_SECONDS,
                ),
                max_sessions=_env_oauth_int(
                    env,
                    "OAUTH_MAX_SESSIONS",
                    OAUTH_DEFAULT_MAX_SESSIONS,
                    minimum=OAUTH_MIN_MAX_SESSIONS,
                    maximum=OAUTH_MAX_MAX_SESSIONS,
                ),
            )
        except (OAuthConfigError, ValueError):
            return cls.invalid_config()


def load_oauth_settings(environ: Mapping[str, str] | None = None) -> OAuthSettings:
    return OAuthSettings.from_environment(environ)
