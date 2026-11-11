"""人工粘贴输入解析（完整 callback URL 或 raw code；无网络）。

严格规则：
* 总输入 ≤4096 字节；
* 完整 callback 必须 https，且 scheme/host/port/path 与配置的
  ``redirect_uri`` **严格一致**；拒绝 fragment/userinfo；
* query 只允许各出现一次的 ``code``/``state``；出现 ``error`` → 固定
  ``provider_error``；重复或未知参数 → 固定错误；
* raw code 只做长度/字符集校验，**不能**提供 state 校验；
* 任何错误都不回显原始 URL/code/state。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from app.oauth.models import (
    INVALID_CALLBACK,
    INVALID_INPUT,
    MAX_PASTED_INPUT_BYTES,
    OAuthError,
    PROVIDER_ERROR,
    DUPLICATE_PARAMETER,
    REDIRECT_MISMATCH,
)

__all__ = ["ParsedPastedInput", "parse_pasted_input"]

MAX_CODE_LENGTH = 2_048
MAX_STATE_LENGTH = 512
_ALLOWED_QUERY_KEYS = frozenset({"code", "state"})


@dataclass(frozen=True, slots=True)
class ParsedPastedInput:
    """解析结果。code/state ``repr`` 隐藏，且本阶段绝不持久化。"""

    kind: str
    code: str = field(repr=False)
    state: str | None = field(default=None, repr=False)
    provider_error: bool = False

    def __repr__(self) -> str:
        return (
            f"ParsedPastedInput(kind={self.kind!r}, "
            f"state_verified={'callback' if self.kind == 'callback' else 'raw_code'}, "
            "code=<hidden>, state=<hidden>)"
        )


def _has_control_or_space(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_input_text(value: object) -> str:
    if not isinstance(value, str):
        raise OAuthError(INVALID_INPUT)
    if len(value.encode("utf-8")) > MAX_PASTED_INPUT_BYTES:
        raise OAuthError(INVALID_INPUT)
    if not value.strip() or _has_control_or_space(value.strip()):
        raise OAuthError(INVALID_INPUT)
    return value.strip()


def _port_of(parts) -> int | None:
    try:
        return parts.port
    except ValueError:
        raise OAuthError(INVALID_CALLBACK) from None


def _same_redirect_target(parts, redirect_parts) -> bool:
    return (
        parts.scheme.lower() == redirect_parts.scheme.lower()
        and (parts.hostname or "").lower() == (redirect_parts.hostname or "").lower()
        and _port_of(parts) == _port_of(redirect_parts)
        and parts.path == redirect_parts.path
    )


def _split_callback_url(text: str):
    """解析 URL；畸形 IPv6 等 ValueError 统一转为固定安全码，不回显原文。"""
    try:
        return urlsplit(text)
    except ValueError:
        raise OAuthError(INVALID_CALLBACK) from None


def _parse_callback(text: str, redirect_uri: str) -> ParsedPastedInput:
    parts = _split_callback_url(text)
    if parts.scheme.lower() != "https":
        raise OAuthError(INVALID_CALLBACK)
    if parts.fragment:
        raise OAuthError(INVALID_CALLBACK)
    if parts.username or parts.password:
        raise OAuthError(INVALID_CALLBACK)
    if not parts.hostname:
        raise OAuthError(INVALID_CALLBACK)

    reference = _split_callback_url(redirect_uri)
    if reference.scheme.lower() != "https" or not reference.hostname:
        raise OAuthError(INVALID_CALLBACK)
    if not _same_redirect_target(parts, reference):
        raise OAuthError(REDIRECT_MISMATCH)

    if not parts.query:
        raise OAuthError(INVALID_CALLBACK)

    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for chunk in parts.query.split("&"):
        if not chunk or "=" not in chunk:
            raise OAuthError(INVALID_CALLBACK)
        raw_key, _, raw_value = chunk.partition("=")
        key = unquote(raw_key)
        value = unquote(raw_value)
        if key in seen:
            raise OAuthError(DUPLICATE_PARAMETER)
        seen.add(key)
        pairs.append((key, value))

    if "error" in seen:
        # 只暴露固定 provider_error，绝不回显 error/error_description 内容。
        raise OAuthError(PROVIDER_ERROR)
    if not seen <= _ALLOWED_QUERY_KEYS:
        raise OAuthError(INVALID_CALLBACK)
    values = dict(pairs)
    code = values.get("code")
    state = values.get("state")
    if not code or not state:
        raise OAuthError(INVALID_CALLBACK)
    if len(code.encode("utf-8")) > MAX_CODE_LENGTH or _has_control_or_space(code):
        raise OAuthError(INVALID_CALLBACK)
    if len(state.encode("utf-8")) > MAX_STATE_LENGTH or _has_control_or_space(state):
        raise OAuthError(INVALID_CALLBACK)
    return ParsedPastedInput(kind="callback", code=code, state=state)


def _parse_raw_code(text: str) -> ParsedPastedInput:
    if len(text.encode("utf-8")) > MAX_CODE_LENGTH:
        raise OAuthError(INVALID_INPUT)
    if _has_control_or_space(text):
        raise OAuthError(INVALID_INPUT)
    if any(marker in text for marker in ("#", "?", "&", "://")):
        raise OAuthError(INVALID_INPUT)
    return ParsedPastedInput(kind="raw_code", code=text)


def parse_pasted_input(text: object, redirect_uri: str) -> ParsedPastedInput:
    """解析人工粘贴内容；所有失败均为固定安全码。"""
    value = _validate_input_text(text)
    # 看起来像 URL/回调片段时按 callback 规则严格校验；否则才当作 raw code。
    looks_like_callback = (
        "://" in value
        or value.startswith(("/", "?"))
        or "?" in value
        or value.lower().startswith(("http:", "https:"))
    )
    if looks_like_callback:
        return _parse_callback(value, redirect_uri)
    return _parse_raw_code(value)
