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
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Mapping, MutableMapping

__all__ = [
    "DEFAULT_LOG_FILE_MAX_BYTES",
    "LOG_BACKUP_COUNT",
    "LOG_FILE_MAX_LIMIT_BYTES",
    "LOG_FILE_MIN_LIMIT_BYTES",
    "MASK",
    "SENSITIVE_KEYS",
    "TRACE",
    "RedactingFormatter",
    "configure_logging",
    "get_logger",
    "redact_text",
    "redaction_processor",
    "resolve_level",
]

MASK = "***"

TRACE = 5
logging.addLevelName(TRACE, "TRACE")

DEFAULT_LOG_FILE_MAX_BYTES = 10_485_760
LOG_FILE_MIN_LIMIT_BYTES = 1_048_576
LOG_FILE_MAX_LIMIT_BYTES = 1_073_741_824
LOG_BACKUP_COUNT = 5

_LOG_LEVELS: dict[str, int] = {
    "critical": logging.CRITICAL,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
    "trace": TRACE,
}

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


def resolve_level(level: int | str) -> int:
    """把级别名（大小写不敏感）解析为数值；``trace`` 映射为 5。

    无法识别的值回落 INFO，避免配置错误导致进程无法记录任何日志。
    """
    if isinstance(level, bool):
        return logging.INFO
    if isinstance(level, int):
        return level
    if isinstance(level, str):
        return _LOG_LEVELS.get(level.strip().lower(), logging.INFO)
    return logging.INFO


def _env_max_bytes() -> int:
    raw = os.environ.get("LOG_FILE_MAX_BYTES")
    if raw is None or raw.strip() == "":
        return DEFAULT_LOG_FILE_MAX_BYTES
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_LOG_FILE_MAX_BYTES
    if not LOG_FILE_MIN_LIMIT_BYTES <= value <= LOG_FILE_MAX_LIMIT_BYTES:
        return DEFAULT_LOG_FILE_MAX_BYTES
    return value


def configure_logging(
    level: int | str | None = None,
    log_file: str | Path | None = None,
    max_bytes: int | None = None,
    backup_count: int = LOG_BACKUP_COUNT,
) -> logging.Logger:
    """配置根 logger（幂等）。

    * 级别来自 ``LOG_LEVEL``（缺省 info），支持 6 个级别名与数值；
    * ``LOG_FILE`` 非空时写入该文件（UTF-8、按大小轮转、保留 ``backup_count``
      个备份），并自动创建父目录；否则保持 stderr 行为，避免测试/普通 uvicorn
      在仓库中写入日志文件；
    * ``LOG_FILE_MAX_BYTES`` 缺省 :data:`DEFAULT_LOG_FILE_MAX_BYTES`。
    """
    if level is None:
        level = os.environ.get("LOG_LEVEL", "info")
    profile = resolve_level(level)

    if log_file is None:
        log_file = os.environ.get("LOG_FILE", "").strip() or None
    if max_bytes is None:
        max_bytes = _env_max_bytes()

    formatter = RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    if log_file is None:
        handler: logging.Handler = logging.StreamHandler()
    else:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
    handler.setFormatter(formatter)

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
        existing.close()
    root.addHandler(handler)
    root.setLevel(profile)
    # uvicorn 的默认 handler 也要覆盖，避免绕过脱敏
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "app"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
        logger.setLevel(profile)
    return logging.getLogger("app")


def get_logger(name: str = "app") -> logging.Logger:
    return logging.getLogger(name)
