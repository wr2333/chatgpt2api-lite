"""测试辅助：假配置、临时目录、可选依赖探测。"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

from app import bootstrap as bootstrap_module
from app.config import Settings

PUBLIC_BASE_URL = "https://api.example.test"


def module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


HAS_FASTAPI = module_available("fastapi") and module_available("httpx")
HAS_CRYPTOGRAPHY = module_available("cryptography")


def env_for(tmp: Path, **overrides: str) -> dict[str, str]:
    env = {
        "PUBLIC_BASE_URL": PUBLIC_BASE_URL,
        "APP_DATA_DIR": str(tmp / "data"),
        "MAX_BODY_BYTES": "1024",
        "RESULT_MAX_BYTES": "512",
        "APP_UID": "10001",
        "APP_GID": "10001",
    }
    env.update(overrides)
    return env


def settings_for(tmp: Path, **overrides: str) -> Settings:
    return Settings.from_environment(env_for(tmp, **overrides))


def bootstrap_for_tests(paths, **kwargs):
    """本机 fake-data 单测显式放宽非 POSIX 权限校验；生产路径绝不这样调用。"""
    kwargs.setdefault("allow_non_posix", os.name != "posix")
    return bootstrap_module.bootstrap(paths, **kwargs)
