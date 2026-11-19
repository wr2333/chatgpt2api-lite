"""RFC 6238 TOTP 生成（HMAC-SHA1、6 位、30 秒）。

纯函数模块：不联网、不记日志、不保存 secret；调用方负责传入已解密的
Base32 secret，并自行丢弃返回值。时间戳可注入，便于测试固定向量。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import time

__all__ = [
    "DEFAULT_DIGITS",
    "DEFAULT_PERIOD",
    "generate_totp",
]

DEFAULT_DIGITS = 6
DEFAULT_PERIOD = 30

_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


def _decode_secret(secret: object) -> bytes:
    """严格解码 Base32 secret；错误消息不含原文。"""
    if not isinstance(secret, str) or not secret.strip():
        raise ValueError("totp secret 必须是非空 Base32 字符串")
    text = "".join(secret.split()).replace("-", "").upper().rstrip("=")
    if not text or any(ch not in _ALPHABET for ch in text):
        raise ValueError("totp secret 必须是合法 Base32")
    padded = text + "=" * (-len(text) % 8)
    try:
        return base64.b32decode(padded, casefold=False)
    except (binascii.Error, ValueError):
        raise ValueError("totp secret 必须是合法 Base32") from None


def generate_totp(secret: str, timestamp: int | float | None = None) -> str:
    """按 RFC 6238 生成 6 位动态码；``timestamp`` 为 Unix 秒（默认当前时间）。"""
    key = _decode_secret(secret)
    moment = time.time() if timestamp is None else timestamp
    if isinstance(moment, bool) or not isinstance(moment, (int, float)):
        raise ValueError("timestamp 必须是 Unix 秒")
    if moment < 0:
        raise ValueError("timestamp 不能为负")
    counter = int(moment) // DEFAULT_PERIOD
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    truncated = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(truncated % (10**DEFAULT_DIGITS)).zfill(DEFAULT_DIGITS)
