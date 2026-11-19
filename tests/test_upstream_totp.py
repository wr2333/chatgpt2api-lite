"""RFC 6238 TOTP 生成器：固定向量、时间窗边界与严格 secret 校验。"""

from __future__ import annotations

import unittest

from app.upstream.totp import DEFAULT_DIGITS, DEFAULT_PERIOD, generate_totp

# RFC 6238 附录 B 的 SHA-1 密钥（ASCII "12345678901234567890"）的 Base32。
SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"

# RFC 向量按 6 位截断（标准 30 秒步长、SHA-1）。
RFC_VECTORS = (
    (59, "287082"),
    (1111111109, "081804"),
    (1111111111, "050471"),
    (1234567890, "005924"),
    (2000000000, "279037"),
    (20000000000, "353130"),
)


class TotpTests(unittest.TestCase):
    def test_fixed_constants(self) -> None:
        self.assertEqual(DEFAULT_DIGITS, 6)
        self.assertEqual(DEFAULT_PERIOD, 30)
        self.assertEqual(generate_totp(SECRET, 0), "755224")

    def test_rfc6238_vectors(self) -> None:
        for timestamp, expected in RFC_VECTORS:
            with self.subTest(timestamp=timestamp):
                self.assertEqual(generate_totp(SECRET, timestamp), expected)

    def test_codes_are_six_digits_and_zero_padded(self) -> None:
        for timestamp, _ in RFC_VECTORS:
            with self.subTest(timestamp=timestamp):
                code = generate_totp(SECRET, timestamp)
                self.assertEqual(len(code), 6)
                self.assertTrue(code.isdigit())
        self.assertEqual(generate_totp(SECRET, 1234567890), "005924")

    def test_thirty_second_window_boundaries(self) -> None:
        self.assertEqual(generate_totp(SECRET, 0), generate_totp(SECRET, 29))
        self.assertEqual(generate_totp(SECRET, 30), generate_totp(SECRET, 59))
        self.assertNotEqual(generate_totp(SECRET, 29), generate_totp(SECRET, 30))
        self.assertEqual(generate_totp(SECRET, 60), generate_totp(SECRET, 61))

    def test_secret_is_normalized_before_hashing(self) -> None:
        raw = "gezd gnbv-gy3t qojq gezdgnbvgy3tqojq"
        self.assertEqual(generate_totp(raw, 59), "287082")
        self.assertEqual(generate_totp(SECRET.lower(), 59), "287082")

    def test_invalid_secrets_are_rejected_without_echo(self) -> None:
        for value in ("", "   ", "not base32!", "JBSWY3DP1HPK3PXP", "ABC", None, 12345):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as ctx:
                    generate_totp(value, 59)  # type: ignore[arg-type]
                self.assertNotIn("JBSWY3DP", str(ctx.exception))

    def test_invalid_timestamp_is_rejected(self) -> None:
        for value in (-1, True, "59"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    generate_totp(SECRET, value)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
