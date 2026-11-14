"""备份/恢复包的静态边界：无 HTTP/网络/凭据/危险删除，且不新增依赖。"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
BACKUP = APP / "backup"
SOURCES = (
    BACKUP / "__init__.py",
    BACKUP / "__main__.py",
    BACKUP / "models.py",
    BACKUP / "layout.py",
    BACKUP / "service.py",
    BACKUP / "cli.py",
)
CORE_SOURCES = (BACKUP / "models.py", BACKUP / "layout.py", BACKUP / "service.py")

FORBIDDEN_EVERYWHERE = (
    "httpx",
    "requests",
    "urllib",
    "socket",
    "aiohttp",
    "subprocess",
    "accountFile",
    "read_temporary_credentials",
    "decrypt_text",
    "FieldCipher",
    "app.accounts",
    "app.admin",
    "app.api",
    "field-encryption",
    "FIELD_ENCRYPTION",
    "asyncio",
    "Thread",
    "BackgroundTasks",
    "schedule",
)

FORBIDDEN_UNSAFE_DELETE = ("rmtree(", "rm -rf", "volume prune", "down -v", "shred")


class BackupPackageBoundaryTests(unittest.TestCase):
    def test_forbidden_markers_absent(self) -> None:
        for path in SOURCES:
            text = path.read_text(encoding="utf-8")
            for marker in FORBIDDEN_EVERYWHERE:
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_no_http_framework_in_core(self) -> None:
        for path in CORE_SOURCES:
            text = path.read_text(encoding="utf-8")
            for marker in ("fastapi", "starlette", "APIRouter", "@router", "mount("):
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_core_has_no_logging_or_print(self) -> None:
        for path in CORE_SOURCES:
            text = path.read_text(encoding="utf-8")
            for marker in ("logging", "print(", "logger"):
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_service_has_no_unbounded_delete(self) -> None:
        text = (BACKUP / "service.py").read_text(encoding="utf-8")
        for marker in FORBIDDEN_UNSAFE_DELETE:
            with self.subTest(marker=marker):
                self.assertNotIn(marker, text)
        self.assertIn("rollback", text)
        self.assertIn(".backup(", text)

    def test_snapshot_paths_confined_to_backup_dir(self) -> None:
        layout_text = (BACKUP / "layout.py").read_text(encoding="utf-8")
        self.assertIn("paths.backup_dir", layout_text)
        models_text = (BACKUP / "models.py").read_text(encoding="utf-8")
        self.assertIn("require_snapshot_name", models_text)
        self.assertIn("validate_media_path", models_text)

    def test_cli_requires_confirmation_and_maintenance_notice(self) -> None:
        text = (BACKUP / "cli.py").read_text(encoding="utf-8")
        self.assertIn("--confirm", text)
        self.assertIn("confirmation_required", text)
        self.assertIn("maintenance", text)
        self.assertNotIn("input(", text)

    def test_main_does_not_register_backup_routes(self) -> None:
        main = (APP / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("app.backup", main)
        self.assertNotIn("backup", main.lower())

    def test_package_declared_without_new_dependencies(self) -> None:
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"app.backup"', pyproject)
        for forbidden in ("boto3", "sqlite-utils", "paramiko", "google-cloud"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, pyproject.lower())

    def test_no_migration_or_secrets_touched(self) -> None:
        """备份切片不新增迁移、不 import 密钥/初始密码模块。"""
        for path in SOURCES:
            text = path.read_text(encoding="utf-8")
            for marker in ("app.security", "app.admin.initial", "migrations/"):
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
