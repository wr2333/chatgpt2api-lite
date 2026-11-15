from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from app import readiness
from app.config import Paths
from tests.support import bootstrap_for_tests


class ReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")

    def test_missing_database_fails_without_side_effects(self) -> None:
        checks = readiness.run_checks(self.paths)
        by_name = {c.name: c for c in checks}
        self.assertFalse(by_name["db:integrity"].ok)
        # 不生成密钥、不创建数据库
        self.assertFalse(self.paths.secrets_dir.exists())
        self.assertFalse(self.paths.db_path.exists())

    def test_main_exit_code_and_safe_summary(self) -> None:
        env = {"APP_DATA_DIR": str(self.paths.data_dir), "APP_UID": "10001", "APP_GID": "10001"}
        stream = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False), redirect_stdout(stream):
            code = readiness.main([])
        output = stream.getvalue()
        self.assertNotEqual(code, 0)
        self.assertIn("readiness: FAILED", output)
        self.assertIn("数据库文件不存在", output)
        self.assertNotIn("BEGIN", output)

    @unittest.skipUnless(os.name == "posix", "POSIX 权限语义")
    def test_all_checks_pass_on_initialised_data_dir(self) -> None:
        bootstrap_for_tests(self.paths)
        checks = readiness.run_checks(self.paths, uid=os.geteuid(), gid=os.getegid())
        failing = [f"{c.name}:{c.detail}" for c in checks if not c.ok]
        self.assertEqual(failing, [])

    def test_initialised_dir_does_not_create_business_rows(self) -> None:
        bootstrap_for_tests(self.paths)
        checks = readiness.run_checks(self.paths)
        self.assertTrue({c.name for c in checks} >= {"db:integrity"})
        from app import db

        with db.open_db(self.paths.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM app_meta").fetchone()[0], 0)
            versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations")]
        self.assertEqual(versions, [1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13])

    def test_readiness_creates_no_probe_files(self) -> None:
        bootstrap_for_tests(self.paths)

        def snapshot() -> set[str]:
            return {
                p.relative_to(self.paths.data_dir).as_posix()
                for p in self.paths.data_dir.rglob("*")
            }

        before = snapshot()
        posix = os.name == "posix"
        readiness.run_checks(
            self.paths,
            uid=os.geteuid() if posix else None,
            gid=os.getegid() if posix else None,
        )
        after = snapshot()
        # SQLite 只读打开 WAL 库时自身会产生 -wal/-shm（非本模块创建的临时文件）
        sqlite_sidecars = {"db/app.sqlite3-wal", "db/app.sqlite3-shm"}
        self.assertEqual(after - sqlite_sidecars, before)
        self.assertEqual([name for name in after if "probe" in name.lower()], [])
        self.assertEqual([name for name in after if name.endswith((".tmp", ".readiness"))], [])

    @unittest.skipUnless(os.name == "posix", "POSIX 权限位语义")
    def test_directory_check_does_not_write(self) -> None:
        bootstrap_for_tests(self.paths)
        os.chmod(self.paths.backup_dir, 0o500)
        self.addCleanup(os.chmod, self.paths.backup_dir, 0o750)
        checks = {c.name: c for c in readiness.check_directories(self.paths)}
        self.assertFalse(checks["dir:backup"].ok)
        self.assertEqual(list(self.paths.backup_dir.iterdir()), [])

    def test_readiness_migration_check_reports_missing_schema_table(self) -> None:
        self.paths.db_dir.mkdir(parents=True)
        self.paths.db_path.touch()  # 空库，无 schema_migrations
        check = readiness.check_migrations(self.paths)
        self.assertFalse(check.ok)
        self.assertIn("schema_migrations", check.detail)
        from app import db

        with db.open_db(self.paths.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
        self.assertIsNone(row)

    def test_readiness_reports_migration_version_mismatch(self) -> None:
        bootstrap_for_tests(self.paths)
        mismatch_dir = Path(self._tmp.name) / "future"
        mismatch_dir.mkdir()
        (mismatch_dir / "0003_future.sql").write_text("SELECT 1;", encoding="utf-8")
        with mock.patch.object(readiness.migrate, "MIGRATIONS_DIR", mismatch_dir):
            with mock.patch.object(readiness.migrate, "latest_version", return_value=14):
                check = readiness.check_migrations(self.paths)
        self.assertFalse(check.ok)
        self.assertIn("需运行迁移", check.detail)


if __name__ == "__main__":
    unittest.main()
