"""JWT 本地 payload 解析：只取 sub、无验签、无日志、异常一律 None。"""

from __future__ import annotations

import base64
import json
import unittest

from app.accounts.jwt import MAX_TOKEN_LENGTH, extract_jwt_sub


def _segment(payload: object) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _token(payload: object, signature: str = "fake-signature") -> str:
    header = _segment({"alg": "none", "typ": "JWT"})
    return f"{header}.{_segment(payload)}.{signature}"


class JwtSubTests(unittest.TestCase):
    def test_extracts_non_empty_sub(self) -> None:
        self.assertEqual(extract_jwt_sub(_token({"sub": "fake-sub-1"})), "fake-sub-1")

    def test_padded_and_unpadded_payload_both_ok(self) -> None:
        payload = json.dumps({"sub": "fake-sub-2"}).encode("utf-8")
        padded = base64.urlsafe_b64encode(payload).decode("ascii")
        token = f"{_segment({'alg': 'none'})}.{padded}.sig"
        self.assertEqual(extract_jwt_sub(token), "fake-sub-2")

    def test_signature_is_not_verified(self) -> None:
        token = _token({"sub": "fake-sub-3"}, signature="not-a-real-signature")
        self.assertEqual(extract_jwt_sub(token), "fake-sub-3")

    def test_missing_or_invalid_sub_returns_none(self) -> None:
        for payload in (
            {},
            {"sub": ""},
            {"sub": "   "},
            {"sub": 123},
            {"sub": None},
            {"sub": ["nested"]},
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(extract_jwt_sub(_token(payload)))

    def test_only_sub_is_returned_never_other_claims(self) -> None:
        token = _token({"sub": "fake-sub-4", "email": "fake@example.test", "iat": 1})
        self.assertEqual(extract_jwt_sub(token), "fake-sub-4")

    def test_malformed_tokens_return_none(self) -> None:
        for token in (
            "",
            "not-a-jwt",
            "only.two",
            "a.b.c.d",
            "a..c",
            f"{_segment({'alg': 'none'})}.!!!.sig",
            f"{_segment({'alg': 'none'})}.{base64.urlsafe_b64encode(b'not-json').decode()}.sig",
            f"{_segment({'alg': 'none'})}.{base64.urlsafe_b64encode(b'\xff\xfe').decode()}.sig",
        ):
            with self.subTest(token=token):
                self.assertIsNone(extract_jwt_sub(token))

    def test_non_object_payload_returns_none(self) -> None:
        for payload in (["sub"], "sub", 42, None):
            with self.subTest(payload=payload):
                self.assertIsNone(extract_jwt_sub(_token(payload)))

    def test_oversized_token_returns_none(self) -> None:
        token = _token({"sub": "fake-sub-5"})
        self.assertLessEqual(len(token), MAX_TOKEN_LENGTH)
        padded = token + "x" * (MAX_TOKEN_LENGTH + 1 - len(token))
        self.assertEqual(len(padded), MAX_TOKEN_LENGTH + 1)
        self.assertIsNone(extract_jwt_sub(padded))

    def test_non_string_input_returns_none(self) -> None:
        for value in (None, 123, b"a.b.c", {"sub": "fake-sub"}):
            with self.subTest(value=value):
                self.assertIsNone(extract_jwt_sub(value))


if __name__ == "__main__":
    unittest.main()
