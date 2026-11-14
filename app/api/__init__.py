"""对外 API 的纯 Python 契约：固定错误对象/映射 + 请求头认证桥接。

本包不含 HTTP 框架、依赖注入、数据库或加密实现；认证只做请求头解析，并把
校验委托给调用方传入的现有 API Key 服务对象。
"""

from __future__ import annotations

from app.api.auth import (
    API_KEY_HEADER,
    AUTHENTICATION_FAILED,
    AUTHORIZATION_HEADER,
    AuthError,
    MAX_CREDENTIAL_BYTES,
    PresentedCredential,
    Verifier,
    authenticate,
    parse_credential,
)
from app.api.errors import (
    DEFAULT_RETRY_AFTER_SECONDS,
    ERROR_CODES,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    MODEL_NOT_FOUND,
    NOT_IMPLEMENTED,
    QUEUE_FULL,
    RESPONSE_FORMAT_UNSUPPORTED,
    RETRY_AFTER_CODES,
    STREAM_UNSUPPORTED,
    UPSTREAM_NOT_CONFIGURED,
    ErrorSpec,
    OpenAIErrorBody,
    error_body,
    error_spec,
    retry_after_seconds,
)

__all__ = [
    "API_KEY_HEADER",
    "AUTHENTICATION_FAILED",
    "AUTHORIZATION_HEADER",
    "AuthError",
    "DEFAULT_RETRY_AFTER_SECONDS",
    "ERROR_CODES",
    "ErrorSpec",
    "INTERNAL_ERROR",
    "INVALID_REQUEST",
    "MAX_CREDENTIAL_BYTES",
    "MODEL_NOT_FOUND",
    "NOT_IMPLEMENTED",
    "OpenAIErrorBody",
    "PresentedCredential",
    "QUEUE_FULL",
    "RESPONSE_FORMAT_UNSUPPORTED",
    "RETRY_AFTER_CODES",
    "STREAM_UNSUPPORTED",
    "UPSTREAM_NOT_CONFIGURED",
    "Verifier",
    "authenticate",
    "error_body",
    "error_spec",
    "parse_credential",
    "retry_after_seconds",
]
