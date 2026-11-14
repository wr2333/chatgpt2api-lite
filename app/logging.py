"""结构化日志 + 脱敏（标准库 logging，无第三方依赖）。

设计要点：

* :func:`redact_text` 是纯函数，可单测；任何日志文本（含异常消息、URL）都先过它；
* :func:`redaction_processor` 是 event dict 处理器（structlog 风格），供未来接入；
* :class:`RedactingFormatter` 把脱敏套在最终输出行上，作为最后一道防线；
* 掩码统一为 ``***``，绝不保留原字符串的任何片段；
* 不提供请求体日志能力（调用方不得把 body/multipart/base64 交给 logger）。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping, MutableMapping

__all__ = [
    "MASK",
    "SENSITIVE_KEYS",
    "RedactingFormatter",
    "configure_logging",
    "get_logger",
    "redact_text",
    "redaction_processor",
]

MASK = "***"

# 只列明确的敏感键，避免误伤普通字段（如 max_tokens）。
SENSITIVE_KEYS: tuple[str, ...] = (
    "access_token",
    "refresh_token",
    "id_token",
    "authorization",
    "password",
    "passwd",
    "client_secret",
    "api_key",
    "apikey",
    "x-api-key",
    "cookie",
    "set-cookie",
    "code_verifier",
    "pkce_verifier",
    "session_token",
)

# 一次性下载令牌查询键：`?download=<raw>` 不得出现在任何日志行。
_QUERY_KEYS: tuple[str, ...] = SENSITIVE_KEYS + (
    "token",
    "code",
    "state",
    "sig",
    "signature",
    "download",
)

_KEY_ALT = "|".join(re.escape(k) for k in sorted(_QUERY_KEYS, key=len, reverse=True))
_KEY_ALT_SENSITIVE = "|".join(
    re.escape(k) for k in sorted(SENSITIVE_KEYS, key=len, reverse=True)
)

# 1) 头部形式：Authorization: <scheme> <token> / Cookie: ...（消耗到行尾，避免泄漏尾部）
_AUTH_RE = re.compile(
    rf"(?i)\b({_KEY_ALT_SENSITIVE})\s*[:=]\s*[^\r\n]+"
)
# 2) JSON/日志里的 "key": "value"
_JSON_RE = re.compile(
    rf'(?i)("(?:{_KEY_ALT})"\s*:\s*")([^"]*)(")'
)
# 3) key=value（URL query、form、logfmt）
_PAIR_RE = re.compile(rf"(?i)\b({_KEY_ALT})=([^&\s\"'#,;)}}\]]+)")
# 4) Bearer <token>
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+([A-Za-z0-9._~+/=\-]{6,})")
# 5) 裸 JWT（三段式）
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}\b")
# 6) 常见 API key 前缀（sk-...）
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")

_SENSITIVE_LOOKUP = {k.lower() for k in SENSITIVE_KEYS}

MAX_DEPTH = 6


def redact_text(text: object) -> str:
    """把文本中所有已知敏感值替换为 ``***``；非字符串按 ``str()`` 处理。"""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)

    out = _AUTH_RE.sub(lambda m: f"{m.group(1)}: {MASK}", text)
    out = _JSON_RE.sub(lambda m: m.group(1) + MASK + m.group(3), out)
    out = _PAIR_RE.sub(lambda m: f"{m.group(1)}={MASK}", out)
    out = _BEARER_RE.sub(lambda m: f"{m.group(1)} {MASK}", out)
    out = _JWT_RE.sub(MASK, out)
    out = _SK_RE.sub(MASK, out)
    return out


def _redact_value(value: Any, depth: int) -> Any:
    if depth > MAX_DEPTH:
        return MASK
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            key: (
                MASK
                if isinstance(key, str) and key.lower() in _SENSITIVE_LOOKUP
                else _redact_value(val, depth + 1)
            )
            for key, val in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, depth + 1) for item in value]
    return value


def redaction_processor(
    logger: object, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """event dict 脱敏处理器（保持签名与 structlog processor 兼容）。"""
    safe = _redact_value(dict(event_dict), 0)
    event_dict.clear()
    event_dict.update(safe)  # type: ignore[arg-type]
    return event_dict


class RedactingFormatter(logging.Formatter):
    """最终输出前对整行做脱敏（异常堆栈同样覆盖）。"""

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


def configure_logging(level: int | str = logging.INFO) -> logging.Logger:
    """配置根 logger（幂等）；输出到 stderr，格式为 ``时间 级别 logger 消息``。"""
    root = logging.getLogger()
    if not any(isinstance(h.formatter, RedactingFormatter) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(
            RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
        root.handlers = [handler]
    try:
        root.setLevel(level)
    except (ValueError, TypeError):
        root.setLevel(logging.INFO)
    # uvicorn 的默认 handler 也要覆盖，避免绕过脱敏
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "app"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
        logger.setLevel(level if isinstance(level, int) else logging.INFO)
    return logging.getLogger("app")


def get_logger(name: str = "app") -> logging.Logger:
    return logging.getLogger(name)
