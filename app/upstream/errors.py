"""上游错误分类（固定 code，消息不含上游原文/凭据/URL）。

映射到对外 API 固定错误规格由 :func:`api_error_code` 给出；调用方只按分类
选择响应，不拼接异常文本。
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "ACCOUNT_INVALID",
    "CONTENT_POLICY_VIOLATION",
    "NO_AVAILABLE_ACCOUNT",
    "NO_IMAGE_GENERATED",
    "NO_QUOTA",
    "QUEUE_FULL",
    "SAFE_MESSAGE",
    "UPSTREAM_BAD_REQUEST",
    "UPSTREAM_ERROR",
    "UPSTREAM_TIMEOUT",
    "UpstreamContentPolicy",
    "UpstreamError",
    "UpstreamInvalidAccount",
    "UpstreamNoImage",
    "UpstreamNoQuota",
    "UpstreamTimeout",
    "api_error_code",
]

# 内部错误码（同时也是对外的固定 code，见 app.api.errors）。
UPSTREAM_ERROR: Final = "upstream_error"
UPSTREAM_TIMEOUT: Final = "upstream_timeout"
UPSTREAM_BAD_REQUEST: Final = "upstream_bad_request"
CONTENT_POLICY_VIOLATION: Final = "content_policy_violation"
NO_IMAGE_GENERATED: Final = "no_image_generated"
NO_AVAILABLE_ACCOUNT: Final = "no_available_account"
NO_QUOTA: Final = "insufficient_quota"
ACCOUNT_INVALID: Final = "upstream_auth_failed"
QUEUE_FULL: Final = "queue_full"

SAFE_MESSAGE: Final = "上游请求失败，请稍后重试。"


class UpstreamError(RuntimeError):
    """上游错误基类：``code`` 固定，``status_code`` 为上游 HTTP 状态（可选）。"""

    code: str = UPSTREAM_ERROR
    status_code: int | None = None
    retry_after: int | None = None

    def __init__(
        self,
        code: str | None = None,
        *,
        status_code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        self.status_code = status_code
        if retry_after is not None and 1 <= int(retry_after) <= 3600:
            self.retry_after = int(retry_after)
        super().__init__(self.code)

    def __repr__(self) -> str:  # 不暴露上游细节
        return f"{type(self).__name__}(code={self.code!r})"


class UpstreamInvalidAccount(UpstreamError):
    """401/403：token 失效或未授权。"""

    code = ACCOUNT_INVALID


class UpstreamNoQuota(UpstreamError):
    """账号生图额度用尽。"""

    code = NO_QUOTA


class UpstreamTimeout(UpstreamError):
    """轮询/SSE 读取超过预算。"""

    code = UPSTREAM_TIMEOUT


class UpstreamContentPolicy(UpstreamError):
    """上游内容策略拒绝。"""

    code = CONTENT_POLICY_VIOLATION


class UpstreamNoImage(UpstreamError):
    """上游完成但没有任何图片产物。"""

    code = NO_IMAGE_GENERATED


def api_error_code(error: BaseException) -> str:
    """把任意异常折叠成对外固定 code。"""
    if isinstance(error, UpstreamError):
        code = error.code
    else:
        code = UPSTREAM_ERROR
    if code not in {
        UPSTREAM_ERROR,
        UPSTREAM_TIMEOUT,
        UPSTREAM_BAD_REQUEST,
        CONTENT_POLICY_VIOLATION,
        NO_IMAGE_GENERATED,
        NO_AVAILABLE_ACCOUNT,
        NO_QUOTA,
        ACCOUNT_INVALID,
        QUEUE_FULL,
    }:
        return UPSTREAM_ERROR
    return code
