"""本地 JWT payload 解析（无验签、无网络、无日志）。

只用于从候选 access token 中取 ``sub`` 作为去重依据（best-effort 提示，不是可信身份）：

* **候选对象不接受 ``jwt_sub`` 输入**；本模块是 ``sub`` 的唯一来源；
* 长度上限 8192 字符，超长直接返回 None；
* 必须恰好 3 段；payload 段按 base64url（可无 padding）解码后必须是 JSON object；
* 只返回非空字符串 ``sub``，不返回/记录其它 claims；
* **绝不验证签名**（签名真伪由未来上游请求决定），也绝不记录 token。
"""

from __future__ import annotations

import base64
import binascii
import json

__all__ = [
    "MAX_TOKEN_LENGTH",
    "extract_jwt_client_id",
    "extract_jwt_exp",
    "extract_jwt_sub",
]

MAX_TOKEN_LENGTH = 8192


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    # validate=True：拒绝非 base64url 字符，不静默丢弃
    return base64.b64decode(
        segment + padding, altchars=b"-_", validate=True
    )


def _payload(token: object) -> dict | None:
    if not isinstance(token, str) or not token:
        return None
    try:
        if len(token.encode("utf-8")) > MAX_TOKEN_LENGTH:
            return None
    except UnicodeEncodeError:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload_segment = parts[1]
    if not payload_segment:
        return None
    try:
        raw = _b64url_decode(payload_segment)
        payload = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def extract_jwt_sub(token: object) -> str | None:
    """返回非空 ``sub``，任何解析异常/缺失/超长都返回 None。"""
    payload = _payload(token)
    if payload is None:
        return None
    sub = payload.get("sub")
    if not isinstance(sub, str):
        return None
    if not sub.strip():
        return None
    return sub


def extract_jwt_client_id(token: object) -> str:
    """返回 JWT ``client_id``（用于 refresh token 兑换）；无法解析返回空串。"""
    payload = _payload(token)
    if payload is None:
        return ""
    value = payload.get("client_id")
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text if 0 < len(text) <= 128 else ""


def extract_jwt_exp(token: object) -> int:
    """返回 JWT ``exp``（Unix 秒）；无法解析/非正整数返回 0。"""
    payload = _payload(token)
    if payload is None:
        return 0
    value = payload.get("exp")
    if type(value) is not int or value <= 0:
        return 0
    return value
