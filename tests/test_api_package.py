"""app/api 包边界：无框架/路由/网络/日志/凭据样本与动态导入。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "app" / "api"

FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(fastapi|starlette|httpx|requests|urllib|urllib3|aiohttp|http|socket|ssl|"
    r"flask|litestar|werkzeug|uvicorn|curl_cffi|asyncio|threading|concurrent)\b",
    re.MULTILINE,
)

# 每个包都必须彻底不出现的词汇（大小写无关，按子串匹配）。
FORBIDDEN_TOKENS = (
    "fastapi",
    "apirouter",
    "starlette",
    "router",
    "route",
    "socket",
    "httpx",
    "requests",
    "urllib",
    "threading",
    "asyncio",
    "accountfile",
    "captcha",
    "browser",
    "proxy",
    "print",
    "logging",
)


def _sources() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE_DIR.glob("*.py"))
    }


class ApiPackageBoundaryTests(unittest.TestCase):
    def test_package_has_expected_modules(self) -> None:
        self.assertEqual(
            set(_sources()), {"__init__.py", "auth.py", "errors.py"}
        )

    def test_no_framework_network_or_concurrency_imports(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertIsNone(FORBIDDEN_IMPORT.search(source))

    def test_forbidden_vocabulary_absent(self) -> None:
        for name, source in _sources().items():
            lowered = source.lower()
            for token in FORBIDDEN_TOKENS:
                with self.subTest(module=name, token=token):
                    self.assertNotIn(token, lowered)

    def test_no_dynamic_import_or_code_execution(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                for marker in ("importlib", "__import__", "eval(", "exec("):
                    self.assertNotIn(marker, source)

    def test_no_credential_samples_or_db_access(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                for marker in (
                    "sqlite3",
                    "accountfile",
                    "password",
                    "BEGIN PRIVATE KEY",
                ):
                    self.assertNotIn(marker, source.lower())

    def test_no_file_or_process_io(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                for marker in ("open(", "pathlib", "subprocess", "os.system"):
                    self.assertNotIn(marker, source)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
