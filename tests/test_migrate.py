from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db, migrate


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(row[0]) for row in rows}


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "db" / "app.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def test_pragmas(self) -> None:
        with db.open_db(self.db_path) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)

    def test_migrations_are_idempotent(self) -> None:
        with db.open_db(self.db_path) as conn:
            first = migrate.run_migrations(conn)
            second = migrate.run_migrations(conn)
            state = migrate.state(conn)
            rows = conn.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version"
            ).fetchall()

        self.assertEqual(first, (1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13))
        self.assertEqual(second, ())
        self.assertEqual(state.applied, (1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13))
        self.assertEqual(state.current_version, 13)
        self.assertTrue(state.up_to_date)
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [
                (1, "init"),
                (2, "accounts"),
                (3, "oauth_sessions"),
                (4, "api_keys"),
                (5, "admin"),
                (6, "images"),
                (8, "account_operations"),
                (9, "image_tags"),
                (10, "call_logs"),
                (11, "image_tasks"),
                (12, "remote_sources"),
                (13, "drop_image_download_tokens"),
            ],
        )

    def test_phase0_only_migrations_have_no_business_tables(self) -> None:
        # 只复制 0001 到临时目录，断言 Phase 0 基础库本身不含任何业务表。
        migrations_dir = Path(self._tmp.name) / "phase0_migrations"
        migrations_dir.mkdir()
        shutil.copyfile(
            migrate.MIGRATIONS_DIR / "0001_init.sql",
            migrations_dir / "0001_init.sql",
        )
        with db.open_db(self.db_path) as conn:
            applied = migrate.run_migrations(conn, migrations_dir)
            tables = _table_names(conn)

        self.assertEqual(applied, (1,))
        self.assertLessEqual({"app_meta", "settings", "schema_migrations"}, tables)
        for forbidden in (
            "accounts",
            "account_secrets",
            "images",
            "api_keys",
            "oauth_sessions",
            "import_sessions",
            "audit_log",
        ):
            self.assertNotIn(forbidden, tables)

    def test_all_migrations_include_phase1_business_tables(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            tables = _table_names(conn)
        self.assertLessEqual(
            {"accounts", "account_secrets", "audit_log"},
            tables,
        )

    def test_settings_table_accepts_row(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            conn.execute(
                "INSERT INTO settings (key, value_json) VALUES (?, ?)", ("k", "null")
            )
            conn.execute("INSERT INTO app_meta (key, value) VALUES (?, ?)", ("phase", "0"))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM app_meta").fetchone()[0], 1)

    def test_failed_migration_rolls_back_version_row(self) -> None:
        migrations_dir = Path(self._tmp.name) / "migrations"
        migrations_dir.mkdir()
        (migrations_dir / "0001_broken.sql").write_text(
            "CREATE TABLE ok_table (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE broken_table (id INTEGER PRIMARY KEY, ;\n",
            encoding="utf-8",
        )
        with db.open_db(self.db_path) as conn:
            with self.assertRaises(migrate.MigrationError):
                migrate.run_migrations(conn, migrations_dir)
            self.assertEqual(migrate.applied_versions(conn), ())
            self.assertNotIn("ok_table", _table_names(conn))

    def test_read_only_state_never_runs_ddl(self) -> None:
        class NoDdlConnection:
            """包装连接：任何 executescript（DDL 入口）调用都记录并报错。"""

            def __init__(self, conn: sqlite3.Connection) -> None:
                self._conn = conn
                self.scripts: list[str] = []

            def executescript(self, script: str) -> None:
                self.scripts.append(script)
                raise AssertionError("只读状态读取不得执行 DDL")

            def __getattr__(self, name: str) -> object:
                return getattr(self._conn, name)

        with db.open_db(self.db_path) as conn:
            guarded = NoDdlConnection(conn)
            with self.assertRaises(migrate.MigrationError) as ctx:
                migrate.state(guarded, read_only=True)  # type: ignore[arg-type]
            self.assertIn("schema_migrations", str(ctx.exception))
            self.assertEqual(guarded.scripts, [])
            self.assertNotIn("schema_migrations", _table_names(conn))

    def test_read_only_state_reads_applied_versions(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
        with db.open_db(self.db_path, read_only=True) as conn:
            state = migrate.state(conn, read_only=True)
            self.assertEqual(state.applied, (1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13))
            self.assertEqual(state.current_version, 13)
            self.assertTrue(state.up_to_date)

    def test_read_only_applied_versions_on_empty_db_raises_without_creating(self) -> None:
        # 先建空库文件（只读 URI 不能打开不存在的文件）
        self.db_path.touch()
        with db.open_db(self.db_path, read_only=True) as conn:
            with self.assertRaises(migrate.MigrationError) as ctx:
                migrate.applied_versions(conn, read_only=True)
            self.assertIn("schema_migrations", str(ctx.exception))
        with db.open_db(self.db_path) as conn:
            self.assertNotIn("schema_migrations", _table_names(conn))

    def test_retired_version_without_file_does_not_block(self) -> None:
        # 旧库已应用 0007（文件已退役删除），其余迁移仍可继续。
        migrations_dir = Path(self._tmp.name) / "migrations"
        migrations_dir.mkdir()
        for name in ("0001_init.sql", "0002_accounts.sql"):
            shutil.copyfile(migrate.MIGRATIONS_DIR / name, migrations_dir / name)
        with db.open_db(self.db_path) as conn:
            self.assertEqual(migrate.run_migrations(conn, migrations_dir), (1, 2))
            conn.execute(
                "CREATE TABLE image_download_tokens (id TEXT PRIMARY KEY)"
            )
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at)"
                " VALUES (7, 'image_download_tokens', '2026-01-01T00:00:00+00:00')"
            )
            (migrations_dir / "0008_next.sql").write_text(
                "SELECT 1;", encoding="utf-8"
            )
            self.assertEqual(migrate.run_migrations(conn, migrations_dir), (8,))
        self.assertEqual(migrate.RETIRED_VERSIONS, {7: "image_download_tokens"})

    def test_missing_migration_file_blocks(self) -> None:
        migrations_dir = Path(self._tmp.name) / "migrations"
        migrations_dir.mkdir()
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)  # 应用真实 0001
            with self.assertRaises(migrate.MigrationError):
                migrate.run_migrations(conn, migrations_dir)

    def test_discover_is_sorted_and_strict(self) -> None:
        migrations_dir = Path(self._tmp.name) / "migrations"
        migrations_dir.mkdir()
        (migrations_dir / "0002_second.sql").write_text("SELECT 1;", encoding="utf-8")
        (migrations_dir / "0001_first.sql").write_text("SELECT 1;", encoding="utf-8")
        self.assertEqual([m.version for m in migrate.discover_migrations(migrations_dir)], [1, 2])

        (migrations_dir / "bad-name.sql").write_text("SELECT 1;", encoding="utf-8")
        with self.assertRaises(migrate.MigrationError):
            migrate.discover_migrations(migrations_dir)


if __name__ == "__main__":
    unittest.main()
