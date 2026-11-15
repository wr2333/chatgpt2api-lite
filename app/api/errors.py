"""OpenAI 风格固定错误对象与状态码映射（纯标准库，无框架/HTTP 依赖）。

安全边界：

* 错误码、状态码、类型与消息全部来自**固定表**：调用方只能按 code 取，
  不接受动态 message/param 输入，因此不会把请求内容或上游文本带进响应体；
* 未知或非字符串 code 一律安全回退到 ``internal_error``（500），不回显输入；
* 图片契约中由客户端输入/模型目录校验触发的 code 全部固定映射为 400，
  仅内部结果不可信（``invalid_result``）显式别名到 500 ``internal_error``；
* ``payload_too_large`` 是唯一 413 code：只用于请求体超过 ``MAX_BODY_BYTES``
  的传输层拒绝，不携带任何请求长度/内容；
* 只有 :data:`QUEUE_FULL` 携带 ``retry_after``：缺省固定 1 秒；调用方可用
  ``error_spec(QUEUE_FULL, retry_after=<配置整数>)`` 传入严格 ``1..3600`` 的真正
  ``int``（排 bool），非法值安全回退到默认 1 且不回显输入；其他 code 一律
  不携带 ``retry_after``（传入也被忽略，不会进入规格或响应体）；
* ``repr`` 只显示 code 与 status，消息与参数不进入调试输出。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

__all__ = [
    "AUTHENTICATION_FAILED",
    "CONTENT_POLICY_VIOLATION",
    "DEFAULT_RETRY_AFTER_SECONDS",
    "EDIT_UNSUPPORTED",
    "ERROR_CODES",
    "IMAGE_CONTRACT_ERROR_CODES",
    "IMAGE_RESULT_ERROR_CODES",
    "INSUFFICIENT_QUOTA",
    "INTERNAL_ERROR",
    "INVALID_IMAGE",
    "INVALID_MASK",
    "INVALID_MODEL",
    "INVALID_N",
    "INVALID_PROMPT",
    "INVALID_QUALITY",
    "INVALID_REQUEST",
    "INVALID_SIZE",
    "MEDIA_STORAGE_FAILED",
    "MEDIA_STORAGE_FULL",
    "MODEL_NOT_FOUND",
    "MAX_RETRY_AFTER_SECONDS",
    "MIN_RETRY_AFTER_SECONDS",
    "N_EXCEEDS_MODEL_LIMIT",
    "NO_AVAILABLE_ACCOUNT",
    "NO_IMAGE_GENERATED",
    "NOT_IMPLEMENTED",
    "OpenAIErrorBody",
    "PAYLOAD_TOO_LARGE",
    "QUEUE_FULL",
    "RESPONSE_FORMAT_UNSUPPORTED",
    "RETRY_AFTER_CODES",
    "SIZE_UNSUPPORTED",
    "STREAM_UNSUPPORTED",
    "TASK_NOT_FOUND",
    "UPSTREAM_AUTH_FAILED",
    "UPSTREAM_BAD_REQUEST",
    "UPSTREAM_ERROR",
    "UPSTREAM_NOT_CONFIGURED",
    "UPSTREAM_TIMEOUT",
    "ErrorSpec",
    "error_body",
    "error_spec",
    "retry_after_seconds",
]

AUTHENTICATION_FAILED: Final = "authentication_failed"
INVALID_REQUEST: Final = "invalid_request"
STREAM_UNSUPPORTED: Final = "stream_unsupported"
MODEL_NOT_FOUND: Final = "model_not_found"
RESPONSE_FORMAT_UNSUPPORTED: Final = "response_format_unsupported"
QUEUE_FULL: Final = "queue_full"
NOT_IMPLEMENTED: Final = "not_implemented"
UPSTREAM_NOT_CONFIGURED: Final = "upstream_not_configured"
INTERNAL_ERROR: Final = "internal_error"
# 真实上游调用失败（网络/状态码/未产出结果）。
UPSTREAM_ERROR: Final = "upstream_error"
UPSTREAM_TIMEOUT: Final = "upstream_timeout"
UPSTREAM_BAD_REQUEST: Final = "upstream_bad_request"
UPSTREAM_AUTH_FAILED: Final = "upstream_auth_failed"
NO_AVAILABLE_ACCOUNT: Final = "no_available_account"
NO_IMAGE_GENERATED: Final = "no_image_generated"
CONTENT_POLICY_VIOLATION: Final = "content_policy_violation"
INSUFFICIENT_QUOTA: Final = "insufficient_quota"
# 媒体落盘失败（磁盘水位/写入/DB），不属于上游错误。
MEDIA_STORAGE_FULL: Final = "media_storage_full"
MEDIA_STORAGE_FAILED: Final = "media_storage_failed"
TASK_NOT_FOUND: Final = "task_not_found"
# 传输层 413：请求体超过 ``MAX_BODY_BYTES``；不携带实际长度。
PAYLOAD_TOO_LARGE: Final = "payload_too_large"

# 图片契约错误：可由客户端输入或模型目录校验触发。
INVALID_PROMPT: Final = "invalid_prompt"
INVALID_MODEL: Final = "invalid_model"
INVALID_N: Final = "invalid_n"
INVALID_SIZE: Final = "invalid_size"
INVALID_QUALITY: Final = "invalid_quality"
INVALID_IMAGE: Final = "invalid_image"
INVALID_MASK: Final = "invalid_mask"
EDIT_UNSUPPORTED: Final = "edit_unsupported"
N_EXCEEDS_MODEL_LIMIT: Final = "n_exceeds_model_limit"
SIZE_UNSUPPORTED: Final = "size_unsupported"

# 只表示内部结果不可信：绝不能作为响应 code 回给客户端。
INVALID_RESULT: Final = "invalid_result"

ERROR_CODES: Final = frozenset(
    {
        AUTHENTICATION_FAILED,
        INVALID_REQUEST,
        INVALID_PROMPT,
        INVALID_MODEL,
        INVALID_N,
        STREAM_UNSUPPORTED,
        MODEL_NOT_FOUND,
        RESPONSE_FORMAT_UNSUPPORTED,
        INVALID_SIZE,
        INVALID_QUALITY,
        INVALID_IMAGE,
        INVALID_MASK,
        EDIT_UNSUPPORTED,
        N_EXCEEDS_MODEL_LIMIT,
        SIZE_UNSUPPORTED,
        QUEUE_FULL,
        NOT_IMPLEMENTED,
        UPSTREAM_NOT_CONFIGURED,
        UPSTREAM_ERROR,
        UPSTREAM_TIMEOUT,
        UPSTREAM_BAD_REQUEST,
        UPSTREAM_AUTH_FAILED,
        NO_AVAILABLE_ACCOUNT,
        NO_IMAGE_GENERATED,
        CONTENT_POLICY_VIOLATION,
        INSUFFICIENT_QUOTA,
        MEDIA_STORAGE_FULL,
        MEDIA_STORAGE_FAILED,
        TASK_NOT_FOUND,
        INTERNAL_ERROR,
        PAYLOAD_TOO_LARGE,
    }
)

# 明确分类：客户端的 400 错误集合与内部 500 别名集合互不相交且覆盖图片契约码。
IMAGE_CONTRACT_ERROR_CODES: Final = frozenset(
    {
        INVALID_REQUEST,
        INVALID_PROMPT,
        INVALID_MODEL,
        INVALID_N,
        STREAM_UNSUPPORTED,
        RESPONSE_FORMAT_UNSUPPORTED,
        INVALID_SIZE,
        INVALID_QUALITY,
        INVALID_IMAGE,
        INVALID_MASK,
        MODEL_NOT_FOUND,
        EDIT_UNSUPPORTED,
        N_EXCEEDS_MODEL_LIMIT,
        SIZE_UNSUPPORTED,
    }
)
IMAGE_RESULT_ERROR_CODES: Final = frozenset({INVALID_RESULT})

# 内部不可信码 -> 固定响应码；只允许这一条固定别名，不拼接任何输入。
_ALIASES: Final[dict[str, str]] = {INVALID_RESULT: INTERNAL_ERROR}

# 固定回压值区间：与队列内部 ``retry_after_seconds`` 配置同源（严格 1..3600 的 int）。
MIN_RETRY_AFTER_SECONDS: Final = 1
MAX_RETRY_AFTER_SECONDS: Final = 3_600
# 未传/非法 override 时的固定默认值：不按请求动态计算，避免泄露队列内部状态。
DEFAULT_RETRY_AFTER_SECONDS: Final = MIN_RETRY_AFTER_SECONDS
RETRY_AFTER_CODES: Final = frozenset({QUEUE_FULL, INSUFFICIENT_QUOTA})

_TYPE_AUTHENTICATION: Final = "authentication_error"
_TYPE_INVALID: Final = "invalid_request_error"
_TYPE_SERVER: Final = "server_error"

# code -> (status, type, message)；消息是固定常量，不含任何输入。
_CANONICAL: Final[dict[str, tuple[int, str, str]]] = {
    AUTHENTICATION_FAILED: (401, _TYPE_AUTHENTICATION, "Authentication failed."),
    INVALID_REQUEST: (400, _TYPE_INVALID, "Invalid request."),
    STREAM_UNSUPPORTED: (400, _TYPE_INVALID, "Streaming is not supported."),
    MODEL_NOT_FOUND: (400, _TYPE_INVALID, "Model not found."),
    RESPONSE_FORMAT_UNSUPPORTED: (
        400,
        _TYPE_INVALID,
        "Response format is not supported.",
    ),
    INVALID_PROMPT: (400, _TYPE_INVALID, "Prompt is invalid."),
    INVALID_MODEL: (400, _TYPE_INVALID, "Model is invalid."),
    INVALID_N: (400, _TYPE_INVALID, "Image count is invalid."),
    INVALID_SIZE: (400, _TYPE_INVALID, "Size is invalid."),
    INVALID_QUALITY: (400, _TYPE_INVALID, "Quality is invalid."),
    INVALID_IMAGE: (400, _TYPE_INVALID, "Image input is invalid."),
    INVALID_MASK: (400, _TYPE_INVALID, "Mask is invalid."),
    EDIT_UNSUPPORTED: (400, _TYPE_INVALID, "Image editing is not supported."),
    N_EXCEEDS_MODEL_LIMIT: (
        400,
        _TYPE_INVALID,
        "Image count exceeds the model limit.",
    ),
    SIZE_UNSUPPORTED: (400, _TYPE_INVALID, "Size is not supported."),
    QUEUE_FULL: (429, _TYPE_INVALID, "Queue is full."),
    NOT_IMPLEMENTED: (501, _TYPE_SERVER, "Not implemented."),
    UPSTREAM_NOT_CONFIGURED: (503, _TYPE_SERVER, "Upstream is not configured."),
    UPSTREAM_ERROR: (502, _TYPE_SERVER, "Upstream request failed."),
    UPSTREAM_TIMEOUT: (504, _TYPE_SERVER, "Upstream request timed out."),
    UPSTREAM_BAD_REQUEST: (400, _TYPE_INVALID, "Upstream rejected the request."),
    UPSTREAM_AUTH_FAILED: (502, _TYPE_SERVER, "Upstream account is unavailable."),
    NO_AVAILABLE_ACCOUNT: (503, _TYPE_SERVER, "No available upstream account."),
    NO_IMAGE_GENERATED: (502, _TYPE_SERVER, "No image was generated."),
    CONTENT_POLICY_VIOLATION: (
        400,
        _TYPE_INVALID,
        "The request was rejected by the upstream content policy.",
    ),
    INSUFFICIENT_QUOTA: (429, _TYPE_INVALID, "Insufficient image quota."),
    MEDIA_STORAGE_FULL: (507, _TYPE_SERVER, "Media storage is full."),
    MEDIA_STORAGE_FAILED: (500, _TYPE_SERVER, "Failed to store the generated image."),
    TASK_NOT_FOUND: (404, _TYPE_INVALID, "Task not found."),
    INTERNAL_ERROR: (500, _TYPE_SERVER, "Internal error."),
    PAYLOAD_TOO_LARGE: (413, _TYPE_INVALID, "Request body is too large."),
}

# 固定 param 归属：仅用于声明出错位置，值仍是常量。
_PARAMS: Final[dict[str, str]] = {
    STREAM_UNSUPPORTED: "stream",
    MODEL_NOT_FOUND: "model",
    RESPONSE_FORMAT_UNSUPPORTED: "response_format",
    INVALID_PROMPT: "prompt",
    INVALID_MODEL: "model",
    INVALID_N: "n",
    INVALID_SIZE: "size",
    INVALID_QUALITY: "quality",
    INVALID_IMAGE: "image",
    INVALID_MASK: "mask",
    EDIT_UNSUPPORTED: "model",
    N_EXCEEDS_MODEL_LIMIT: "n",
    SIZE_UNSUPPORTED: "size",
}


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    """一条固定错误规格；构造结果必须与固定表一致。

    ``retry_after`` 只属于 :data:`RETRY_AFTER_CODES`，必须是真正的 ``int``（排
    bool）且在 ``1..3600`` 内；其他 code 携带任何 ``retry_after`` 都拒绝。
    """

    code: str
    status: int
    error_type: str = field(repr=False)
    message: str = field(repr=False)
    param: str | None = field(default=None, repr=False)
    retry_after: int | None = None

    def __post_init__(self) -> None:
        canonical = _CANONICAL.get(self.code)
        if canonical is None:
            raise ValueError("unknown error code")
        if (self.status, self.error_type, self.message) != canonical:
            raise ValueError("non-canonical error spec")
        if self.param != _PARAMS.get(self.code):
            raise ValueError("non-canonical error param")
        if self.code in RETRY_AFTER_CODES:
            if not _is_retry_after(self.retry_after):
                # 固定消息，不回显非法输入。
                raise ValueError("invalid retry_after")
        elif self.retry_after is not None:
            raise ValueError("retry_after not allowed")

    def __repr__(self) -> str:
        return f"ErrorSpec(code={self.code!r}, status={self.status!r})"


@dataclass(frozen=True, slots=True)
class OpenAIErrorBody:
    """OpenAI 兼容错误体（只有固定字段，不含输入回显）。"""

    code: str
    error_type: str = field(repr=False)
    message: str = field(repr=False)
    param: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        return f"OpenAIErrorBody(code={self.code!r})"

    def to_dict(self) -> dict[str, object]:
        return {
            "error": {
                "message": self.message,
                "type": self.error_type,
                "param": self.param,
                "code": self.code,
            }
        }


def _is_retry_after(value: object) -> bool:
    """只接受严格 1..3600 的真正 int；bool 不是合法秒数。"""
    if type(value) is not int:
        return False
    seconds = int(value)  # type: ignore[call-overload]
    return MIN_RETRY_AFTER_SECONDS <= seconds <= MAX_RETRY_AFTER_SECONDS


def error_spec(code: object, *, retry_after: object = None) -> ErrorSpec:
    """按固定表解析 code；未知/非法输入安全回退到 ``internal_error``。

    ``retry_after`` 只对 :data:`RETRY_AFTER_CODES` 生效：未传用固定默认 1，非法
    值也安全回退到默认 1（不报错、不回显输入）；其他 code 忽略该参数。
    """
    resolved = _ALIASES.get(code, code) if isinstance(code, str) else code
    if not isinstance(resolved, str) or resolved not in _CANONICAL:
        resolved = INTERNAL_ERROR
    status, error_type, message = _CANONICAL[resolved]
    resolved_retry_after: int | None = None
    if resolved in RETRY_AFTER_CODES:
        resolved_retry_after = (
            int(retry_after)  # type: ignore[call-overload]
            if _is_retry_after(retry_after)
            else DEFAULT_RETRY_AFTER_SECONDS
        )
    return ErrorSpec(
        code=resolved,
        status=status,
        error_type=error_type,
        message=message,
        param=_PARAMS.get(resolved),
        retry_after=resolved_retry_after,
    )


def retry_after_seconds(code: object, *, retry_after: object = None) -> int | None:
    """返回回压秒数；非回压 code 返回 ``None``。"""
    return error_spec(code, retry_after=retry_after).retry_after


def error_body(code: object) -> OpenAIErrorBody:
    spec = error_spec(code)
    return OpenAIErrorBody(
        code=spec.code,
        error_type=spec.error_type,
        message=spec.message,
        param=spec.param,
    )
