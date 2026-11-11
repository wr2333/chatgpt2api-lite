"""OAuth 会话内核测试：start/complete/一次性消费/purge/上限（全假数据）。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app.config import OAuthSettings
from app.oauth import parser, pkce, repository
from app.oauth.models import (
    ADMIN_SUBJECT_LABEL,
    CONSUMED_MODE_CALLBACK,
    CONSUMED_MODE_RAW_CODE,
    INVALID_CALLBACK,
    OUTCOME_VALIDATED_NO_EXCHANGE,
    OAuthDisabled,
    OAuthError,
    OAuthSessionConsumed,
    OAuthSessionExpired,
    OAuthSessionLimited,
    OAuthSessionNotFound,
    REDIRECT_URI_LABEL,
    STATE_LABEL,
    VERIFIER_FIELD,
    RECORD_TYPE,
    parse_utc,
)
from app.security.aead import EncryptedField
from tests.test_accounts_support import make_cipher
from tests.test_oauth_support import (
    FAKE_CLIENT_ID,
    FAKE_REDIRECT_URI,
    callback_url,
    insert_oauth_session_row,
    oauth_settings,
    open_migrated_db,
    row_bytes,
    service_for,
    session_row,
    state_from_authorization_url,
    FakeClock,
)


class OAuthServiceBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = open_migrated_db(Path(self._tmp.name))
        self.addCleanup(self.conn.close)
        self.cipher = make_cipher()
        self.clock = FakeClock()
        self.settings = oauth_settings()

    def service(self, **kwargs):
        kwargs.setdefault("settings", self.settings)
        kwargs.setdefault("cipher", self.cipher)
        kwargs.setdefault("clock", self.clock)
        return service_for(self.conn, **kwargs)

    def count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM oauth_sessions").fetchone()[0])

    def decrypt_verifier(self, view) -> str:
        row = session_row(self.conn, view.session_id)
        envelope = EncryptedField(
            key_version=row["verifier_key_version"],
            nonce=row["verifier_nonce"],
            ciphertext=row["verifier_ciphertext"],
        )
        return self.cipher.decrypt_text(
            envelope,
            field=VERIFIER_FIELD,
            record_type=RECORD_TYPE,
            record_id=view.session_id,
        )


class OAuthDisabledTests(OAuthServiceBase):
    def test_disabled_start_and_complete_raise_fixed_code_without_writes(self) -> None:
        disabled = OAuthSettings.not_configured()
        service = self.service(settings=disabled)
        with self.assertRaises(OAuthDisabled) as ctx:
            service.start("admin@example.test")
        self.assertEqual(ctx.exception.code, "oauth_disabled")
        self.assertEqual(self.count(), 0)

        insert_oauth_session_row(self.conn)
        with self.assertRaises(OAuthDisabled) as ctx:
            service.complete("admin@example.test", "fake-code", session_id="a" * 32)
        self.assertEqual(ctx.exception.code, "oauth_disabled")
        row = session_row(self.conn, "a" * 32)
        self.assertIsNone(row["consumed_at"])
        self.assertEqual(row["verifier_key_version"], 1)

    def test_invalid_config_is_disabled_too(self) -> None:
        service = self.service(settings=OAuthSettings.invalid_config())
        with self.assertRaises(OAuthDisabled):
            service.start("admin@example.test")
        self.assertEqual(self.count(), 0)


class OAuthStartTests(OAuthServiceBase):
    def test_start_returns_safe_view_and_only_explicit_authorization_params(self) -> None:
        view = self.service().start("admin@example.test")
        self.assertRegex(view.session_id, r"^[0-9a-f]{32}$")
        self.assertEqual(view.expires_at, "2025-01-01T00:10:00.000000Z")
        self.assertFalse(hasattr(view, "state"))
        self.assertFalse(hasattr(view, "verifier"))

        url = urlsplit(view.authorization_url)
        self.assertEqual(url.scheme, "https")
        self.assertEqual(url.hostname, "auth.example.test")
        self.assertEqual(url.path, "/authorize")
        self.assertEqual(url.fragment, "")
        query = parse_qs(url.query)
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(query["client_id"], [FAKE_CLIENT_ID])
        self.assertEqual(query["redirect_uri"], [FAKE_REDIRECT_URI])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["scope"], ["openid profile"])
        self.assertTrue(query["state"][0])
        self.assertEqual(len(query["code_challenge"][0]), 43)

        row = session_row(self.conn, view.session_id)
        state = state_from_authorization_url(view.authorization_url)
        self.assertNotEqual(row["state_hash"], state)
        self.assertEqual(len(row["state_hash"]), 64)
        verifier = self.decrypt_verifier(view)
        self.assertEqual(query["code_challenge"][0], pkce.challenge_for(verifier))

    def test_repr_hides_authorization_url_and_no_plaintext_in_db(self) -> None:
        view = self.service().start("admin@example.test")
        state = state_from_authorization_url(view.authorization_url)
        verifier = self.decrypt_verifier(view)
        rendered = repr(view)
        self.assertIn("<hidden>", rendered)
        self.assertNotIn(view.authorization_url, rendered)
        self.assertNotIn(state, rendered)

        row = session_row(self.conn, view.session_id)
        dumped = row_bytes(row)
        self.assertNotIn(state.encode("utf-8"), dumped)
        self.assertNotIn(verifier.encode("utf-8"), dumped)
        self.assertNotIn(b"pkce_verifier", dumped)

    def test_domain_separated_digests_differ_for_same_value(self) -> None:
        value = "same-fake-value"
        digests = {
            self.cipher.sealed_digest(value, label)
            for label in (STATE_LABEL, ADMIN_SUBJECT_LABEL, REDIRECT_URI_LABEL)
        }
        self.assertEqual(len(digests), 3)

    def test_stored_verifier_uses_field_cipher_aad(self) -> None:
        view = self.service().start("admin@example.test")
        row = session_row(self.conn, view.session_id)
        envelope = EncryptedField(
            key_version=row["verifier_key_version"],
            nonce=row["verifier_nonce"],
            ciphertext=row["verifier_ciphertext"],
        )
        with self.assertRaises(Exception):
            self.cipher.decrypt_text(
                envelope,
                field="other_field",
                record_type=RECORD_TYPE,
                record_id=view.session_id,
            )
        with self.assertRaises(Exception):
            self.cipher.decrypt_text(
                envelope,
                field=VERIFIER_FIELD,
                record_type=RECORD_TYPE,
                record_id="b" * 32,
            )


class OAuthCompleteCallbackTests(OAuthServiceBase):
    def _start(self):
        service = self.service()
        view = service.start("admin@example.test")
        state = state_from_authorization_url(view.authorization_url)
        return service, view, state

    def test_valid_callback_consumes_once_and_clears_verifier(self) -> None:
        service, view, state = self._start()
        completion = service.complete(
            "admin@example.test", callback_url(self.settings, state)
        )
        self.assertTrue(completion.state_verified)
        self.assertEqual(completion.consumed_mode, CONSUMED_MODE_CALLBACK)
        self.assertEqual(completion.outcome_code, OUTCOME_VALIDATED_NO_EXCHANGE)
        self.assertEqual(completion.session_id, view.session_id)

        row = session_row(self.conn, view.session_id)
        self.assertIsNotNone(row["consumed_at"])
        self.assertEqual(row["consumed_mode"], "callback")
        self.assertEqual(row["outcome_code"], "validated_no_exchange")
        self.assertIsNone(row["verifier_key_version"])
        self.assertIsNone(row["verifier_nonce"])
        self.assertIsNone(row["verifier_ciphertext"])

        with self.assertRaises(OAuthSessionConsumed):
            service.complete("admin@example.test", callback_url(self.settings, state))

    def test_wrong_state_rejected_and_session_untouched(self) -> None:
        service, view, _ = self._start()
        with self.assertRaises(OAuthError) as ctx:
            service.complete("admin@example.test", callback_url(self.settings, "wrong-state"))
        self.assertEqual(ctx.exception.code, "state_mismatch")
        row = session_row(self.conn, view.session_id)
        self.assertIsNone(row["consumed_at"])
        self.assertNotIn("wrong-state", str(ctx.exception))

    def test_redirect_mismatch_host_and_path_rejected(self) -> None:
        service, view, state = self._start()
        for url in (
            f"https://other.example.test/oauth/callback?code=x&state={state}",
            f"https://app.example.test/other/callback?code=x&state={state}",
            f"http://app.example.test/oauth/callback?code=x&state={state}",
        ):
            with self.subTest(url=url):
                with self.assertRaises(OAuthError) as ctx:
                    service.complete("admin@example.test", url)
                self.assertIn(ctx.exception.code, {"redirect_mismatch", "invalid_callback"})
                self.assertNotIn(state, str(ctx.exception))
        self.assertIsNone(session_row(self.conn, view.session_id)["consumed_at"])

    def test_fragment_error_duplicate_and_unknown_parameters_are_rejected(self) -> None:
        service, view, state = self._start()
        base = self.settings.redirect_uri
        cases = (
            (f"{base}?code=x&state={state}#frag", "invalid_callback"),
            (f"{base}?error=access_denied&state={state}", "provider_error"),
            (f"{base}?code=x&code=y&state={state}", "duplicate_parameter"),
            (f"{base}?code=x&state={state}&state=y", "duplicate_parameter"),
            (f"{base}?code=x&state={state}&extra=1", "invalid_callback"),
            (f"{base}?code=x", "invalid_callback"),
            (f"{base}?state={state}", "invalid_callback"),
        )
        for url, expected in cases:
            with self.subTest(url=url):
                with self.assertRaises(OAuthError) as ctx:
                    service.complete("admin@example.test", url)
                self.assertEqual(ctx.exception.code, expected)
                self.assertNotIn(state, str(ctx.exception))
        self.assertIsNone(session_row(self.conn, view.session_id)["consumed_at"])

    def test_oversized_and_malformed_input_are_rejected(self) -> None:
        service = self.service()
        for value in ("x" * 4097, "   ", "line\nbreak", "https://"):
            with self.subTest(value=value[:10]):
                with self.assertRaises(OAuthError) as ctx:
                    service.complete("admin@example.test", value)
                self.assertIn(ctx.exception.code, {"invalid_input", "invalid_callback"})
                self.assertNotIn(value[:20], str(ctx.exception))
        self.assertEqual(self.count(), 0)

    def test_admin_mismatch_is_rejected_without_consuming(self) -> None:
        service, view, state = self._start()
        with self.assertRaises(OAuthError) as ctx:
            service.complete("other-admin", callback_url(self.settings, state))
        self.assertEqual(ctx.exception.code, "admin_mismatch")
        self.assertIsNone(session_row(self.conn, view.session_id)["consumed_at"])

    def test_expired_session_is_rejected_and_purged(self) -> None:
        service, view, state = self._start()
        self.clock.advance(601)
        with self.assertRaises(OAuthSessionExpired):
            service.complete("admin@example.test", callback_url(self.settings, state))
        self.assertIsNone(session_row(self.conn, view.session_id)["consumed_at"])
        self.assertEqual(service.purge_expired(), 1)
        self.assertIsNone(session_row(self.conn, view.session_id))

    def test_completion_view_has_no_code_or_verifier(self) -> None:
        service, _, state = self._start()
        completion = service.complete(
            "admin@example.test", callback_url(self.settings, state, code="fake-code-value")
        )
        text = repr(completion)
        self.assertNotIn("fake-code-value", text)
        self.assertNotIn("verifier", text.lower())
        self.assertNotIn(state, text)
        self.assertFalse(hasattr(completion, "code"))


class OAuthCompleteRawCodeTests(OAuthServiceBase):
    def test_raw_code_requires_current_session_and_state_not_verified(self) -> None:
        service = self.service()
        view = service.start("admin@example.test")
        with self.assertRaises(OAuthSessionNotFound):
            service.complete("admin@example.test", "fake-raw-code")

        completion = service.complete(
            "admin@example.test", "fake-raw-code", session_id=view.session_id
        )
        self.assertFalse(completion.state_verified)
        self.assertEqual(completion.consumed_mode, CONSUMED_MODE_RAW_CODE)
        self.assertEqual(completion.outcome_code, OUTCOME_VALIDATED_NO_EXCHANGE)
        row = session_row(self.conn, view.session_id)
        self.assertIsNone(row["verifier_ciphertext"])
        self.assertEqual(row["consumed_mode"], "raw_code")
        self.assertNotIn(b"fake-raw-code", row_bytes(row))

        with self.assertRaises(OAuthSessionConsumed):
            service.complete(
                "admin@example.test", "fake-raw-code", session_id=view.session_id
            )

    def test_raw_code_cannot_be_used_for_other_admin(self) -> None:
        service = self.service()
        view = service.start("admin@example.test")
        with self.assertRaises(OAuthError) as ctx:
            service.complete("other-admin", "fake-raw-code", session_id=view.session_id)
        self.assertEqual(ctx.exception.code, "admin_mismatch")
        self.assertIsNone(session_row(self.conn, view.session_id)["consumed_at"])

    def test_callback_like_raw_input_is_validated_as_callback(self) -> None:
        service = self.service()
        service.start("admin@example.test")
        for value in (
            "http://app.example.test/oauth/callback?code=x&state=y",
            "https://app.example.test/oauth/callback?code=x&state=y&extra=1",
        ):
            with self.subTest(value=value):
                with self.assertRaises(OAuthError) as ctx:
                    service.complete("admin@example.test", value)
                self.assertEqual(ctx.exception.code, "invalid_callback")

    def test_raw_code_length_bound(self) -> None:
        service = self.service()
        view = service.start("admin@example.test")
        with self.assertRaises(OAuthError):
            service.complete("admin@example.test", "a" * 2049, session_id=view.session_id)
        self.assertIsNone(session_row(self.conn, view.session_id)["consumed_at"])


class OAuthClaimConcurrencyTests(OAuthServiceBase):
    def test_conditional_claim_only_one_winner_and_clears_verifier(self) -> None:
        service = self.service()
        view = service.start("admin@example.test")
        subject_hash = self.cipher.sealed_digest("admin@example.test", ADMIN_SUBJECT_LABEL)
        now = self.clock.now()
        first = repository.claim_session(
            self.conn,
            session_id=view.session_id,
            admin_subject_hash=subject_hash,
            consumed_at=now,
            consumed_mode="callback",
            outcome_code="validated_no_exchange",
        )
        second = repository.claim_session(
            self.conn,
            session_id=view.session_id,
            admin_subject_hash=subject_hash,
            consumed_at=now,
            consumed_mode="callback",
            outcome_code="validated_no_exchange",
        )
        self.assertEqual((first, second), (1, 0))
        row = session_row(self.conn, view.session_id)
        self.assertIsNone(row["verifier_nonce"])
        self.assertIsNone(row["verifier_ciphertext"])

    def test_two_service_connections_claim_only_once(self) -> None:
        service = self.service()
        view = service.start("admin@example.test")
        state = state_from_authorization_url(view.authorization_url)
        from app import db

        other = db.connect(Path(self._tmp.name) / "app.sqlite3")
        self.addCleanup(other.close)
        other_service = service_for(
            other,
            settings=self.settings,
            cipher=self.cipher,
            clock=self.clock,
        )
        first = service.complete("admin@example.test", callback_url(self.settings, state))
        self.assertEqual(first.outcome_code, OUTCOME_VALIDATED_NO_EXCHANGE)
        with self.assertRaises(OAuthSessionConsumed):
            other_service.complete("admin@example.test", callback_url(self.settings, state))


class OAuthPurgeAndLimitTests(OAuthServiceBase):
    def test_purge_removes_expired_and_consumed(self) -> None:
        service = self.service()
        first = service.start("admin@example.test")
        second = service.start("admin@example.test")
        state = state_from_authorization_url(second.authorization_url)
        service.complete("admin@example.test", callback_url(self.settings, state))
        self.assertEqual(service.purge_expired(), 1)  # consumed row
        self.clock.advance(601)
        self.assertEqual(service.purge_expired(), 1)  # expired row
        self.assertIsNone(session_row(self.conn, first.session_id))
        self.assertEqual(self.count(), 0)

    def test_start_purges_expired_before_counting(self) -> None:
        service = self.service()
        first = service.start("admin@example.test")
        self.clock.advance(601)
        second = service.start("admin@example.test")
        self.assertIsNone(session_row(self.conn, first.session_id))
        self.assertIsNotNone(session_row(self.conn, second.session_id))

    def test_max_sessions_is_strict_and_expiry_frees_slot(self) -> None:
        settings = oauth_settings(max_sessions=1)
        service = self.service(settings=settings)
        first = service.start("admin@example.test")
        with self.assertRaises(OAuthSessionLimited):
            service.start("admin@example.test")
        self.assertEqual(self.count(), 1)
        self.clock.advance(601)
        second = service.start("admin@example.test")
        self.assertIsNone(session_row(self.conn, first.session_id))
        self.assertIsNotNone(session_row(self.conn, second.session_id))

    def test_purge_is_not_rolled_back_when_limit_is_hit(self) -> None:
        settings = oauth_settings(max_sessions=1)
        service = self.service(settings=settings)
        service.start("admin@example.test")
        # 手动插入一条已消费行（合法消费形状），limit 命中时也应被清理。
        insert_oauth_session_row(
            self.conn,
            id="c" * 32,
            state_hash="9" * 64,
            consumed_at="2025-01-01T00:01:00.000000Z",
            consumed_mode="callback",
            outcome_code="validated_no_exchange",
            verifier_key_version=None,
            verifier_nonce=None,
            verifier_ciphertext=None,
        )
        with self.assertRaises(OAuthSessionLimited):
            service.start("admin@example.test")
        self.assertIsNone(session_row(self.conn, "c" * 32))
        self.assertEqual(self.count(), 1)

    def test_expires_at_is_exactly_ttl(self) -> None:
        service = self.service(settings=oauth_settings(session_ttl_seconds=60))
        view = service.start("admin@example.test")
        self.assertEqual(
            parse_utc(view.expires_at) - parse_utc(self.clock.now()),
            timedelta(seconds=60),
        )


class ParserStandaloneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = oauth_settings()

    def test_parse_does_not_retain_plaintext_in_repr(self) -> None:
        parsed = parser.parse_pasted_input(
            callback_url(self.settings, "fake-state-value"), self.settings.redirect_uri
        )
        self.assertEqual(parsed.kind, "callback")
        self.assertNotIn("fake-auth-code", repr(parsed))
        self.assertNotIn("fake-state-value", repr(parsed))

    def test_parser_rejects_non_string_and_control_chars(self) -> None:
        for value in (None, 123, b"bytes", "", "code with space", "code\nvalue"):
            with self.subTest(value=value):
                with self.assertRaises(OAuthError):
                    parser.parse_pasted_input(value, self.settings.redirect_uri)

    def test_malformed_ipv6_callback_is_fixed_safe_error(self) -> None:
        marker = "https://[::1/oauth/callback?code=fake-code&state=fake-state"
        with self.assertRaises(OAuthError) as ctx:
            parser.parse_pasted_input(marker, self.settings.redirect_uri)
        self.assertEqual(ctx.exception.code, INVALID_CALLBACK)
        self.assertNotIn("[::1", str(ctx.exception))
        self.assertNotIn("fake-code", str(ctx.exception))

    def test_malformed_ipv6_redirect_uri_is_fixed_safe_error(self) -> None:
        marker = "https://[::1/oauth/callback"
        with self.assertRaises(OAuthError) as ctx:
            parser.parse_pasted_input(
                callback_url(self.settings, "fake-state-value"), marker
            )
        self.assertEqual(ctx.exception.code, INVALID_CALLBACK)
        self.assertNotIn("[::1", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
