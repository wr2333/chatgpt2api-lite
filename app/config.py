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
    "ConfigError",
    "Paths",
    "Settings",
    "load_paths",
    "load_settings",
    "parse_public_base_url",
    "positive_int",
]

DEFAULT_DATA_DIR = "/data"
DEFAULT_MAX_BODY_BYTES = 26_214_400  # 与 .env.example / compose 的默认值一致
DEFAULT_RESULT_MAX_BYTES = 8_388_608
DEFAULT_APP_UID = 10_001
DEFAULT_APP_GID = 10_001

DB_DIRNAME = "db"
MEDIA_DIRNAME = "media"
MEDIA_TMP_DIRNAME = "tmp"
CONFIG_DIRNAME = "config"
SECRETS_DIRNAME = "secrets"
BACKUP_DIRNAME = "backup"
DB_FILENAME = "app.sqlite3"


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


@dataclass(frozen=True, slots=True)
class Paths:
    """数据卷内的固定目录结构（默认根 ``/data``）。"""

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


@dataclass(frozen=True, slots=True)
class Settings:
    """一次性、不可变的运行配置。"""

    base_url: str
    max_body_bytes: int
    result_max_bytes: int
    app_uid: int
    app_gid: int
    paths: Paths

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
        )


def load_paths(environ: Mapping[str, str] | None = None) -> Paths:
    return Paths.from_environment(environ)


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    return Settings.from_environment(environ)
