from __future__ import annotations

import unittest

from tests.support import HAS_CRYPTOGRAPHY

if HAS_CRYPTOGRAPHY:
    from app.security.aead import (
        NONCE_BYTES,
        AEADError,
        EncryptedField,
        FieldCipher,
        build_aad,
    )


@unittest.skipUnless(HAS_CRYPTOGRAPHY, "本机未安装 cryptography（禁止联网安装）")
class AeadTests(unittest.TestCase):
    KEY = bytes(range(32))
    KEY_VERSION = 3

    def setUp(self) -> None:
        self.cipher = FieldCipher(self.KEY, key_version=self.KEY_VERSION)

    def test_round_trip_text(self) -> None:
        envelope = self.cipher.encrypt(
            "fake-token-value", field="access_token", record_type="account", record_id="acc-1"
        )
        self.assertEqual(envelope.key_version, self.KEY_VERSION)
        self.assertEqual(len(envelope.nonce), NONCE_BYTES)
        self.assertNotIn(b"fake-token-value", envelope.ciphertext)
        self.assertEqual(
            self.cipher.decrypt_text(
                envelope, field="access_token", record_type="account", record_id="acc-1"
            ),
            "fake-token-value",
        )

    def test_round_trip_bytes_and_empty(self) -> None:
        for payload in (b"\x00\x01\x02", b"", b"x" * 1024):
            envelope = self.cipher.encrypt(
                payload, field="blob", record_type="image", record_id="img-1"
            )
            self.assertEqual(
                self.cipher.decrypt(
                    envelope, field="blob", record_type="image", record_id="img-1"
                ),
                payload,
            )

    def test_nonce_is_random_per_encryption(self) -> None:
        a = self.cipher.encrypt("x", field="f", record_type="r", record_id="1")
        b = self.cipher.encrypt("x", field="f", record_type="r", record_id="1")
        self.assertNotEqual(a.nonce, b.nonce)
        self.assertNotEqual(a.ciphertext, b.ciphertext)

    def test_aad_binds_field_type_id_and_version(self) -> None:
        envelope = self.cipher.encrypt(
            "f", field="access_token", record_type="account", record_id="acc-1"
        )
        for kwargs in (
            {"field": "refresh_token", "record_type": "account", "record_id": "acc-1"},
            {"field": "access_token", "record_type": "image", "record_id": "acc-1"},
            {"field": "access_token", "record_type": "account", "record_id": "acc-2"},
        ):
            with self.assertRaises(AEADError):
                self.cipher.decrypt(envelope, **kwargs)

    def test_key_version_mismatch_rejected(self) -> None:
        envelope = self.cipher.encrypt("v", field="f", record_type="r", record_id="1")
        other = FieldCipher(self.KEY, key_version=self.KEY_VERSION + 1)
        with self.assertRaises(AEADError):
            other.decrypt(envelope, field="f", record_type="r", record_id="1")

    def test_wrong_key_rejected(self) -> None:
        envelope = self.cipher.encrypt("v", field="f", record_type="r", record_id="1")
        other = FieldCipher(bytes(32), key_version=self.KEY_VERSION)
        with self.assertRaises(AEADError):
            other.decrypt(envelope, field="f", record_type="r", record_id="1")

    def test_invalid_key_sizes(self) -> None:
        for key in (b"", b"\x00" * 16, b"\x00" * 31, b"\x00" * 33):
            with self.assertRaises(AEADError):
                FieldCipher(key)

    def test_aad_encoding_is_unambiguous(self) -> None:
        # 长度前缀保证 “a”+“bc” 与 “ab”+“c” 不会产生相同 AAD
        self.assertNotEqual(build_aad("a", "bc", "d", 1), build_aad("ab", "c", "d", 1))
        self.assertNotEqual(build_aad("a", "b", "cd", 1), build_aad("a", "bc", "d", 1))
        with self.assertRaises(AEADError):
            build_aad("", "b", "c", 1)
        with self.assertRaises(AEADError):
            build_aad("a", "b", "c", 0)

    def test_envelope_serialisation_round_trip(self) -> None:
        envelope = self.cipher.encrypt("v", field="f", record_type="r", record_id="1")
        restored = EncryptedField.from_dict(envelope.to_dict())
        self.assertEqual(restored, envelope)
        self.assertEqual(
            self.cipher.decrypt_text(restored, field="f", record_type="r", record_id="1"), "v"
        )

    def test_from_dict_rejects_non_int_key_version(self) -> None:
        payload = self.cipher.encrypt(
            "v", field="f", record_type="r", record_id="1"
        ).to_dict()
        # bool 是 int 子类；str/float 可能被 int() 静默截断，必须一律拒绝
        for bad in (True, False, "1", "1.9", 1.0, 1.9, None):
            data = dict(payload)
            data["key_version"] = bad
            with self.subTest(bad=bad):
                with self.assertRaises(AEADError):
                    EncryptedField.from_dict(data)

    def test_from_dict_rejects_non_string_nonce_and_ciphertext(self) -> None:
        payload = self.cipher.encrypt(
            "v", field="f", record_type="r", record_id="1"
        ).to_dict()
        for key in ("nonce", "ciphertext"):
            data = dict(payload)
            data[key] = b"AAAA"
            with self.subTest(key=key):
                with self.assertRaises(AEADError):
                    EncryptedField.from_dict(data)

    def test_key_version_bool_rejected_everywhere(self) -> None:
        with self.assertRaises(AEADError):
            build_aad("f", "r", "1", True)
        with self.assertRaises(AEADError):
            EncryptedField(key_version=True, nonce=b"\x00" * NONCE_BYTES, ciphertext=b"\x01" * 32)
        with self.assertRaises(AEADError):
            FieldCipher(self.KEY, key_version=True)

    def test_envelope_rejects_bad_nonce(self) -> None:
        with self.assertRaises(AEADError):
            EncryptedField(key_version=1, nonce=b"\x00" * 8, ciphertext=b"\x00" * 32)

    def test_envelope_rejects_str_nonce_and_ciphertext(self) -> None:
        # 字符串即使长度合格也必须拒绝（防止只因长度通过）
        with self.assertRaises(AEADError):
            EncryptedField(key_version=1, nonce="A" * NONCE_BYTES, ciphertext=b"\x00" * 32)  # type: ignore[arg-type]
        with self.assertRaises(AEADError):
            EncryptedField(key_version=1, nonce=b"\x00" * NONCE_BYTES, ciphertext="0" * 32)  # type: ignore[arg-type]

    def test_envelope_normalises_bytearray_to_bytes(self) -> None:
        envelope = EncryptedField(
            key_version=1,
            nonce=bytearray(b"\x00" * NONCE_BYTES),
            ciphertext=bytearray(b"\x01" * 32),
        )
        self.assertIsInstance(envelope.nonce, bytes)
        self.assertIsInstance(envelope.ciphertext, bytes)

    def test_error_messages_do_not_contain_plaintext(self) -> None:
        envelope = self.cipher.encrypt(
            "top-secret-fake", field="access_token", record_type="account", record_id="acc-1"
        )
        with self.assertRaises(AEADError) as ctx:
            self.cipher.decrypt(envelope, field="other", record_type="account", record_id="acc-1")
        self.assertNotIn("top-secret-fake", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
