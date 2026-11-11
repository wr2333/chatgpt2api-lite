"""app/oauth 包边界：无 HTTP/网络/路由/日志/明文样本引用。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "app" / "oauth"

# 允许 urllib.parse（纯解析）；禁止一切网络客户端/请求库/HTTP 框架。
FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(fastapi|starlette|httpx|requests|urllib3|aiohttp|flask|litestar|werkzeug|"
    r"uvicorn|socket|ssl|http)\b"
    r"|^\s*(?:from|import)\s+urllib\.(?:request|error)\b"
    r"|^\s*from\s+urllib\s+import\s+.*\b(?:request|error)\b",
    re.MULTILINE,
)


def _sources(directory: Path) -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(directory.glob("*.py"))
    }


class OAuthPackageBoundaryTests(unittest.TestCase):
    def test_package_has_expected_modules(self) -> None:
        self.assertEqual(
            set(_sources(PACKAGE_DIR)),
            {"__init__.py", "models.py", "parser.py", "pkce.py", "repository.py", "service.py"},
        )

    def test_no_http_network_or_request_library_imports(self) -> None:
        for name, source in _sources(PACKAGE_DIR).items():
            with self.subTest(module=name):
                self.assertIsNone(FORBIDDEN_IMPORT.search(source), msg=name)

    def test_no_route_registration(self) -> None:
        for name, source in _sources(PACKAGE_DIR).items():
            with self.subTest(module=name):
                for marker in (
                    "@app.",
                    "APIRouter",
                    "add_api_route",
                    "include_router",
                    "add_route",
                    "window.open",
                ):
                    self.assertNotIn(marker, source)

    def test_no_logging_print_or_dynamic_import(self) -> None:
        for name, source in _sources(PACKAGE_DIR).items():
            with self.subTest(module=name):
                self.assertNotIn("import logging", source)
                self.assertNotIn("print(", source)
                self.assertNotIn("importlib", source)
                self.assertNotIn("__import__", source)

    def test_no_real_sample_or_secret_references(self) -> None:
        for name, source in _sources(PACKAGE_DIR).items():
            with self.subTest(module=name):
                self.assertNotIn("accountFile", source)
                self.assertNotIn("client_secret", source)
                self.assertNotIn("OAUTH_CLIENT_SECRET", source)
                self.assertNotIn("code_verifier=", source)

    def test_repository_holds_no_keys_and_never_decrypts(self) -> None:
        source = _sources(PACKAGE_DIR)["repository.py"]
        for marker in ("decrypt", "sealed_digest", "FieldCipher", "app.security.keys"):
            self.assertNotIn(marker, source)

    def test_only_urllib_parse_is_used_from_urllib(self) -> None:
        for name, source in _sources(PACKAGE_DIR).items():
            with self.subTest(module=name):
                if "urllib" in source:
                    self.assertIn("urllib.parse", source)

    def test_config_module_never_reads_client_secret(self) -> None:
        source = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
        self.assertNotIn("OAUTH_CLIENT_SECRET", source)


if __name__ == "__main__":
    unittest.main()
