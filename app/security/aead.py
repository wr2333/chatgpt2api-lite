"""字段级 AEAD（定格：AES-256-GCM）。

* 密钥：32 字节，来自密钥卷 ``field-encryption.key``，不落库、不进日志；
* nonce：每次加密 12 字节随机，随密文一起保存；
* 密文封装：``key_version`` + ``nonce`` + ``ciphertext``（GCM tag 追加在密文尾部）；
* AAD 固定绑定 ``field`` / ``record_type`` / ``record_id`` / ``key_version``，
  因此移动密文到别的字段或记录必然解密失败；
* 本模块不记录明文、密文或密钥，任何日志由调用方用脱敏 logger 输出。
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from typing import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.security import keys as key_files

__all__ = [
    "AAD_PREFIX",
    "AEADError",
    "EncryptedField",
    "FieldCipher",
    "KEY_BYTES",
    "NONCE_BYTES",
    "build_aad",
]

KEY_BYTES = 32
NONCE_BYTES = 12
AAD_PREFIX = b"chatgpt2api-lite/aead/v1"


class AEADError(RuntimeError):
    """解密/参数错误。消息不含明文、密文片段或密钥字节。"""


def _require_text(value: str, name: str) -> bytes:
    if not isinstance(value, str) or value == "":
        raise AEADError(f"AAD 字段 {name} 必须是非空字符串")
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError:
        raise AEADError(f"AAD 字段 {name} 编码非法") from None


def _require_bytes(value: object, name: str) -> bytes:
    """只接受 bytes/bytearray，并规范为 bytes（frozen dataclass 内部用）。"""
    if not isinstance(value, (bytes, bytearray)):
        raise AEADError(f"{name} 必须是 bytes/bytearray")
    return bytes(value)


def _require_key_version(value: object) -> int:
    """只接受真正的 int（显式排除 bool/str/float），且必须为正。"""
    if type(value) is not int or value < 1:
        raise AEADError("key_version 必须是正整数（不接受 bool/字符串/浮点）")
    return value


def build_aad(field: str, record_type: str, record_id: str, key_version: int) -> bytes:
    """长度前缀拼接，避免不同字段组合产生相同 AAD。"""
    version = _require_key_version(key_version)
    parts = (
        _require_text(field, "field"),
        _require_text(record_type, "record_type"),
        _require_text(record_id, "record_id"),
        str(version).encode("ascii"),
    )
    return b"".join(
        len(part).to_bytes(4, "big") + part for part in (AAD_PREFIX, *parts)
    )


@dataclass(frozen=True, slots=True)
class EncryptedField:
    """可入库的密文封装（非敏感：无明文、无密钥）。"""

    key_version: int
    nonce: bytes
    ciphertext: bytes

    def __post_init__(self) -> None:
        version = _require_key_version(self.key_version)
        object.__setattr__(self, "key_version", version)
        nonce = _require_bytes(self.nonce, "nonce")
        ciphertext = _require_bytes(self.ciphertext, "ciphertext")
        # frozen dataclass：在 __post_init__ 内用 object.__setattr__ 规范类型
        object.__setattr__(self, "nonce", nonce)
        object.__setattr__(self, "ciphertext", ciphertext)
        if len(nonce) != NONCE_BYTES:
            raise AEADError(f"nonce 必须是 {NONCE_BYTES} 字节")
        if not ciphertext or len(ciphertext) < 16:
            raise AEADError("ciphertext 长度非法")

    def to_dict(self) -> dict[str, object]:
        return {
            "key_version": self.key_version,
            "nonce": base64.b64encode(self.nonce).decode("ascii"),
            "ciphertext": base64.b64encode(self.ciphertext).decode("ascii"),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "EncryptedField":
        try:
            version = data["key_version"]
            raw_nonce = data["nonce"]
            raw_ciphertext = data["ciphertext"]
        except (KeyError, TypeError):
            raise AEADError("密文封装字段缺失或格式非法") from None
        # 不做 int() 截断：bool/str/float（含 1.9）一律拒绝
        version = _require_key_version(version)
        if not isinstance(raw_nonce, str) or not isinstance(raw_ciphertext, str):
            raise AEADError("密文封装 nonce/ciphertext 必须是字符串")
        try:
            nonce = base64.b64decode(raw_nonce, validate=True)
            ciphertext = base64.b64decode(raw_ciphertext, validate=True)
        except (TypeError, ValueError):
            raise AEADError("密文封装字段缺失或格式非法") from None
        return cls(key_version=version, nonce=nonce, ciphertext=ciphertext)


class FieldCipher:
    """单密钥版本的字段级加解密器。"""

    def __init__(self, key: bytes, key_version: int = 1) -> None:
        if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_BYTES:
            raise AEADError(f"字段加密密钥必须是 {KEY_BYTES} 字节")
        self._key_version = _require_key_version(key_version)
        self._aead = AESGCM(bytes(key))

    @property
    def key_version(self) -> int:
        return self._key_version

    @classmethod
    def from_secrets_dir(
        cls,
        secrets_dir: str | os.PathLike[str],
        *,
        key_version: int = 1,
        allow_non_posix: bool = False,
        uid: int | None = None,
        gid: int | None = None,
    ) -> "FieldCipher":
        key = key_files.load_field_encryption_key(
            secrets_dir,
            allow_non_posix=allow_non_posix,
            uid=uid,
            gid=gid,
        )
        return cls(key, key_version=key_version)

    def encrypt(
        self,
        plaintext: str | bytes,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> EncryptedField:
        if isinstance(plaintext, str):
            raw = plaintext.encode("utf-8")
        elif isinstance(plaintext, (bytes, bytearray)):
            raw = bytes(plaintext)
        else:
            raise AEADError("plaintext 必须是 str 或 bytes")
        aad = build_aad(field, record_type, record_id, self._key_version)
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = self._aead.encrypt(nonce, raw, aad)
        return EncryptedField(
            key_version=self._key_version, nonce=nonce, ciphertext=ciphertext
        )

    def decrypt(
        self,
        envelope: EncryptedField,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> bytes:
        if not isinstance(envelope, EncryptedField):
            raise AEADError("envelope 必须是 EncryptedField")
        if envelope.key_version != self._key_version:
            raise AEADError("密文 key_version 与当前密钥不匹配")
        aad = build_aad(field, record_type, record_id, envelope.key_version)
        try:
            return self._aead.decrypt(envelope.nonce, envelope.ciphertext, aad)
        except InvalidTag:
            raise AEADError("密文校验失败（AAD 或密钥不匹配）") from None
        except ValueError:
            raise AEADError("密文格式非法") from None

    def decrypt_text(
        self,
        envelope: EncryptedField,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> str:
        try:
            return self.decrypt(
                envelope, field=field, record_type=record_type, record_id=record_id
            ).decode("utf-8")
        except UnicodeDecodeError:
            raise AEADError("明文不是合法 UTF-8") from None
