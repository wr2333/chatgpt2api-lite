"""app/api_keys 包边界：无 HTTP/网络/路由/日志/真实样本/验证绕过。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "app" / "api_keys"

FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(fastapi|starlette|httpx|requests|urllib|urllib3|aiohttp|http|socket|ssl|"
    r"flask|litestar|werkzeug|uvicorn|curl_cffi)\b",
    re.MULTILINE,
)


def _sources() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE_DIR.glob("*.py"))
    }


class ApiKeysPackageBoundaryTests(unittest.TestCase):
    def test_package_has_expected_modules(self) -> None:
        self.assertEqual(
            set(_sources()),
            {"__init__.py", "models.py", "repository.py", "service.py"},
        )

    def test_no_http_network_or_request_library_imports(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertIsNone(FORBIDDEN_IMPORT.search(source))

    def test_no_route_registration_or_framework_hooks(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                for marker in (
                    "@app.",
                    "APIRouter",
                    "add_api_route",
                    "include_router",
                    "add_route",
                ):
                    self.assertNotIn(marker, source)

    def test_no_logging_print_or_dynamic_import(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertNotIn("import logging", source)
                self.assertNotIn("print(", source)
                self.assertNotIn("importlib", source)
                self.assertNotIn("__import__", source)

    def test_no_real_sample_or_credential_reading_references(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertNotIn("accountFile", source)
                self.assertNotIn("read_temporary_credentials", source)
                self.assertNotIn("decrypt", source)
                for marker in (
                    "captcha",
                    "turnstile",
                    "pow",
                    "mfa",
                    "user-agent",
                    "tls_fingerprint",
                ):
                    self.assertNotIn(marker, source.lower())

    def test_repository_never_holds_keys_or_hashes_locally(self) -> None:
        source = _sources()["repository.py"]
        for marker in (
            "sealed_digest",
            "FieldCipher",
            "app.security.keys",
            "import secrets",
            "token_urlsafe",
        ):
            self.assertNotIn(marker, source)

    def test_only_service_generates_tokens(self) -> None:
        sources = _sources()
        self.assertIn("import secrets", sources["service.py"])
        self.assertNotIn("import secrets", sources["models.py"])
        self.assertNotIn("import secrets", sources["repository.py"])

    def test_no_browser_or_verification_bypass_modules(self) -> None:
        self.assertFalse((PACKAGE_DIR / "browser.py").exists())
        self.assertFalse((PACKAGE_DIR / "captcha.py").exists())
        self.assertFalse((ROOT / "app" / "routes").exists())


if __name__ == "__main__":
    unittest.main()
