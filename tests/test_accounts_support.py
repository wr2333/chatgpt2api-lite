"""Phase 1 测试辅助：假数据、临时库、可选真实 AEAD 或本地假密码器。

只使用构造的假值；不读取、不引用任何真实凭据样本目录。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import unittest
from pathlib import Path

from app import db, migrate
from app.accounts import repository
from app.accounts.models import AccountCandidate, AccountStatus, SourceType
from app.security.aead import AEADError, EncryptedField, build_aad
from tests.support import HAS_CRYPTOGRAPHY


class FakeFieldCipher:
    """本机缺 cryptography 时的测试替身：真实 AAD 语义 + 可逆 XOR 密文。

    只用于验证 service/repository 的边界与「库中无明文」；
    真实 AES-256-GCM 往返在 tests/test_accounts_crypto.py 中单独覆盖。
    """

    def __init__(self, key_version: int = 1) -> None:
        self.key_version = key_version
        self._key = hashlib.sha256(f"fake-field-key-{key_version}".encode()).digest()

    def _material(self, aad: bytes, length: int) -> tuple[bytes, bytes]:
        seed = hmac.new(self._key, aad, hashlib.sha256).digest()
        out = bytearray()
        counter = 0
        while len(out) < 16 + length:
            out.extend(hashlib.sha256(seed + counter.to_bytes(4, "big")).digest())
            counter += 1
        return bytes(out[:16]), bytes(out[16 : 16 + length])

    def encrypt(
        self,
        plaintext: str | bytes,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> EncryptedField:
        raw = plaintext.encode("utf-8") if isinstance(plaintext, str) else bytes(plaintext)
        aad = build_aad(field, record_type, record_id, self.key_version)
        tag, keystream = self._material(aad, len(raw))
        body = bytes(a ^ b for a, b in zip(raw, keystream))
        return EncryptedField(
            key_version=self.key_version,
            nonce=os.urandom(12),
            ciphertext=tag + body,
        )

    def decrypt(
        self,
        envelope: EncryptedField,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> bytes:
        if envelope.key_version != self.key_version:
            raise AEADError("密文 key_version 与当前密钥不匹配")
        aad = build_aad(field, record_type, record_id, envelope.key_version)
        tag, keystream = self._material(aad, max(0, len(envelope.ciphertext) - 16))
        if not hmac.compare_digest(tag, envelope.ciphertext[:16]):
            raise AEADError("密文校验失败（AAD 或密钥不匹配）")
        body = envelope.ciphertext[16:]
        return bytes(a ^ b for a, b in zip(body, keystream))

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

    def sealed_digest(self, value: str, label: str) -> str:
        mac = hmac.new(self._key, digestmod=hashlib.sha256)
        for part in (b"fake-digest", label.encode("utf-8"), value.encode("utf-8")):
            mac.update(len(part).to_bytes(4, "big"))
            mac.update(part)
        return mac.hexdigest()


def make_cipher(key_version: int = 1):
    """有 cryptography 时用真实 FieldCipher，否则用测试替身。"""
    if HAS_CRYPTOGRAPHY:
        from app.security.aead import FieldCipher

        return FieldCipher(bytes(range(1, 33)), key_version=key_version)
    return FakeFieldCipher(key_version=key_version)


FAKE_ACCESS_TOKEN = "fake-access-token-0123456789abcdef"
FAKE_REFRESH_TOKEN = "fake-refresh-token-0123456789abcdef"
FAKE_ID_TOKEN = "fake-id-token-0123456789abcdef"
FAKE_EMAIL = "user@example.test"
FAKE_PASSWORD = "fake-password-0123456789abcdef"


def jwt_token(sub: str, *, signature: str = "fake-signature") -> str:
    """构造仅用于本地解析测试的假 JWT（不验签、不含真实凭据）。"""

    def segment(payload: object) -> str:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return f"{segment({'alg': 'none'})}.{segment({'sub': sub})}.{signature}"


def candidate(**overrides) -> AccountCandidate:
    values = {
        "source_type": SourceType.CPA,
        "access_token": FAKE_ACCESS_TOKEN,
    }
    values.update(overrides)
    return AccountCandidate(**values)


def open_migrated_db(directory: Path) -> sqlite3.Connection:
    directory.mkdir(parents=True, exist_ok=True)
    conn = db.connect(directory / "app.sqlite3")
    migrate.run_migrations(conn)
    return conn


def insert_account_row(conn: sqlite3.Connection, **overrides) -> str:
    values = {
        "id": "a" * 32,
        "account_id": None,
        "jwt_sub": None,
        "email_hash": None,
        "source_type": "cpa",
        "status": "active",
        "disabled": 0,
        "plan_type": None,
        "quota_snapshot": None,
        "quota_reset_at": None,
        "last_refresh_at": None,
        "consecutive_failures": 0,
        "created_at": "2025-01-01T00:00:00.000000Z",
        "updated_at": "2025-01-01T00:00:00.000000Z",
    }
    values.update(overrides)
    conn.execute(
        """
        INSERT INTO accounts (
            id, account_id, jwt_sub, email_hash, source_type, status, disabled,
            plan_type, quota_snapshot, quota_reset_at, last_refresh_at,
            consecutive_failures, created_at, updated_at
        ) VALUES (
            :id, :account_id, :jwt_sub, :email_hash, :source_type, :status, :disabled,
            :plan_type, :quota_snapshot, :quota_reset_at, :last_refresh_at,
            :consecutive_failures, :created_at, :updated_at
        )
        """,
        values,
    )
    return str(values["id"])


def insert_secret_row(conn: sqlite3.Connection, account_id: str, field: str = "access_token") -> None:
    conn.execute(
        "INSERT INTO account_secrets (account_id, field, key_version, nonce, ciphertext) "
        "VALUES (?, ?, 1, ?, ?)",
        (account_id, field, b"\x01" * 12, b"\x02" * 16),
    )


def audit_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM audit_log ORDER BY id"))


def audit_actions(conn: sqlite3.Connection) -> list[str]:
    return [str(row["action"]) for row in audit_rows(conn)]


def set_account_status(conn: sqlite3.Connection, account_id: str, status: AccountStatus) -> None:
    repository.update_status(
        conn,
        account_id=account_id,
        status=status,
        disabled=status is AccountStatus.DISABLED,
        updated_at="2025-01-01T00:00:00.000000Z",
    )


class TestSupportSelfCheck(unittest.TestCase):
    def test_cipher_factory_produces_aad_checked_round_trip(self) -> None:
        cipher = make_cipher()
        envelope = cipher.encrypt(
            "fake-value", field="access_token", record_type="account", record_id="b" * 32
        )
        self.assertNotIn(b"fake-value", envelope.ciphertext)
        self.assertEqual(
            cipher.decrypt_text(
                envelope, field="access_token", record_type="account", record_id="b" * 32
            ),
            "fake-value",
        )
        with self.assertRaises(AEADError):
            cipher.decrypt_text(
                envelope, field="refresh_token", record_type="account", record_id="b" * 32
            )


if __name__ == "__main__":
    unittest.main()
