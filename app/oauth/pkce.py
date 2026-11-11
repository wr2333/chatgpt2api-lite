"""PKCE（S256）与一次性 state 生成（无 HTTP/网络依赖）。

* verifier 使用 ``secrets`` 生成 URL-safe 随机串，长度 43–128；
* challenge = base64url(sha256(verifier))，不带 padding；
* state 使用独立 ``secrets`` 随机串，只在内存/授权 URL 中出现，绝不入库。
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets

__all__ = [
    "CHALLENGE_METHOD",
    "VERIFIER_MAX_LENGTH",
    "VERIFIER_MIN_LENGTH",
    "challenge_for",
    "generate_state",
    "generate_verifier",
    "is_valid_verifier",
]

CHALLENGE_METHOD = "S256"
VERIFIER_MIN_LENGTH = 43
VERIFIER_MAX_LENGTH = 128

_VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_STATE_BYTES = 32


def generate_verifier() -> str:
    """生成 64 字符 URL-safe verifier（落在 RFC 7636 允许范围内）。"""
    return secrets.token_urlsafe(48)


def generate_state() -> str:
    """生成高熵一次性 state（仅用于授权 URL 与本地 hash 比对）。"""
    return secrets.token_urlsafe(_STATE_BYTES)


def is_valid_verifier(value: object) -> bool:
    return isinstance(value, str) and _VERIFIER_RE.fullmatch(value) is not None


def challenge_for(verifier: str) -> str:
    if not is_valid_verifier(verifier):
        raise ValueError("PKCE verifier 不合法")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
