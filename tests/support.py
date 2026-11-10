"""测试辅助：假配置、临时目录、可选依赖探测。"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from unittest import mock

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


def bootstrap_for_tests(paths, *, check_crypto_backend: bool = False, **kwargs):
    """本机 fake-data 单测显式放宽非 POSIX 权限校验；生产路径绝不这样调用。

    本机未安装 ``cryptography``（禁止联网安装）时，默认把 bootstrap 的 AES
    后端探测 patch 成通过，以免与密钥/迁移无关的用例被环境阻塞；这不代表
    真实后端已验证。若依赖可用（或传入 ``check_crypto_backend=True``）则走
    真实探测；真实后端用例配合 ``HAS_CRYPTOGRAPHY`` 显式 skip。
    """
    kwargs.setdefault("allow_non_posix", os.name != "posix")
    if check_crypto_backend or HAS_CRYPTOGRAPHY:
        return bootstrap_module.bootstrap(paths, **kwargs)
    with mock.patch(
        "app.bootstrap.field_crypto.require_aead_backend", return_value=None
    ):
        return bootstrap_module.bootstrap(paths, **kwargs)
