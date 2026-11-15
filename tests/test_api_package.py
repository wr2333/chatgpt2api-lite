"""app/api 包边界：core 无框架/路由/网络/日志/凭据；routes.py 是唯一 HTTP 接线。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "app" / "api"

# 精确文件白名单：core 文件不得 import 框架/DB/加密/网络；routes.py 是唯一例外。
CORE_FILENAMES = frozenset({"__init__.py", "auth.py", "errors.py", "multipart.py"})
PACKAGE_FILENAMES = CORE_FILENAMES | {"routes.py", "image_inputs.py", "tasks.py"}

FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(fastapi|starlette|httpx|requests|urllib|urllib3|aiohttp|http|socket|ssl|"
    r"flask|litestar|werkzeug|uvicorn|curl_cffi|asyncio|threading|concurrent)\b",
    re.MULTILINE,
)

# 每个 core 文件都必须彻底不出现的词汇（大小写无关，按子串匹配）。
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
    "accountservice",
    "adapter",
    "captcha",
    "browser",
    "proxy",
    "print",
    "logging",
)

# routes.py 允许的 import 目标（FastAPI/Starlette、既有 DB/加密/服务与纯标准库）。
ROUTE_ALLOWED_MODULES = frozenset(
    {
        "__future__",
        "asyncio",
        "base64",
        "contextlib",
        "threading",
        "json",
        "time",
        "typing",
        "fastapi",
        "fastapi.responses",
        "fastapi.concurrency",
        "app.api",
        "app.api.auth",
        "app.api.image_inputs",
        "app.api.errors",
        "app.api.multipart",
        "app.api_keys.service",
        "app.config",
        "app.db",
        "app.images",
        "app.images.catalog",
        "app.logs",
        "app.images.models",
        "app.images.tokens",
        "app.media.models",
        "app.security.aead",
        "app.upstream.errors",
        "app.upstream.gateway",
        "app.upstream.model_catalog",
        "app.upstream.models",
    }
)

ROUTE_FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(httpx|requests|urllib|urllib3|aiohttp|socket|ssl|"
    r"concurrent|multiprocessing|subprocess)\b",
    re.MULTILINE,
)

IMPORT_LINE = re.compile(r"^\s*(?:from|import)\s+([A-Za-z0-9_.]+)", re.MULTILINE)


def _sources() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE_DIR.glob("*.py"))
    }


def _core_sources() -> dict[str, str]:
    return {
        name: source
        for name, source in _sources().items()
        if name in CORE_FILENAMES
    }


def _imported_modules(source: str) -> set[str]:
    return set(IMPORT_LINE.findall(source))


class ApiPackageBoundaryTests(unittest.TestCase):
    def test_package_has_exact_file_whitelist(self) -> None:
        self.assertEqual(set(_sources()), PACKAGE_FILENAMES)

    def test_core_has_no_framework_network_or_concurrency_imports(self) -> None:
        for name, source in _core_sources().items():
            with self.subTest(module=name):
                self.assertIsNone(FORBIDDEN_IMPORT.search(source))

    def test_core_forbidden_vocabulary_absent(self) -> None:
        for name, source in _core_sources().items():
            lowered = source.lower()
            for token in FORBIDDEN_TOKENS:
                with self.subTest(module=name, token=token):
                    self.assertNotIn(token, lowered)

    def test_core_has_no_dynamic_import_or_code_execution(self) -> None:
        for name, source in _core_sources().items():
            with self.subTest(module=name):
                for marker in ("importlib", "__import__", "eval(", "exec("):
                    self.assertNotIn(marker, source)

    def test_core_has_no_credential_samples_or_db_access(self) -> None:
        for name, source in _core_sources().items():
            with self.subTest(module=name):
                for marker in (
                    "sqlite3",
                    "accountfile",
                    "password",
                    "BEGIN PRIVATE KEY",
                ):
                    self.assertNotIn(marker, source.lower())

    def test_core_has_no_file_or_process_io(self) -> None:
        for name, source in _core_sources().items():
            with self.subTest(module=name):
                for marker in ("open(", "pathlib", "subprocess", "os.system"):
                    self.assertNotIn(marker, source)

    def test_routes_imports_are_exactly_allowlisted(self) -> None:
        source = _sources()["routes.py"]
        imported = _imported_modules(source)
        self.assertTrue(imported)
        self.assertEqual(imported - ROUTE_ALLOWED_MODULES, set())
        self.assertIsNone(ROUTE_FORBIDDEN_IMPORT.search(source))

    def test_routes_never_imports_upstream_adapter_or_account_secrets(self) -> None:
        source = _sources()["routes.py"]
        for marker in (
            "app.images.adapter",
            "UnconfiguredImageAdapter",
            "UpstreamImageAdapter",
            "accountFile",
            "AccountService",
            "read_temporary_credentials",
        ):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, source)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
