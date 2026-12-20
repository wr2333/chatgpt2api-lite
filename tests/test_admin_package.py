"""app.admin 静态边界：核心无 HTTP/网络/线程/async/日志；路由仅显式白名单。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
ADMIN_DIR = APP_DIR / "admin"
PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
MAIN_SOURCE = APP_DIR / "main.py"
MIGRATION = APP_DIR / "migrations" / "0005_admin.sql"

CORE_FILENAMES = frozenset(
    {"__init__.py", "models.py", "passwords.py", "repository.py", "service.py", "initial.py"}
)

FORBIDDEN_PATTERNS = {
    "fastapi": r"\bfastapi\b",
    "starlette": r"\bstarlette\b",
    "jinja": r"\bjinja2?\b",
    "httpx": r"\bhttpx\b",
    "requests": r"\brequests\b",
    "urllib": r"\burllib\b",
    "socket": r"\bsocket\b",
    "network": r"\bhttp\.client\b|\baiohttp\b|\bwebsocket",
    "asyncio": r"\basyncio\b",
    "async": r"\basync\s+def\b|\bawait\b",
    "threading": r"\bthreading\b|\bthread\b",
    "multiprocessing": r"\bmultiprocessing\b",
    "subprocess": r"\bsubprocess\b",
    "logging": r"\blogging\b",
    "print": r"(?<![\w.])print\s*\(",
    "account_file": r"accountFile",
    "environ": r"\bos\.environ\b",
    "account_service": r"AccountService|read_temporary_credentials",
    "http_response": r"\bResponse\b|\bCookie\b|Set-Cookie|StaticFiles",
}


class AdminPackageBoundaryTests(unittest.TestCase):
    def _admin_sources(self) -> list[Path]:
        return sorted(ADMIN_DIR.glob("*.py"))

    def _core_sources(self) -> list[Path]:
        return [path for path in self._admin_sources() if path.name in CORE_FILENAMES]

    def test_admin_sources_exist(self) -> None:
        names = {path.name for path in self._admin_sources()}
        self.assertLessEqual(CORE_FILENAMES | {"routes.py"}, names)

    def test_router_registers_only_the_fixed_admin_decorators(self) -> None:
        source = (ADMIN_DIR / "routes.py").read_text(encoding="utf-8")
        decorators = [line for line in source.splitlines() if line.startswith("@router.")]
        self.assertEqual(
            decorators,
            [
                '@router.get("/")',
                '@router.get("/admin/login")',
                '@router.post("/admin/login")',
                '@router.post("/admin/logout")',
                '@router.get("/admin/password")',
                '@router.post("/admin/password")',
                '@router.get("/admin/settings")',
                '@router.post("/admin/settings/api-keys")',
                '@router.post("/admin/settings/api-keys/{key_id}/revoke")',
                '@router.post("/admin/settings/runtime")',
                '@router.get("/admin/accounts")',
                '@router.get("/admin/accounts/import")',
                '@router.post("/admin/accounts/import")',
                '@router.post("/admin/accounts/import/confirm")',
                '@router.post("/admin/accounts/import/cancel")',
                '@router.post("/admin/accounts/{account_id}/enable")',
                '@router.post("/admin/accounts/{account_id}/disable")',
                '@router.get("/admin/accounts/{account_id}/credentials")',
                '@router.post("/admin/accounts/{account_id}/credentials")',
                '@router.post("/admin/accounts/batch-enable")',
                '@router.post("/admin/accounts/batch-delete")',
                '@router.post("/admin/accounts/batch-disable")',
                '@router.post("/admin/accounts/refresh")',
                '@router.get("/admin/accounts/password-login/progress")',
                '@router.get("/admin/accounts/refresh/progress")',
                '@router.post("/admin/accounts/export")',
                '@router.post("/admin/accounts/{account_id}/refresh")',
                '@router.post("/admin/accounts/{account_id}/delete")',
                '@router.get("/admin/images")',
                '@router.get("/admin/images/{image_id}/content")',
                '@router.post("/admin/images/{image_id}/download")',
                '@router.post("/admin/images/{image_id}/delete")',
                '@router.post("/admin/images/batch-delete")',
                '@router.get("/admin/images/{image_id}/thumbnail")',
                '@router.post("/admin/images/zip")',
                '@router.post("/admin/images/compress")',
                '@router.get("/admin/logs")',
                '@router.post("/admin/accounts/password-login")',
                '@router.post("/admin/accounts/{account_id}/password-login")',
                '@router.post("/admin/accounts/import/remote")',
                '@router.get("/admin/accounts/import/browser")',
                '@router.post("/admin/accounts/import/browser")',
                '@router.post("/admin/accounts/import/oauth/start")',
                '@router.post("/admin/accounts/import/oauth/finish")',
                '@router.get("/admin/sources")',
                '@router.post("/admin/sources")',
                '@router.post("/admin/sources/{source_id}/delete")',
                '@router.post("/admin/sources/{source_id}/fetch")',
                '@router.post("/admin/sources/{source_id}/import")',
                '@router.get("/admin/sources/progress")',
            ],
        )
        for forbidden in (
            "@router.put",
            "@router.patch",
            "@router.delete",
            "@router.head",
            "@router.options",
            "include_router",
            "add_api_route",
            "add_route",
        ):
            self.assertNotIn(forbidden, source)
        for forbidden in (
            "/v1",
            "/media",
            "/health",
            "/chat",
            "/responses",
            "/anthropic",
            "text/event-stream",
            "EventSource",
            "SSE",
            "WebSocket",
        ):
            self.assertNotIn(forbidden, source)
        # /static 只由 main 的 StaticFiles mount 提供，router 不注册。
        self.assertNotIn('"/static', source)

    def test_core_has_no_forbidden_imports_or_keywords(self) -> None:
        for path in self._core_sources():
            source = path.read_text(encoding="utf-8")
            for name, pattern in FORBIDDEN_PATTERNS.items():
                with self.subTest(file=path.name, forbidden=name):
                    self.assertIsNone(
                        re.search(pattern, source, flags=re.IGNORECASE),
                        msg=f"{path.name} contains {name}",
                    )

    def test_pyproject_declares_admin_package(self) -> None:
        source = PYPROJECT.read_text(encoding="utf-8")
        self.assertIn('"app.admin"', source)

    def test_pyproject_declares_runtime_settings_package(self) -> None:
        source = PYPROJECT.read_text(encoding="utf-8")
        self.assertIn('"app.runtime_settings"', source)
        self.assertIn('"app.admin"', source)

    def test_main_only_wires_admin_router_and_static(self) -> None:
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn("from app.admin.routes import router as admin_router", source)
        self.assertIn("application.include_router(admin_router)", source)
        self.assertIn('application.mount("/static", StaticFiles(', source)
        # Phase 4D：追加且仅追加对外 API router（main 不内联任何路由）。
        self.assertIn("from app.api.routes import router as api_router", source)
        self.assertIn("application.include_router(api_router)", source)
        # Phase 5B：追加且仅追加公开媒体 router。
        self.assertIn("from app.media.routes import router as media_router", source)
        self.assertIn("application.include_router(media_router)", source)
        self.assertIn("from app.api.tasks import router as tasks_router", source)
        self.assertIn("application.include_router(tasks_router)", source)
        self.assertEqual(source.count("include_router("), 4)
        self.assertEqual(source.count(".mount("), 1)
        self.assertIsNone(
            re.search(
                r"@[A-Za-z_][A-Za-z0-9_]*\.(get|post|put|patch|delete)\(",
                source,
            )
        )

    def test_migration_does_not_touch_audit_log_or_old_tables(self) -> None:
        source = MIGRATION.read_text(encoding="utf-8").lower()
        for statement in (
            "insert into audit_log",
            "update audit_log",
            "delete from audit_log",
            "alter table audit_log",
            "drop table audit_log",
            "create table audit_log",
        ):
            self.assertNotIn(statement, source)
        self.assertNotIn("alter table", source)
        self.assertNotIn("create table api_keys", source)
        self.assertNotIn("accountFile".lower(), source)

    def test_initial_file_is_fixed_and_not_account_file(self) -> None:
        from app.admin import models
        from app.config import ADMIN_INITIAL_PASSWORD_FILENAME, Paths

        self.assertEqual(models.ADMIN_INITIAL_PASSWORD_FILENAME, "admin-initial-password.txt")
        self.assertEqual(ADMIN_INITIAL_PASSWORD_FILENAME, models.ADMIN_INITIAL_PASSWORD_FILENAME)
        self.assertEqual(
            Paths.under("data").admin_initial_password_path.name,
            models.ADMIN_INITIAL_PASSWORD_FILENAME,
        )
        self.assertNotIn("accountFile", models.ADMIN_INITIAL_PASSWORD_FILENAME)

    def test_password_defaults_are_fixed_and_not_environment_driven(self) -> None:
        from app.admin import passwords

        source = (ADMIN_DIR / "passwords.py").read_text(encoding="utf-8")
        self.assertEqual(passwords.DEFAULT_ITERATIONS, 600_000)
        self.assertNotIn("environ", source)
        self.assertNotIn("600_000", source.replace("DEFAULT_ITERATIONS = 600_000", ""))


if __name__ == "__main__":
    unittest.main()
