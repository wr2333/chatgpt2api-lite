"""白名单 adapter：CPA/Sub2API 全形态、全部导入种类、alias/优先级/丢弃规则。"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from app.accounts.models import SourceType
from app.imports import (
    MAX_CANDIDATES,
    ImportFailure,
    ImportKind,
    ImportLimits,
    ParseMode,
)
from app.imports.adapters import parse_import
from app.imports.models import WARNING_TOTP_SECRET_INVALID

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "app" / "imports"
FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(fastapi|starlette|httpx|requests|urllib(?!\.parse)|urllib3|aiohttp|http|socket|ssl|"
    r"flask|litestar|werkzeug|uvicorn)\b",
    re.MULTILINE,
)

TOKEN = "fake-access-token-main"
ROOT_TOKEN = "fake-access-token-root"
CRED_TOKEN = "fake-access-token-credentials"
REFRESH = "fake-refresh-token"
ID_TOKEN = "fake-id-token"
EMAIL = "user@example.test"
PASSWORD = "fake-password"


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _parse(kind: ImportKind, value: object, mode: ParseMode = ParseMode.AUTO):
    return parse_import(_json(value), kind, mode)


class CPAImportTests(unittest.TestCase):
    def test_flat_object(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "refresh_token": REFRESH,
                "id_token": ID_TOKEN,
                "account_id": "acct-1",
                "email": "User@Example.Test",
                "password": PASSWORD,
                "plan_type": "plus",
                "disabled": True,
            },
        )
        self.assertEqual(result.valid_count, 1)
        self.assertEqual(result.invalid_count, 0)
        candidate = result.candidates[0]
        self.assertIs(candidate.source_type, SourceType.CPA)
        self.assertEqual(candidate.candidate.access_token, TOKEN)
        self.assertEqual(candidate.candidate.refresh_token, REFRESH)
        self.assertEqual(candidate.candidate.id_token, ID_TOKEN)
        self.assertEqual(candidate.candidate.account_id, "acct-1")
        self.assertEqual(candidate.candidate.email, EMAIL)
        self.assertEqual(candidate.candidate.password, PASSWORD)
        self.assertEqual(candidate.candidate.plan_type, "plus")
        self.assertTrue(candidate.candidate.disabled)
        self.assertEqual(candidate.warnings, ())
        self.assertEqual(candidate.path, "$")

    def test_totp_secret_aliases_are_normalized(self) -> None:
        cases = (
            ("totp_secret", "jbswy3dp ehpk3pxp"),
            ("totpSecret", "JBSW-Y3DP-EHPK-3PXP"),
            ("2fa", "jbswy3dpehpk3pxp"),
            ("mfa_secret", "JBSWY3DPEHPK3PXP"),
            ("mfaSecret", "JBSWY3DPEHPK3PXP"),
        )
        for key, value in cases:
            with self.subTest(key=key):
                result = _parse(ImportKind.CPA, {"access_token": TOKEN, key: value})
                self.assertEqual(result.valid_count, 1)
                candidate = result.candidates[0]
                self.assertEqual(candidate.candidate.totp_secret, "JBSWY3DPEHPK3PXP")
                self.assertEqual(candidate.warnings, ())
                self.assertEqual(candidate.discarded_field_count, 0)
                self.assertEqual(candidate.unknown_discarded_count, 0)
                self.assertNotIn("JBSWY3DP", repr(candidate.candidate))

        nested = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "credentials": {"totp_secret": "JBSWY3DPEHPK3PXP"},
            },
        )
        self.assertEqual(nested.valid_count, 1)
        self.assertEqual(
            nested.candidates[0].candidate.totp_secret, "JBSWY3DPEHPK3PXP"
        )
        self.assertEqual(nested.candidates[0].discarded_field_count, 0)

        uri = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "totp_secret": (
                    "otpauth://totp/Example:user@example.test"
                    "?secret=JBSWY3DPEHPK3PXP&issuer=Example"
                ),
            },
        )
        self.assertEqual(uri.valid_count, 1)
        self.assertEqual(uri.candidates[0].candidate.totp_secret, "JBSWY3DPEHPK3PXP")

    def test_invalid_totp_secret_only_warns(self) -> None:
        for value in ("not base32!", "JBSWY3DP1HPK3PXP", "SHORT", 12345, ["x"]):
            with self.subTest(value=value):
                result = _parse(
                    ImportKind.CPA, {"access_token": TOKEN, "totp_secret": value}
                )
                self.assertEqual(result.valid_count, 1)
                candidate = result.candidates[0]
                self.assertIsNone(candidate.candidate.totp_secret)
                self.assertEqual(candidate.warnings, (WARNING_TOTP_SECRET_INVALID,))
                self.assertEqual(candidate.discarded_field_count, 0)
                self.assertEqual(candidate.unknown_discarded_count, 0)

    def test_proxy_fields_are_silently_discarded(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "proxy": "not-a-proxy",
                "proxy_url": "also-not-a-proxy",
                "proxyUrl": "still-not-a-proxy",
                "credentials": {
                    "proxy": "bad",
                    "proxy_url": "bad",
                    "proxyUrl": "bad",
                },
            },
        )
        self.assertEqual(result.valid_count, 1)
        candidate = result.candidates[0]
        self.assertEqual(candidate.warnings, ())
        self.assertEqual(candidate.unknown_discarded_count, 0)
        self.assertEqual(
            set(candidate.discarded_categories), {"proxy", "proxy_url", "proxyUrl"}
        )

    def test_root_array_and_wrappers(self) -> None:
        shapes = (
            ([{"access_token": TOKEN}], "$[0]"),
            ({"accounts": [{"access_token": TOKEN}]}, "$.accounts[0]"),
            ({"items": [{"access_token": TOKEN}]}, "$.items[0]"),
            ({"data": [{"access_token": TOKEN}]}, "$.data[0]"),
        )
        for payload, path in shapes:
            with self.subTest(path=path):
                result = _parse(ImportKind.CPA, payload)
                self.assertEqual(result.valid_count, 1)
                self.assertEqual(result.candidates[0].path, path)

    def test_nested_credentials_and_mixed_records(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "accounts": [
                    {"access_token": TOKEN},
                    {"credentials": {"access_token": TOKEN}},
                    {"access_token": ""},
                    {"email": "missing-marker@example.test"},
                ]
            },
        )
        self.assertEqual(result.valid_count, 2)
        self.assertEqual(result.invalid_count, 1)
        self.assertEqual(result.invalid[0].code, "invalid_access_token")
        self.assertEqual(result.skipped, 1)
        self.assertEqual(
            [record.index for record in result.preview_records], [0, 1, 2]
        )

    def test_credentials_override_root(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": ROOT_TOKEN,
                "refresh_token": "fake-root-refresh",
                "account_id": "root-account",
                "email": "root@example.test",
                "credentials": {
                    "accessToken": CRED_TOKEN,
                    "refreshToken": REFRESH,
                    "chatgpt_account_id": "cred-account",
                    "email": "cred@example.test",
                },
            },
        )
        candidate = result.candidates[0].candidate
        self.assertEqual(candidate.access_token, CRED_TOKEN)
        self.assertEqual(candidate.refresh_token, REFRESH)
        self.assertEqual(candidate.account_id, "cred-account")
        self.assertEqual(candidate.email, "cred@example.test")


class Sub2APIImportTests(unittest.TestCase):
    def _record(self, **overrides: object) -> dict[str, object]:
        record: dict[str, object] = {
            "name": "SENSITIVE-NAME",
            "platform": "openai",
            "type": "plus",
            "concurrency": 3,
            "priority": 1,
            "disabled": False,
            "credentials": {
                "access_token": CRED_TOKEN,
                "refresh_token": REFRESH,
                "chatgpt_account_id": "acct-sub",
                "email": "cred@example.test",
                "plan_type": "pro",
                "chatgpt_user_id": "SENSITIVE-USER",
                "organization_id": "SENSITIVE-ORG",
                "expires_at": "SENSITIVE-EXPIRY",
                "expires_in": 3600,
            },
            "extra": {
                "email": "extra@example.test",
                "last_refresh": "SENSITIVE-LAST",
                "email_key": "SENSITIVE-EMAIL-KEY",
            },
        }
        record.update(overrides)
        return record

    def test_envelope_accounts_with_credentials_and_extra(self) -> None:
        result = _parse(
            ImportKind.SUB2API,
            {
                "exported_at": "SENSITIVE-EXPORTED",
                "proxies": ["SENSITIVE-PROXY"],
                "accounts": [self._record()],
            },
        )
        self.assertEqual(result.valid_count, 1)
        candidate = result.candidates[0]
        self.assertIs(candidate.source_type, SourceType.SUB2API)
        self.assertEqual(candidate.candidate.access_token, CRED_TOKEN)
        self.assertEqual(candidate.candidate.account_id, "acct-sub")
        self.assertEqual(candidate.candidate.email, "cred@example.test")
        self.assertEqual(candidate.candidate.plan_type, "pro")
        self.assertFalse(candidate.candidate.disabled)
        for category in (
            "chatgpt_user_id",
            "organization_id",
            "expires_at",
            "expires_in",
            "last_refresh",
            "email_key",
            "name",
            "platform",
            "concurrency",
            "priority",
            "type",
        ):
            self.assertIn(category, candidate.discarded_categories)
        # 封套级元数据不跨记录合并，也不进入候选丢弃统计。
        self.assertNotIn("proxies", candidate.discarded_categories)
        self.assertNotIn("exported_at", candidate.discarded_categories)
        self.assertGreaterEqual(candidate.discarded_field_count, 11)
        self.assertNotIn("SENSITIVE", repr(result))
        self.assertNotIn("SENSITIVE", repr(candidate.candidate))

    def test_flat_known_metadata_counted_not_saved(self) -> None:
        result = _parse(
            ImportKind.SUB2API,
            {
                "access_token": TOKEN,
                "proxies": ["SENSITIVE-PROXY"],
                "exported_at": "SENSITIVE-EXPORTED",
                "name": "SENSITIVE-NAME",
                "platform": "SENSITIVE-PLATFORM",
            },
        )
        candidate = result.candidates[0]
        for category in ("proxies", "exported_at", "name", "platform"):
            self.assertIn(category, candidate.discarded_categories)
        self.assertNotIn("SENSITIVE", repr(result))

    def test_items_and_data_envelopes_and_flat_object(self) -> None:
        for payload in (
            {"items": [self._record()]},
            {"data": [self._record()]},
            self._record(),
            [self._record()],
        ):
            with self.subTest(shape=type(payload).__name__):
                result = _parse(ImportKind.SUB2API, payload)
                self.assertEqual(result.valid_count, 1)
                self.assertEqual(
                    result.candidates[0].candidate.access_token, CRED_TOKEN
                )

    def test_flat_shape_without_envelope(self) -> None:
        flat = {
            "access_token": TOKEN,
            "refresh_token": REFRESH,
            "chatgpt_account_id": "acct-flat",
            "email": EMAIL,
        }
        result = _parse(ImportKind.SUB2API, flat)
        self.assertEqual(result.valid_count, 1)
        self.assertEqual(result.candidates[0].candidate.account_id, "acct-flat")

    def test_mixed_valid_and_invalid_records(self) -> None:
        result = _parse(
            ImportKind.SUB2API,
            {
                "accounts": [
                    {"credentials": {"access_token": TOKEN}},
                    {"credentials": {}},
                    {"access_token": ""},
                    {"email": "missing-marker@example.test"},
                ]
            },
        )
        self.assertEqual(result.valid_count, 1)
        self.assertEqual(result.invalid_count, 2)
        self.assertEqual(
            [record.code for record in result.invalid],
            ["missing_access_token", "invalid_access_token"],
        )
        self.assertEqual(result.skipped, 1)

    def test_auto_and_explicit_modes_only_change_source_label(self) -> None:
        payload = {"access_token": TOKEN, "email": EMAIL}
        cases = (
            (ParseMode.AUTO, SourceType.CPA),
            (ParseMode.CPA, SourceType.CPA),
            (ParseMode.SUB2API, SourceType.SUB2API),
            (ParseMode.GENERIC_JSON, SourceType.GENERIC_JSON),
        )
        for mode, source in cases:
            with self.subTest(mode=mode):
                result = _parse(ImportKind.CPA, payload, mode)
                self.assertEqual(result.valid_count, 1)
                self.assertIs(result.candidates[0].source_type, source)
                self.assertIs(result.preview_records[0].source_type, source)

        nested = _parse(
            ImportKind.SUB2API,
            {"accounts": [{"credentials": {"access_token": TOKEN}}]},
            ParseMode.CPA,
        )
        self.assertIs(nested.candidates[0].source_type, SourceType.CPA)


class AliasAndPrecedenceTests(unittest.TestCase):
    def test_snake_case_alias_wins_within_container(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "accessToken": "fake-camel-token",
                "refresh_token": REFRESH,
                "refreshToken": "fake-camel-refresh",
                "id_token": ID_TOKEN,
                "idToken": "fake-camel-id",
                "account_id": "snake-account",
                "chatgpt_account_id": "camel-account",
            },
        )
        candidate = result.candidates[0].candidate
        self.assertEqual(candidate.access_token, TOKEN)
        self.assertEqual(candidate.refresh_token, REFRESH)
        self.assertEqual(candidate.id_token, ID_TOKEN)
        self.assertEqual(candidate.account_id, "snake-account")

    def test_credentials_presence_overrides_even_invalid_root(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": ROOT_TOKEN,
                "refresh_token": REFRESH,
                "credentials": {"access_token": CRED_TOKEN, "refresh_token": 123},
            },
        )
        candidate = result.candidates[0]
        self.assertEqual(candidate.candidate.access_token, CRED_TOKEN)
        self.assertIsNone(candidate.candidate.refresh_token)
        self.assertIn("refresh_token_invalid", candidate.warnings)

    def test_email_fallback_order(self) -> None:
        cred = _parse(
            ImportKind.SUB2API,
            {
                "email": "root@example.test",
                "credentials": {
                    "access_token": TOKEN,
                    "email": "cred@example.test",
                },
                "extra": {"email": "extra@example.test"},
            },
        )
        self.assertEqual(
            cred.candidates[0].candidate.email, "cred@example.test"
        )

        root = _parse(
            ImportKind.SUB2API,
            {
                "access_token": TOKEN,
                "email": "root@example.test",
                "extra": {"email": "extra@example.test"},
            },
        )
        self.assertEqual(root.candidates[0].candidate.email, "root@example.test")

        extra = _parse(
            ImportKind.SUB2API,
            {"access_token": TOKEN, "extra": {"email": "extra@example.test"}},
        )
        self.assertEqual(extra.candidates[0].candidate.email, "extra@example.test")

    def test_invalid_credentials_email_does_not_fall_back(self) -> None:
        result = _parse(
            ImportKind.SUB2API,
            {
                "access_token": TOKEN,
                "email": "root@example.test",
                "credentials": {"access_token": TOKEN, "email": "not-an-email"},
                "extra": {"email": "extra@example.test"},
            },
        )
        candidate = result.candidates[0]
        self.assertIsNone(candidate.candidate.email)
        self.assertIn("email_invalid", candidate.warnings)


class ValidationAndWarningTests(unittest.TestCase):
    def test_missing_or_invalid_core_token_is_invalid(self) -> None:
        missing = _parse(ImportKind.CPA, {"credentials": {"refresh_token": REFRESH}})
        self.assertEqual(missing.valid_count, 0)
        self.assertEqual(missing.invalid[0].code, "missing_access_token")

        for value in (None, 123, "", "   ", ["x"]):
            with self.subTest(value=value):
                invalid = _parse(
                    ImportKind.CPA,
                    {"access_token": value, "refresh_token": REFRESH},
                )
                self.assertEqual(invalid.valid_count, 0)
                self.assertEqual(
                    invalid.invalid[0].code, "invalid_access_token"
                )
                self.assertEqual(invalid.candidates, ())

    def test_optional_field_anomalies_drop_with_fixed_warnings(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "refresh_token": 123,
                "id_token": "",
                "email": "not-an-email",
                "password": ["SENSITIVE"],
                "account_id": "",
                "plan_type": None,
                "disabled": "true",
            },
        )
        self.assertEqual(result.valid_count, 1)
        candidate = result.candidates[0]
        self.assertIsNone(candidate.candidate.refresh_token)
        self.assertIsNone(candidate.candidate.id_token)
        self.assertIsNone(candidate.candidate.email)
        self.assertIsNone(candidate.candidate.password)
        self.assertIsNone(candidate.candidate.account_id)
        self.assertIsNone(candidate.candidate.plan_type)
        self.assertFalse(candidate.candidate.disabled)
        self.assertEqual(
            set(candidate.warnings),
            {
                "refresh_token_invalid",
                "id_token_invalid",
                "email_invalid",
                "password_invalid",
                "account_id_invalid",
                "plan_type_invalid",
                "disabled_not_bool",
            },
        )
        self.assertNotIn("SENSITIVE", repr(result))

    def test_disabled_accepts_real_bool_only(self) -> None:
        for value, expected in ((True, True), (False, False), (1, False), ("false", False)):
            with self.subTest(value=value):
                result = _parse(
                    ImportKind.CPA,
                    {"access_token": TOKEN, "disabled": value},
                )
                self.assertIs(result.candidates[0].candidate.disabled, expected)

    def test_unknown_status_and_sub_are_ignored(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "status": "SENSITIVE-STATUS",
                "sub": "SENSITIVE-SUB",
                "jwt_sub": "SENSITIVE-JWT-SUB",
                "token": "SENSITIVE-TOKEN",
                "auth": "SENSITIVE-AUTH",
                "key": "SENSITIVE-KEY",
                "session": "SENSITIVE-SESSION",
                "cookie": "SENSITIVE-COOKIE",
            },
        )
        candidate = result.candidates[0]
        self.assertEqual(candidate.candidate.access_token, TOKEN)
        self.assertFalse(hasattr(candidate.candidate, "status"))
        self.assertFalse(hasattr(candidate.candidate, "sub"))
        self.assertFalse(hasattr(candidate.candidate, "jwt_sub"))
        self.assertIn("status_ignored", candidate.warnings)
        self.assertIn("jwt_sub_ignored", candidate.warnings)
        self.assertGreaterEqual(candidate.discarded_field_count, 6)
        self.assertNotIn("SENSITIVE", repr(result))

    def test_guess_fields_alone_are_not_candidates(self) -> None:
        result = _parse(
            ImportKind.GENERIC_JSON,
            {
                "token": "SENSITIVE-TOKEN",
                "auth": "SENSITIVE-AUTH",
                "key": "SENSITIVE-KEY",
                "session": "SENSITIVE-SESSION",
                "cookie": "SENSITIVE-COOKIE",
            },
        )
        self.assertEqual(result.total_count, 0)
        self.assertNotIn("SENSITIVE", repr(result))


class DiscardAndAllKindsTests(unittest.TestCase):
    def test_non_mapping_credentials_counted_and_not_used(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {"access_token": TOKEN, "credentials": "SENSITIVE-RAW-CREDENTIALS"},
        )
        candidate = result.candidates[0]
        self.assertEqual(candidate.candidate.access_token, TOKEN)
        self.assertIn("credentials_ignored", candidate.warnings)
        self.assertIn("credentials", candidate.discarded_categories)
        self.assertEqual(candidate.discarded_field_count, 1)
        self.assertNotIn("SENSITIVE", repr(result))

    def test_same_container_alias_override_counted(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "accessToken": "SENSITIVE-SHADOWED-TOKEN",
                "email": EMAIL,
                "password": PASSWORD,
            },
        )
        candidate = result.candidates[0]
        self.assertEqual(candidate.candidate.access_token, TOKEN)
        self.assertIn("duplicate_alias", candidate.discarded_categories)
        self.assertEqual(candidate.discarded_field_count, 1)
        self.assertNotIn("SENSITIVE", repr(result))

    def test_nested_credentials_alias_override_counted(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "credentials": {
                    "access_token": CRED_TOKEN,
                    "accessToken": "SENSITIVE-SHADOWED",
                }
            },
        )
        candidate = result.candidates[0]
        self.assertEqual(candidate.candidate.access_token, CRED_TOKEN)
        self.assertIn("duplicate_alias", candidate.discarded_categories)
        self.assertEqual(candidate.discarded_field_count, 1)
        self.assertNotIn("SENSITIVE", repr(result))

    def test_cpa_known_extra_fields_counted_not_saved(self) -> None:
        result = _parse(
            ImportKind.CPA,
            {
                "access_token": TOKEN,
                "expired": "SENSITIVE-EXPIRED",
                "last_refresh": "SENSITIVE-REFRESH",
                "high_quota": "SENSITIVE-HIGH",
                "type": "SENSITIVE-TYPE",
                "email_client_id": "SENSITIVE-CLIENT",
                "email_refresh_token": "SENSITIVE-EMAIL-REFRESH",
            },
        )
        candidate = result.candidates[0]
        self.assertEqual(
            candidate.discarded_categories,
            (
                "email_client_id",
                "email_refresh_token",
                "expired",
                "high_quota",
                "last_refresh",
                "type",
            ),
        )
        self.assertEqual(candidate.discarded_field_count, 6)
        self.assertNotIn("SENSITIVE", repr(result))
        self.assertNotIn("SENSITIVE", repr(candidate.candidate))

    def test_all_six_import_kinds(self) -> None:
        payload = _json({"access_token": TOKEN, "email": EMAIL})
        cases = (
            (ImportKind.CPA, SourceType.CPA),
            (ImportKind.SUB2API, SourceType.SUB2API),
            (ImportKind.GENERIC_JSON, SourceType.GENERIC_JSON),
            (ImportKind.SESSION, SourceType.SESSION),
            (ImportKind.CODEX, SourceType.CODEX),
        )
        for kind, source in cases:
            with self.subTest(kind=kind):
                result = parse_import(payload, kind)
                self.assertEqual(result.valid_count, 1)
                self.assertIs(result.candidates[0].source_type, source)

        txt = parse_import(f"{TOKEN}\n{TOKEN}-2\n".encode(), ImportKind.TXT)
        self.assertEqual(txt.valid_count, 2)
        self.assertIs(txt.candidates[0].source_type, SourceType.TXT)
        self.assertEqual(txt.candidates[0].candidate.refresh_token, None)

    def test_session_and_codex_accept_nested_credentials(self) -> None:
        for kind, source in (
            (ImportKind.SESSION, SourceType.SESSION),
            (ImportKind.CODEX, SourceType.CODEX),
        ):
            with self.subTest(kind=kind):
                result = _parse(
                    kind,
                    {"data": [{"credentials": {"access_token": TOKEN}}]},
                )
                self.assertEqual(result.valid_count, 1)
                self.assertIs(result.candidates[0].source_type, source)


class TxtImportTests(unittest.TestCase):
    def test_non_empty_lines_only(self) -> None:
        result = parse_import(
            b"\xef\xbb\xbffake-token-1\r\n\r\n  fake-token-2  \n",
            ImportKind.TXT,
        )
        self.assertEqual(result.valid_count, 2)
        self.assertEqual(result.skipped, 1)
        self.assertEqual(
            [item.candidate.access_token for item in result.candidates],
            ["fake-token-1", "fake-token-2"],
        )

    def test_line_with_whitespace_is_invalid_not_guessed(self) -> None:
        result = parse_import(b"fake token\nvalid-token\n", ImportKind.TXT)
        self.assertEqual(result.valid_count, 1)
        self.assertEqual(result.invalid_count, 1)
        self.assertEqual(result.invalid[0].code, "invalid_access_token")

    def test_candidate_limit_hard(self) -> None:
        data = "\n".join(f"fake-token-{i}" for i in range(MAX_CANDIDATES + 1))
        with self.assertRaises(ImportFailure) as ctx:
            parse_import(data.encode(), ImportKind.TXT)
        self.assertEqual(ctx.exception.code, "candidate_limit_exceeded")

        exact = "\n".join(f"fake-token-{i}" for i in range(MAX_CANDIDATES))
        result = parse_import(exact.encode(), ImportKind.TXT)
        self.assertEqual(result.valid_count, MAX_CANDIDATES)

    def test_tightened_limit(self) -> None:
        with self.assertRaises(ImportFailure) as ctx:
            parse_import(
                b"one\ntwo\nthree\n",
                ImportKind.TXT,
                limits=ImportLimits(max_candidates=2),
            )
        self.assertEqual(ctx.exception.code, "candidate_limit_exceeded")

    def test_preview_has_no_token(self) -> None:
        token = "fake-preview-token"
        result = parse_import(token.encode(), ImportKind.TXT)
        self.assertNotIn(token, repr(result))
        self.assertNotIn(token, repr(result.preview_records))


class PackageBoundaryTests(unittest.TestCase):
    def test_no_http_network_or_io_imports(self) -> None:
        sources = {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted(PACKAGE_DIR.glob("*.py"))
        }
        self.assertEqual(
            set(sources),
            {
                "__init__.py",
                "models.py",
                "extractor.py",
                "adapters.py",
                "staging.py",
                "service.py",
                "remote.py",
            },
        )
        for name, source in sources.items():
            with self.subTest(module=name):
                self.assertIsNone(FORBIDDEN_IMPORT.search(source))
                self.assertNotIn("importlib", source)
                self.assertNotIn("__import__", source)
                self.assertNotIn("accountFile", source)
                self.assertNotIn("print(", source)
                self.assertNotIn("import logging", source)


if __name__ == "__main__":
    unittest.main()
