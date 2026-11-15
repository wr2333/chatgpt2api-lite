"""app/accounts 包的边界静态检查：无 HTTP/网络/动态导入/真实样本引用。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "app" / "accounts"

FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(fastapi|starlette|httpx|requests|urllib(?!\.parse)|urllib3|aiohttp|http|socket|ssl|"
    r"flask|litestar|werkzeug|uvicorn)\b",
    re.MULTILINE,
)


def _sources() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE_DIR.glob("*.py"))
    }


class AccountsPackageBoundaryTests(unittest.TestCase):
    def test_package_has_expected_modules(self) -> None:
        self.assertEqual(
            set(_sources()),
            {"__init__.py", "jwt.py", "models.py", "repository.py", "service.py"},
        )

    def test_no_http_network_or_request_library_imports(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertIsNone(FORBIDDEN_IMPORT.search(source))

    def test_no_dynamic_imports_or_real_sample_references(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertNotIn("importlib", source)
                self.assertNotIn("__import__", source)
                self.assertNotIn("accountFile", source)

    def test_repository_never_holds_keys_or_decrypts(self) -> None:
        source = _sources()["repository.py"]
        self.assertNotIn("decrypt", source)
        self.assertNotIn("sealed_digest", source)
        self.assertNotIn("FieldCipher", source)
        self.assertNotIn("app.security.keys", source)

    def test_no_logging_or_print_in_package(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertNotIn("import logging", source)
                self.assertNotIn("print(", source)

    def test_jwt_module_has_no_logging_or_output(self) -> None:
        source = _sources()["jwt.py"]
        self.assertNotIn("logging", source)
        self.assertNotIn("print(", source)

    def test_no_route_registration_in_package(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertNotIn("@app.", source)
                self.assertNotIn("APIRouter", source)
                self.assertNotIn("add_api_route", source)
                self.assertNotIn("include_router", source)


if __name__ == "__main__":
    unittest.main()
