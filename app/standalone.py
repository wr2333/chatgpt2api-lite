"""Standalone executable entry point."""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app.config import ConfigError, parse_public_base_url
from app.logging import (
    DEFAULT_LOG_FILE_COUNT,
    DEFAULT_LOG_FILE_MAX_MB,
    LOG_FILE_COUNT_MAX,
    LOG_FILE_COUNT_MIN,
    LOG_FILE_MAX_MB_LIMIT,
    LOG_FILE_MIN_MB_LIMIT,
)


class StandaloneConfigError(ValueError):
    """Standalone configuration is missing or invalid."""


@dataclass(frozen=True)
class StandaloneConfig:
    public_base_url: str
    host: str
    port: int
    data_dir: Path
    upstream_proxy: str
    log_level: str
    log_file_max_mb: int
    log_file_count: int


def executable_dir() -> Path:
    """程序所在目录：frozen 时为二进制目录，开发时为仓库根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def load_config(
    path: str | Path | None = None,
    environ: dict[str, str] | None = None,
) -> StandaloneConfig:
    env = os.environ if environ is None else environ
    config_path = Path(path or env.get("CHATGPT2API_CONFIG") or executable_dir() / "config.json").expanduser().resolve()
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise StandaloneConfigError("Unable to read standalone configuration") from None
    if not isinstance(raw, dict):
        raise StandaloneConfigError("Invalid standalone configuration")
    try:
        public_raw = raw.get("public_base_url")
        if not isinstance(public_raw, str):
            raise StandaloneConfigError("Invalid public_base_url")
        public_url = parse_public_base_url(public_raw)
        host = raw.get("host", "127.0.0.1")
        if not isinstance(host, str) or not host.strip():
            raise StandaloneConfigError("Invalid host")
        port = raw.get("port", 8080)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise StandaloneConfigError("Invalid port")
        data = raw.get("data_dir", "data")
        proxy = raw.get("upstream_proxy", "")
        level = raw.get("log_level", "info")
        max_bytes = raw.get("log_file_max_mb", DEFAULT_LOG_FILE_MAX_MB)
        file_count = raw.get("log_file_count", DEFAULT_LOG_FILE_COUNT)
        if not isinstance(data, str) or not data.strip():
            raise StandaloneConfigError("Invalid data_dir")
        if not isinstance(proxy, str) or not isinstance(level, str):
            raise StandaloneConfigError("Invalid standalone configuration")
        if level.strip().lower() not in {"critical", "error", "warning", "info", "debug", "trace"}:
            raise StandaloneConfigError("Invalid log_level")
        if (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or not LOG_FILE_MIN_MB_LIMIT <= max_bytes <= LOG_FILE_MAX_MB_LIMIT
        ):
            raise StandaloneConfigError("Invalid log_file_max_mb")
        if (
            isinstance(file_count, bool)
            or not isinstance(file_count, int)
            or not LOG_FILE_COUNT_MIN <= file_count <= LOG_FILE_COUNT_MAX
        ):
            raise StandaloneConfigError("Invalid log_file_count")
        data_path = Path(data.strip())
        if not data_path.is_absolute():
            data_path = config_path.parent / data_path
        return StandaloneConfig(
            public_url,
            host.strip(),
            port,
            data_path.resolve(),
            proxy.strip(),
            level.strip().lower(),
            max_bytes,
            file_count,
        )
    except ConfigError:
        raise StandaloneConfigError("Invalid public_base_url (HTTPS required)") from None


def apply_environment(config: StandaloneConfig, environ: dict[str, str] | None = None) -> None:
    env = os.environ if environ is None else environ
    env.setdefault("APP_DATA_DIR", str(config.data_dir))
    env.setdefault("PUBLIC_BASE_URL", config.public_base_url)
    env.setdefault("LOG_LEVEL", config.log_level)
    env.setdefault("LOG_FILE", str(config.data_dir / "app.log"))
    env.setdefault("LOG_FILE_MAX_MB", str(config.log_file_max_mb))
    env.setdefault("LOG_FILE_COUNT", str(config.log_file_count))
    if config.upstream_proxy:
        env.setdefault("UPSTREAM_PROXY", config.upstream_proxy)


def check_installation() -> None:
    import uvicorn  # noqa: F401 - 确认运行期服务器依赖已打包
    import app.main  # noqa: F401 - 触发全部运行期模块导入
    from app.admin.routes import STATIC_DIR, TEMPLATES_DIR
    from app.migrate import MIGRATIONS_DIR

    for path in (TEMPLATES_DIR, STATIC_DIR, MIGRATIONS_DIR):
        if not path.is_dir():
            raise RuntimeError("Required application resources are missing")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)
    if args.version:
        print("chatgpt2api-lite 0.1.0")
        return 0
    try:
        config = load_config(args.config)
        apply_environment(config)
        if args.check:
            check_installation()
            print("standalone-check: OK")
            return 0
        import uvicorn
        from app.main import app as app_object

        uvicorn.run(
            app_object,
            host=config.host,
            port=config.port,
            workers=1,
            proxy_headers=True,
            log_level=config.log_level,
        )
        return 0
    except Exception:
        print("standalone: configuration or startup failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
