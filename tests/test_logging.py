from __future__ import annotations

import io
import logging
import unittest

from app.logging import (
    MASK,
    RedactingFormatter,
    redact_text,
    redaction_processor,
)

FAKE_ACCESS = "fake-access-token-123456"
FAKE_REFRESH = "fake-refresh-token-abcdef"
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlLXN1YiJ9.c2lnbmF0dXJlLWZha2U"
FAKE_PASSWORD = "fake-password-value"


class RedactTextTests(unittest.TestCase):
    def assert_masked(self, text: str, secrets_in: tuple[str, ...]) -> str:
        out = redact_text(text)
        for secret in secrets_in:
            self.assertNotIn(secret, out, msg=f"未掩码：{secret}")
        self.assertIn(MASK, out)
        return out

    def test_query_string(self) -> None:
        self.assert_masked(
            f"https://api.example.test/media/images/1?exp=1&sig={FAKE_ACCESS}",
            (FAKE_ACCESS,),
        )

    def test_key_value_pairs(self) -> None:
        self.assert_masked(
            f"access_token={FAKE_ACCESS} refresh_token={FAKE_REFRESH}",
            (FAKE_ACCESS, FAKE_REFRESH),
        )

    def test_json_payload(self) -> None:
        self.assert_masked(
            '{"access_token": "' + FAKE_ACCESS + '", "id_token": "' + FAKE_JWT + '"}',
            (FAKE_ACCESS, FAKE_JWT),
        )

    def test_authorization_header(self) -> None:
        self.assert_masked(f"Authorization: Bearer {FAKE_ACCESS}", (FAKE_ACCESS,))
        self.assert_masked(f"authorization=Bearer {FAKE_ACCESS}", (FAKE_ACCESS,))

    def test_standalone_bearer_and_jwt(self) -> None:
        self.assert_masked(f"header Bearer {FAKE_ACCESS}", (FAKE_ACCESS,))
        self.assert_masked(f"token {FAKE_JWT} end", (FAKE_JWT,))

    def test_password_and_secrets(self) -> None:
        self.assert_masked(f"password={FAKE_PASSWORD}", (FAKE_PASSWORD,))
        self.assert_masked('{"client_secret": "abcd1234efgh"}', ("abcd1234efgh",))
        self.assert_masked("cookie: session=abcd1234efgh", ("abcd1234efgh",))

    def test_non_sensitive_text_unchanged(self) -> None:
        text = "migration 0001 applied, status=ok, model=gpt-image-1"
        self.assertEqual(redact_text(text), text)

    def test_empty_and_none(self) -> None:
        self.assertEqual(redact_text(""), "")
        self.assertEqual(redact_text(None), "")

    def test_states_are_not_leaked_in_multi_params(self) -> None:
        out = redact_text(f"state=abc123&code={FAKE_ACCESS}&x=1")
        self.assertNotIn("abc123", out)
        self.assertNotIn(FAKE_ACCESS, out)
        self.assertIn("x=1", out)


class ProcessorTests(unittest.TestCase):
    def test_masks_sensitive_keys_and_keeps_others(self) -> None:
        event = {
            "event": "import",
            "access_token": FAKE_ACCESS,
            "nested": {"password": FAKE_PASSWORD, "model": "gpt-image-1"},
            "items": [{"refresh_token": FAKE_REFRESH}],
            "count": 2,
        }
        out = redaction_processor(None, "info", event)
        self.assertEqual(out["access_token"], MASK)
        self.assertEqual(out["nested"]["password"], MASK)
        self.assertEqual(out["nested"]["model"], "gpt-image-1")
        self.assertEqual(out["items"][0]["refresh_token"], MASK)
        self.assertEqual(out["count"], 2)
        serialised = str(out)
        for secret in (FAKE_ACCESS, FAKE_PASSWORD, FAKE_REFRESH):
            self.assertNotIn(secret, serialised)

    def test_masks_sensitive_values_inside_strings(self) -> None:
        out = redaction_processor(None, "info", {"msg": f"GET /x?access_token={FAKE_ACCESS}"})
        self.assertNotIn(FAKE_ACCESS, str(out))


class FormatterTests(unittest.TestCase):
    def test_formatter_masks_record_and_exception(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(RedactingFormatter("%(levelname)s %(message)s"))
        logger = logging.getLogger("app.test.redaction")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.INFO)

        logger.info("login with password=%s", FAKE_PASSWORD)
        try:
            raise RuntimeError(f"Authorization: Bearer {FAKE_ACCESS}")
        except RuntimeError:
            logger.exception("failed")

        output = stream.getvalue()
        self.assertNotIn(FAKE_PASSWORD, output)
        self.assertNotIn(FAKE_ACCESS, output)
        self.assertIn(MASK, output)


if __name__ == "__main__":
    unittest.main()
