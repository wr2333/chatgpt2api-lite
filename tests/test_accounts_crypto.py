"""字段加密：sealed_digest 域隔离 + 真实 AES-256-GCM 账号集成。"""

from __future__ import annotations

import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path

from app.accounts import repository
from app.accounts.models import SecretAccessError
from app.accounts.service import AccountService
from app.security.aead import AEADError, FieldCipher
from tests.support import HAS_CRYPTOGRAPHY
from tests.test_accounts_support import (
    FAKE_ACCESS_TOKEN,
    FAKE_EMAIL,
    FAKE_ID_TOKEN,
    FAKE_PASSWORD,
    FAKE_REFRESH_TOKEN,
    candidate,
    make_cipher,
    open_migrated_db,
)


class SealedDigestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cipher = FieldCipher(bytes(range(32)), key_version=7)

    def test_same_input_is_stable_and_hex(self) -> None:
        first = self.cipher.sealed_digest("user@example.test", "account.email")
        second = self.cipher.sealed_digest("user@example.test", "account.email")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)
        self.assertEqual(first, first.lower())
        int(first, 16)

    def test_different_domain_or_value_changes_digest(self) -> None:
        base = self.cipher.sealed_digest("user@example.test", "account.email")
        self.assertNotEqual(base, self.cipher.sealed_digest("user@example.test", "account.other"))
        self.assertNotEqual(base, self.cipher.sealed_digest("other@example.test", "account.email"))
        other_key = FieldCipher(bytes(range(1, 33)), key_version=7)
        self.assertNotEqual(base, other_key.sealed_digest("user@example.test", "account.email"))

    def test_is_not_a_bare_sha256(self) -> None:
        value, label = "user@example.test", "account.email"
        digest = self.cipher.sealed_digest(value, label)
        self.assertNotEqual(digest, hashlib.sha256(value.encode()).hexdigest())
        self.assertNotEqual(digest, hashlib.sha256((label + value).encode()).hexdigest())
        self.assertNotEqual(digest, hashlib.sha256((value + label).encode()).hexdigest())

    def test_is_not_direct_hmac_with_master_key(self) -> None:
        master = bytes(range(32))
        value = "user@example.test"
        digest = self.cipher.sealed_digest(value, "account.email")
        self.assertNotEqual(
            digest, hmac.new(master, value.encode(), hashlib.sha256).hexdigest()
        )
        # 即使是“主密钥 + label/value 直接拼接”也不是本实现的摘要
        self.assertNotEqual(
            digest,
            hmac.new(
                master,
                b"account.email" + value.encode(),
                hashlib.sha256,
            ).hexdigest(),
        )

    def test_rejects_empty_inputs(self) -> None:
        for value, label in (("", "account.email"), ("x", ""), (None, "l"), ("v", None)):
            with self.subTest(value=value, label=label):
                with self.assertRaises(AEADError):
                    self.cipher.sealed_digest(value, label)  # type: ignore[arg-type]

    def test_master_key_is_not_exposed(self) -> None:
        self.assertFalse(hasattr(self.cipher, "key"))
        self.assertNotIn(self.cipher._key.hex(), repr(self.cipher))


class ServiceCryptoIntegrationMixin:
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = open_migrated_db(Path(self._tmp.name) / "db")
        self.addCleanup(self.conn.close)
        self.cipher = make_cipher()
        self.service = AccountService(self.conn, self.cipher)


@unittest.skipUnless(HAS_CRYPTOGRAPHY, "本机未安装 cryptography（禁止联网安装）")
class AeadAccountIntegrationTests(ServiceCryptoIntegrationMixin, unittest.TestCase):
    def _create(self, **overrides):
        return self.service.create_account(
            candidate(
                access_token=FAKE_ACCESS_TOKEN,
                refresh_token=FAKE_REFRESH_TOKEN,
                id_token=FAKE_ID_TOKEN,
                email=FAKE_EMAIL,
                password=FAKE_PASSWORD,
                **overrides,
            )
        )

    def test_real_aes_gcm_round_trip_and_no_plaintext_in_db(self) -> None:
        view = self._create()
        self.assertEqual(
            self.service.read_temporary_credentials(view.id),
            {
                "access_token": FAKE_ACCESS_TOKEN,
                "refresh_token": FAKE_REFRESH_TOKEN,
                "id_token": FAKE_ID_TOKEN,
                "email": FAKE_EMAIL,
                "password": FAKE_PASSWORD,
            },
        )
        plaintexts = (
            FAKE_ACCESS_TOKEN,
            FAKE_REFRESH_TOKEN,
            FAKE_ID_TOKEN,
            FAKE_EMAIL,
            FAKE_PASSWORD,
        )
        rows = self.conn.execute("SELECT nonce, ciphertext FROM account_secrets").fetchall()
        self.assertEqual(len(rows), 5)
        for row in rows:
            blob = bytes(row["nonce"]) + bytes(row["ciphertext"])
            for text in plaintexts:
                self.assertNotIn(text.encode(), blob)

        account_dump = repr(self.conn.execute("SELECT * FROM accounts").fetchall())
        audit_dump = repr(self.conn.execute("SELECT * FROM audit_log").fetchall())
        for text in plaintexts:
            self.assertNotIn(text, account_dump)
            self.assertNotIn(text, audit_dump)

    def test_credentials_are_aad_bound_to_account_and_field(self) -> None:
        first = self._create()
        second = self.service.create_account(
            candidate(
                access_token="fake-second-token-0123456789abcdef",
            )
        )
        envelope = repository.read_secret(self.conn, first.id, "access_token")
        assert envelope is not None

        repository.upsert_secret(
            self.conn,
            account_id=second.id,
            field="access_token",
            envelope=envelope,
            updated_at="2025-01-01T00:00:00.000000Z",
        )
        with self.assertRaises(SecretAccessError):
            self.service.read_temporary_credentials(second.id, fields=["access_token"])

        repository.upsert_secret(
            self.conn,
            account_id=first.id,
            field="refresh_token",
            envelope=envelope,
            updated_at="2025-01-01T00:00:00.000000Z",
        )
        with self.assertRaises(SecretAccessError):
            self.service.read_temporary_credentials(first.id, fields=["refresh_token"])

    def test_key_version_is_written_and_old_version_cannot_be_read_by_new_cipher(self) -> None:
        view = self._create()
        rows = self.conn.execute("SELECT DISTINCT key_version FROM account_secrets").fetchall()
        self.assertEqual([row[0] for row in rows], [self.cipher.key_version])

        rotated = FieldCipher(bytes(range(1, 33)), key_version=self.cipher.key_version + 1)
        rotated_service = AccountService(self.conn, rotated)
        with self.assertRaises(SecretAccessError):
            rotated_service.read_temporary_credentials(view.id, fields=["access_token"])

        rotated_service.update_credentials(view.id, access_token="fake-rotated-token")
        self.assertEqual(
            rotated_service.read_temporary_credentials(view.id, fields=["access_token"]),
            {"access_token": "fake-rotated-token"},
        )
        version = self.conn.execute(
            "SELECT key_version FROM account_secrets WHERE account_id = ? AND field = 'access_token'",
            (view.id,),
        ).fetchone()[0]
        self.assertEqual(version, rotated.key_version)


if __name__ == "__main__":
    unittest.main()
