"""Phase 0 运行配置。

只用标准库读取环境变量，不引入 pydantic-settings。
安全约束：
* ``PUBLIC_BASE_URL`` 必须显式提供、必须 https、不得带 query/fragment/userinfo，
  并且**绝不**从请求的 ``Host``/``X-Forwarded-Host`` 头推导。
* 所有数值型配置必须是正整数。
* 任何错误消息只描述变量名与规则，不回显取值（避免把敏感字符串写进日志）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

__all__ = [
    "ADMIN_INITIAL_PASSWORD_FILENAME",
    "ConfigError",
    "Paths",
    "Settings",
    "load_paths",
    "load_settings",
    "parse_public_base_url",
    "positive_int",
]

DEFAULT_DATA_DIR = "/data"
DEFAULT_MAX_BODY_BYTES = 26_214_400  # 与 deploy/standalone/config.example.json / 独立程序默认值一致
DEFAULT_RESULT_MAX_BYTES = 26_214_400
DEFAULT_APP_UID = 10_001
DEFAULT_APP_GID = 10_001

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
    paths: Paths
    # ---- 上游图片链路（可选；默认值即可工作）----
    upstream_proxy: str | None = None
    upstream_impersonate: str = "chrome110"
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
            paths=Paths.from_environment(env),
            upstream_proxy=_upstream_proxy(env),
            upstream_impersonate=_upstream_text(
                env, "UPSTREAM_IMPERSONATE", "chrome110", max_chars=64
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
                env, "REFRESH_ACCOUNT_INTERVAL_MINUTES", 360, minimum=0, maximum=1440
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
