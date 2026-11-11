"""OAuth 显式配置的可用性/边界测试（全部假值，无网络/无真实端点）。"""

from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path

from app.config import (
    OAuthAvailability,
    OAuthConfigError,
    OAuthSettings,
    Settings,
)
from tests.support import env_for
from tests.test_oauth_support import FAKE_CLIENT_ID, FAKE_REDIRECT_URI, oauth_env, oauth_settings


class OAuthConfigAvailabilityTests(unittest.TestCase):
    def test_all_required_missing_is_not_configured_and_never_raises(self) -> None:
        settings = OAuthSettings.from_environment({})
        self.assertFalse(settings.enabled)
        self.assertIs(settings.availability, OAuthAvailability.NOT_CONFIGURED)
        self.assertIsNone(settings.client_id)
        self.assertIsNone(settings.redirect_uri)
        self.assertIsNone(settings.authorization_endpoint)
        self.assertIsNone(settings.token_endpoint)
        self.assertEqual(settings.session_ttl_seconds, 600)
        self.assertEqual(settings.max_sessions, 8)

    def test_public_base_url_never_derives_oauth_endpoints(self) -> None:
        settings = OAuthSettings.from_environment(
            {"PUBLIC_BASE_URL": "https://api.example.test"}
        )
        self.assertFalse(settings.enabled)
        self.assertIs(settings.availability, OAuthAvailability.NOT_CONFIGURED)
        self.assertIsNone(settings.authorization_endpoint)
        self.assertIsNone(settings.token_endpoint)
        self.assertIsNone(settings.redirect_uri)

    def test_partial_config_is_invalid_not_configured(self) -> None:
        for missing in (
            "OAUTH_CLIENT_ID",
            "OAUTH_REDIRECT_URI",
            "OAUTH_AUTHORIZATION_ENDPOINT",
            "OAUTH_TOKEN_ENDPOINT",
        ):
            with self.subTest(missing=missing):
                env = oauth_env()
                env.pop(missing)
                settings = OAuthSettings.from_environment(env)
                self.assertFalse(settings.enabled)
                self.assertIs(settings.availability, OAuthAvailability.INVALID_CONFIG)

    def test_blank_required_value_is_invalid(self) -> None:
        env = oauth_env(OAUTH_CLIENT_ID="   ")
        settings = OAuthSettings.from_environment(env)
        self.assertFalse(settings.enabled)
        self.assertIs(settings.availability, OAuthAvailability.INVALID_CONFIG)

    def test_optional_oauth_vars_without_required_are_invalid(self) -> None:
        for env in (
            {"OAUTH_SCOPE": "openid"},
            {"OAUTH_SESSION_TTL_SECONDS": "600"},
            {"OAUTH_MAX_SESSIONS": "8"},
        ):
            with self.subTest(env=env):
                settings = OAuthSettings.from_environment(env)
                self.assertFalse(settings.enabled)
                self.assertIs(settings.availability, OAuthAvailability.INVALID_CONFIG)

    def test_blank_optional_scope_means_absent(self) -> None:
        settings = OAuthSettings.from_environment(oauth_env(OAUTH_SCOPE="   "))
        self.assertTrue(settings.enabled)
        self.assertIsNone(settings.scope)

    def test_valid_env_is_enabled_with_defaults(self) -> None:
        env = oauth_env()
        env.pop("OAUTH_SESSION_TTL_SECONDS")
        env.pop("OAUTH_MAX_SESSIONS")
        settings = OAuthSettings.from_environment(env)
        self.assertTrue(settings.enabled)
        self.assertIs(settings.availability, OAuthAvailability.ENABLED)
        self.assertEqual(settings.client_id, FAKE_CLIENT_ID)
        self.assertEqual(settings.redirect_uri, FAKE_REDIRECT_URI)
        self.assertEqual(settings.session_ttl_seconds, 600)
        self.assertEqual(settings.max_sessions, 8)
        self.assertEqual(settings.scope, "openid profile")

    def test_invalid_values_degrade_to_invalid_config(self) -> None:
        cases = {
            "OAUTH_REDIRECT_URI": "http://app.example.test/oauth/callback",
            "OAUTH_AUTHORIZATION_ENDPOINT": "https://auth.example.test/authorize#frag",
            "OAUTH_TOKEN_ENDPOINT": "https://user:pass@auth.example.test/token",
            "OAUTH_REDIRECT_URI2": "https://app.example.test/oauth/callback?x=1",
            "OAUTH_SESSION_TTL_SECONDS": "59",
            "OAUTH_MAX_SESSIONS": "33",
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                if name == "OAUTH_REDIRECT_URI2":
                    env = oauth_env(OAUTH_REDIRECT_URI=value)
                else:
                    env = oauth_env(**{name: value})
                settings = OAuthSettings.from_environment(env)
                self.assertFalse(settings.enabled)
                self.assertIs(settings.availability, OAuthAvailability.INVALID_CONFIG)

    def test_non_numeric_limits_are_invalid(self) -> None:
        for name in ("OAUTH_SESSION_TTL_SECONDS", "OAUTH_MAX_SESSIONS"):
            for value in ("abc", "1.5", "+60", "-1"):
                with self.subTest(name=name, value=value):
                    settings = OAuthSettings.from_environment(oauth_env(**{name: value}))
                    self.assertIs(settings.availability, OAuthAvailability.INVALID_CONFIG)

    def test_ttl_and_max_sessions_bounds(self) -> None:
        self.assertEqual(
            oauth_settings(session_ttl_seconds=60).session_ttl_seconds, 60
        )
        self.assertEqual(
            oauth_settings(session_ttl_seconds=1800, max_sessions=1).max_sessions, 1
        )
        self.assertEqual(oauth_settings(max_sessions=32).max_sessions, 32)
        for kwargs in (
            {"session_ttl_seconds": 59},
            {"session_ttl_seconds": 1801},
            {"max_sessions": 0},
            {"max_sessions": 33},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(OAuthConfigError):
                    oauth_settings(**kwargs)

    def test_error_messages_do_not_echo_values(self) -> None:
        marker = "zzz-secret-marker"
        for value in (
            f"http://{marker}.example.test/cb",
            f"https://{marker}.example.test/cb?x=1",
            f"https://user:{marker}@auth.example.test/cb",
        ):
            with self.subTest(value=value):
                with self.assertRaises(OAuthConfigError) as ctx:
                    oauth_settings(redirect_uri=value)
                self.assertNotIn(marker, str(ctx.exception))

    def test_malformed_ipv6_urls_are_fixed_config_errors(self) -> None:
        malformed = "https://[::1/oauth/callback"
        for name in (
            "redirect_uri",
            "authorization_endpoint",
            "token_endpoint",
        ):
            with self.subTest(name=name):
                with self.assertRaises(OAuthConfigError) as ctx:
                    oauth_settings(**{name: malformed})
                self.assertNotIn("[::1", str(ctx.exception))
                self.assertNotIn("https://", str(ctx.exception))

    def test_malformed_ipv6_env_urls_degrade_without_raw_value(self) -> None:
        malformed = "https://[::1/oauth/callback"
        for name in (
            "OAUTH_REDIRECT_URI",
            "OAUTH_AUTHORIZATION_ENDPOINT",
            "OAUTH_TOKEN_ENDPOINT",
        ):
            with self.subTest(name=name):
                settings = OAuthSettings.from_environment(oauth_env(**{name: malformed}))
                self.assertFalse(settings.enabled)
                self.assertIs(settings.availability, OAuthAvailability.INVALID_CONFIG)
                self.assertNotIn("[::1", repr(settings))

    def test_enabled_settings_have_no_secret_fields(self) -> None:
        names = {field.name for field in dataclasses.fields(OAuthSettings)}
        self.assertEqual(
            names,
            {
                "availability",
                "client_id",
                "redirect_uri",
                "authorization_endpoint",
                "token_endpoint",
                "scope",
                "session_ttl_seconds",
                "max_sessions",
            },
        )
        self.assertNotIn("client_secret", names)
        self.assertFalse(hasattr(oauth_settings(), "client_secret"))

    def test_client_secret_env_is_ignored(self) -> None:
        settings = OAuthSettings.from_environment(
            oauth_env(OAUTH_CLIENT_SECRET="should-not-be-read")
        )
        self.assertTrue(settings.enabled)
        self.assertNotIn("should-not-be-read", repr(settings))

    def test_disabled_settings_cannot_carry_config_fields(self) -> None:
        with self.assertRaises(OAuthConfigError):
            OAuthSettings(
                availability=OAuthAvailability.INVALID_CONFIG,
                client_id="fake-client",
            )

    def test_direct_enabled_construction_is_still_validated(self) -> None:
        with self.assertRaises(OAuthConfigError):
            OAuthSettings(
                availability=OAuthAvailability.ENABLED,
                client_id="fake-client",
                redirect_uri="http://app.example.test/cb",
                authorization_endpoint="https://auth.example.test/authorize",
                token_endpoint="https://auth.example.test/token",
            )

    def test_main_settings_still_build_with_invalid_oauth_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = env_for(
                Path(tmp),
                OAUTH_CLIENT_ID="fake",
                OAUTH_REDIRECT_URI="http://invalid.example.test/cb",
                OAUTH_AUTHORIZATION_ENDPOINT="not-a-url",
                OAUTH_TOKEN_ENDPOINT="ftp://invalid.example.test/token",
            )
            settings = Settings.from_environment(env)
            self.assertEqual(settings.base_url, "https://api.example.test")
            # OAuth 单独读取，不并入 Settings；非法 OAuth 配置不影响主启动配置。
            self.assertEqual(
                OAuthSettings.from_environment(env).availability,
                OAuthAvailability.INVALID_CONFIG,
            )

    def test_endpoints_may_keep_explicit_query_but_redirect_may_not(self) -> None:
        settings = oauth_settings(
            authorization_endpoint="https://auth.example.test/authorize?tenant=fake"
        )
        self.assertIn("tenant=fake", settings.authorization_endpoint)
        with self.assertRaises(OAuthConfigError):
            oauth_settings(redirect_uri="https://app.example.test/cb?x=1")

    def test_userinfo_and_fragment_are_rejected_for_all_urls(self) -> None:
        for name in (
            "authorization_endpoint",
            "token_endpoint",
            "redirect_uri",
        ):
            for value in (
                "https://user@auth.example.test/x",
                "https://auth.example.test/x#frag",
            ):
                with self.subTest(name=name, value=value):
                    with self.assertRaises(OAuthConfigError):
                        oauth_settings(**{name: value})

    def test_empty_scope_is_rejected(self) -> None:
        with self.assertRaises(OAuthConfigError):
            oauth_settings(scope="   ")


if __name__ == "__main__":
    unittest.main()
