"""版本化 PBKDF2-HMAC-SHA256 密码 verifier（仅标准库）。

定格：
* 算法 ``pbkdf2_sha256``、版本 ``v1``、默认 **600000** 迭代、16 字节随机 salt、
  32 字节 derived key；
* 编码严格自描述：``pbkdf2_sha256$v1$<iterations>$<salt hex>$<derived key hex>``；
* 比较使用 :func:`hmac.compare_digest`；
* 生产默认迭代数固定为 :data:`DEFAULT_ITERATIONS`，不读取环境变量；
  只有测试可显式注入低迭代值，生产服务始终使用默认值；
* 公共 ``repr`` 与异常绝不包含密码、salt、digest 或 verifier。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from app.admin.models import AdminPasswordPolicyError, require_password

__all__ = [
    "ALGORITHM",
    "DEFAULT_ITERATIONS",
    "DERIVED_KEY_BYTES",
    "MAX_ITERATIONS",
    "MIN_ITERATIONS",
    "SALT_BYTES",
    "VERSION",
    "PasswordHasher",
]

ALGORITHM = "pbkdf2_sha256"
VERSION = "v1"
DEFAULT_ITERATIONS = 600_000
SALT_BYTES = 16
DERIVED_KEY_BYTES = 32

# 验证时接受的迭代数范围（防止恶意编码造成 CPU 拒绝服务）。
MIN_ITERATIONS = 1
MAX_ITERATIONS = 10_000_000

_ENCODING_RE = re.compile(
    rf"^{ALGORITHM}\${VERSION}\$"
    r"(?P<iterations>[1-9][0-9]{0,7})\$"
    r"(?P<salt>[0-9a-f]{32})\$"
    r"(?P<derived>[0-9a-f]{64})$"
)


def _existing_password_text(value: object) -> str | None:
    """已有密码/初始密码只校验形态；新密码策略由 ``hash`` 单独执行。"""
    if not isinstance(value, str) or not value:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    try:
        if len(value.encode("utf-8")) > 256:
            return None
    except UnicodeEncodeError:
        return None
    return value


class PasswordHasher:
    """PBKDF2 verifier 生成/验证器。

    ``iterations`` 仅用于测试注入；生产代码只使用无参构造（固定 600000）。
    """

    def __init__(self, *, iterations: int = DEFAULT_ITERATIONS) -> None:
        if type(iterations) is not int or not (
            MIN_ITERATIONS <= iterations <= MAX_ITERATIONS
        ):
            raise ValueError("PBKDF2 迭代数非法")
        self._iterations = iterations

    @property
    def iterations(self) -> int:
        return self._iterations

    def __repr__(self) -> str:
        return f"PasswordHasher(iterations={self._iterations})"

    def hash(self, password: object) -> str:
        """校验新密码边界并生成版本化 verifier；异常不回显密码。"""
        return self._hash(require_password(password))

    def hash_initial(self, password: object) -> str:
        """为初始密码生成 verifier；初始密码不受新密码最小长度限制。"""
        text = _existing_password_text(password)
        if text is None:
            raise AdminPasswordPolicyError("初始密码不符合策略")
        return self._hash(text)

    def _hash(self, text: str) -> str:
        salt = secrets.token_bytes(SALT_BYTES)
        derived = hashlib.pbkdf2_hmac(
            "sha256",
            text.encode("utf-8"),
            salt,
            self._iterations,
            dklen=DERIVED_KEY_BYTES,
        )
        return (
            f"{ALGORITHM}${VERSION}${self._iterations}$"
            f"{salt.hex()}${derived.hex()}"
        )

    def verify(self, password: object, encoded: object) -> bool:
        """恒时验证；非法编码/非法密码只返回 False，不抛异常、不回显值。"""
        if not isinstance(password, str) or not isinstance(encoded, str):
            return False
        match = _ENCODING_RE.fullmatch(encoded)
        if match is None:
            return False
        iterations = int(match.group("iterations"))
        if not (MIN_ITERATIONS <= iterations <= MAX_ITERATIONS):
            return False
        try:
            text = _existing_password_text(password)
            salt = bytes.fromhex(match.group("salt"))
            expected = bytes.fromhex(match.group("derived"))
        except ValueError:
            return False
        if text is None:
            return False
        if len(salt) != SALT_BYTES or len(expected) != DERIVED_KEY_BYTES:
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256",
            text.encode("utf-8"),
            salt,
            iterations,
            dklen=DERIVED_KEY_BYTES,
        )
        return hmac.compare_digest(candidate, expected)
