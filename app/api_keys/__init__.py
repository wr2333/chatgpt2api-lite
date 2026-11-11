"""API Key 安全包（Phase 4A 首个切片）。

本包不包含 HTTP 路由、不发起网络请求、不实现任何验证/风控/浏览器绕过；
只提供可测试的本地持久化与鉴权内核：

* ``models``：固定安全码、公开视图与输入边界；
* ``repository``：纯 SQL，只存 hash + 展示前缀，不持密钥；
* ``service``：``secrets`` 生成、恒时验证、节流 ``last_used``、条件吊销与审计。
"""

from __future__ import annotations

from app.api_keys.models import (
    API_KEY_CREATE,
    API_KEY_DIGEST_LABEL,
    API_KEY_PREFIX,
    API_KEY_REVOKE,
    INVALID_FORMAT,
    LAST_USED_MIN_INTERVAL_SECONDS,
    REVOKED_KEY,
    UNKNOWN_KEY,
    ApiKeyError,
    ApiKeyNotFound,
    ApiKeyRejected,
    ApiKeyValidationError,
    ApiKeyView,
    CreatedApiKey,
    utc_now,
)
from app.api_keys.service import ApiKeyService, DigestCipherLike

__all__ = [
    "API_KEY_CREATE",
    "API_KEY_DIGEST_LABEL",
    "API_KEY_PREFIX",
    "API_KEY_REVOKE",
    "INVALID_FORMAT",
    "LAST_USED_MIN_INTERVAL_SECONDS",
    "REVOKED_KEY",
    "UNKNOWN_KEY",
    "ApiKeyError",
    "ApiKeyNotFound",
    "ApiKeyRejected",
    "ApiKeyService",
    "ApiKeyValidationError",
    "ApiKeyView",
    "CreatedApiKey",
    "DigestCipherLike",
    "utc_now",
]
