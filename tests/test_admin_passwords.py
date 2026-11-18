"""PBKDF2 密码 verifier：编码、默认迭代、边界、恒时验证与无泄漏。"""

from __future__ import annotations

import re
import unittest

from app.admin import passwords as pw
from app.admin.models import AdminPasswordPolicyError
from app.admin.passwords import PasswordHasher

ENCODING_RE = re.compile(
    r"^pbkdf2_sha256\$v1\$600000\$[0-9a-f]{32}\$[0-9a-f]{64}$"
)
PASSWORD = "correct-horse-battery-0123"


class PasswordHasherTests(unittest.TestCase):
    def test_default_iterations_are_fixed_600000(self) -> None:
        self.assertEqual(pw.DEFAULT_ITERATIONS, 600_000)
        self.assertEqual(PasswordHasher().iterations, 600_000)
        encoded = PasswordHasher().hash(PASSWORD)
        self.assertRegex(encoded, ENCODING_RE)
        self.assertIn("$600000$", encoded)

    def test_low_iterations_are_test_injectable_and_verify(self) -> None:
        hasher = PasswordHasher(iterations=32)
        encoded = hasher.hash(PASSWORD)
        self.assertIn("$32$", encoded)
        self.assertTrue(hasher.verify(PASSWORD, encoded))
        self.assertFalse(hasher.verify(PASSWORD + "x", encoded))

    def test_encoding_is_versioned_and_salt_is_random(self) -> None:
        hasher = PasswordHasher(iterations=32)
        first = hasher.hash(PASSWORD)
        second = hasher.hash(PASSWORD)
        self.assertNotEqual(first, second)
        parts = first.split("$")
        self.assertEqual(parts[0], "pbkdf2_sha256")
        self.assertEqual(parts[1], "v1")
        self.assertEqual(len(parts), 5)
        self.assertEqual(len(parts[3]), 32)  # 16 bytes salt hex
        self.assertEqual(len(parts[4]), 64)  # 32 bytes derived key hex

    def test_wrong_password_and_malformed_verifiers_fail_closed(self) -> None:
        hasher = PasswordHasher(iterations=16)
        encoded = hasher.hash(PASSWORD)
        self.assertFalse(hasher.verify("wrong-password-0123456", encoded))
        parts = encoded.split("$")
        short_salt = "$".join([parts[0], parts[1], parts[2], "a" * 30, parts[4]])
        short_key = "$".join([parts[0], parts[1], parts[2], parts[3], "b" * 62])
        malformed = (
            "",
            "plaintext",
            encoded.replace("pbkdf2_sha256", "pbkdf2_sha1"),
            encoded.replace("$v1$", "$v2$"),
            encoded.replace("$16$", "$0$"),
            encoded.replace("$16$", "$10000001$"),
            encoded[:-1],
            encoded + "0",
            short_salt,
            short_key,
            "pbkdf2_sha256$v1$16$" + "g" * 32 + "$" + "b" * 64,
            None,
            123,
        )
        for candidate in malformed:
            with self.subTest(candidate=candidate):
                self.assertFalse(hasher.verify(PASSWORD, candidate))
        self.assertFalse(hasher.verify(None, encoded))
        self.assertFalse(hasher.verify(123, encoded))

    def test_tampered_derived_key_fails(self) -> None:
        hasher = PasswordHasher(iterations=16)
        encoded = hasher.hash(PASSWORD)
        parts = encoded.split("$")
        parts[4] = ("0" if parts[4][0] != "0" else "1") + parts[4][1:]
        self.assertFalse(hasher.verify(PASSWORD, "$".join(parts)))

    def test_password_length_boundaries_in_utf8_bytes(self) -> None:
        hasher = PasswordHasher(iterations=8)
        for password in ("a" * 8, "a" * 32, "密" * 8, "密" * 10 + "a" * 2):
            with self.subTest(length=len(password.encode("utf-8"))):
                self.assertLessEqual(len(password.encode("utf-8")), 32)
                encoded = hasher.hash(password)
                self.assertTrue(hasher.verify(password, encoded))
        for password in ("a" * 7, "a" * 33, "密" * 2, "密" * 11):
            with self.subTest(length=len(password.encode("utf-8"))):
                with self.assertRaises(AdminPasswordPolicyError):
                    hasher.hash(password)
                self.assertFalse(hasher.verify(password, hasher.hash("a" * 12)))

    def test_control_characters_are_rejected(self) -> None:
        hasher = PasswordHasher(iterations=8)
        for password in (
            "valid-password-\x00-tail",
            "valid-password-\n-tail",
            "valid-password-\x1f-tail",
            "valid-password-\x7f-tail",
            "valid-password-\t-tail",
        ):
            with self.subTest(password=repr(password)):
                with self.assertRaises(AdminPasswordPolicyError):
                    hasher.hash(password)
                self.assertFalse(hasher.verify(password, hasher.hash("a" * 12)))

    def test_invalid_hasher_iterations_are_rejected(self) -> None:
        for value in (0, -1, 10_000_001, True, 1.5, "600000"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    PasswordHasher(iterations=value)  # type: ignore[arg-type]

    def test_hash_initial_accepts_short_initial_password(self) -> None:
        hasher = PasswordHasher(iterations=8)
        # 初始密码可为短口令；hash_initial 不受新密码 8 字节下限约束。
        for password in ("admin", "a", "initial-p"):
            with self.subTest(password=repr(password)):
                encoded = hasher.hash_initial(password)
                self.assertIn("$8$", encoded)
                self.assertTrue(hasher.verify(password, encoded))
                self.assertFalse(hasher.verify(password + "x", encoded))
                # 普通新密码仍要求 8..32 UTF-8 字节。
                if len(password.encode("utf-8")) < 8:
                    with self.assertRaises(AdminPasswordPolicyError):
                        hasher.hash(password)

    def test_hash_initial_rejects_empty_control_and_overlong_values(self) -> None:
        hasher = PasswordHasher(iterations=8)
        for password in (
            "",
            None,
            123,
            b"admin",
            "admin\x00",
            "admin\n",
            "admin\x1f",
            "admin\x7f",
            "a" * 257,
            "密" * 86,
        ):
            with self.subTest(password=repr(password)):
                with self.assertRaises(AdminPasswordPolicyError):
                    hasher.hash_initial(password)
        # 256 字节边界上的初始密码仍可接受。
        boundary = "a" * 256
        self.assertTrue(hasher.verify(boundary, hasher.hash_initial(boundary)))

    def test_repr_and_exceptions_never_contain_secrets(self) -> None:
        hasher = PasswordHasher(iterations=8)
        encoded = hasher.hash(PASSWORD)
        salt = encoded.split("$")[3]
        derived = encoded.split("$")[4]
        self.assertNotIn(PASSWORD, repr(hasher))
        self.assertNotIn(salt, repr(hasher))
        self.assertNotIn(derived, repr(hasher))
        self.assertNotIn(PASSWORD, str(AdminPasswordPolicyError()))
        with self.assertRaises(AdminPasswordPolicyError) as ctx:
            hasher.hash("short")
        message = str(ctx.exception)
        self.assertNotIn("short", message)
        self.assertNotIn(PASSWORD, message)


if __name__ == "__main__":
    unittest.main()
