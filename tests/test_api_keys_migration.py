"""0004_api_keys.sql：表/列/约束/索引，以及 audit_log 扩展时旧数据保留。"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db, migrate
from tests.test_api_keys_support import insert_api_key_row
from tests.test_accounts_support import insert_account_row

PHASE4_TABLE = "api_keys"


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(row[0]) for row in rows}


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")]


def _index_sql(conn: sqlite3.Connection, table: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT name, COALESCE(sql, '') FROM sqlite_master "
        "WHERE type='index' AND tbl_name = ?",
        (table,),
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


class ApiKeysMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "db" / "app.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _conn(self) -> sqlite3.Connection:
        conn = db.connect(self.db_path)
        self.addCleanup(conn.close)
        return conn

    def _migrated(self) -> sqlite3.Connection:
        conn = self._conn()
        migrate.run_migrations(conn)
        return conn

    def _phase3_dir(self) -> Path:
        target = self.root / "phase3_migrations"
        target.mkdir()
        for name in ("0001_init.sql", "0002_accounts.sql", "0003_oauth_sessions.sql"):
            shutil.copyfile(migrate.MIGRATIONS_DIR / name, target / name)
        return target

    def test_migration_chain_is_forward_only_and_idempotent(self) -> None:
        with db.open_db(self.db_path) as conn:
            first = migrate.run_migrations(conn)
            second = migrate.run_migrations(conn)
            state = migrate.state(conn)
            rows = conn.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version"
            ).fetchall()
            tables = _table_names(conn)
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
        self.assertIn(PHASE4_TABLE, tables)

    def test_phase0_only_dir_does_not_create_api_keys(self) -> None:
        phase0_dir = self.root / "phase0_migrations"
        phase0_dir.mkdir()
        shutil.copyfile(
            migrate.MIGRATIONS_DIR / "0001_init.sql",
            phase0_dir / "0001_init.sql",
        )
        with db.open_db(self.db_path) as conn:
            applied = migrate.run_migrations(conn, phase0_dir)
            self.assertEqual(applied, (1,))
            self.assertNotIn(PHASE4_TABLE, _table_names(conn))

    def test_columns_are_exact_and_contain_no_plaintext_key_column(self) -> None:
        conn = self._migrated()
        self.assertEqual(
            _columns(conn, PHASE4_TABLE),
            [
                "id",
                "key_hash",
                "prefix",
                "name",
                "created_at",
                "last_used_at",
                "revoked_at",
            ],
        )
        for forbidden in ("token", "key", "secret", "plaintext", "api_key"):
            self.assertNotIn(forbidden, _columns(conn, PHASE4_TABLE))

    def test_indexes_cover_hash_uniqueness_and_listing(self) -> None:
        conn = self._migrated()
        indexes = _index_sql(conn, PHASE4_TABLE)
        self.assertIn("idx_api_keys_key_hash_unique", indexes)
        self.assertIn("UNIQUE INDEX", indexes["idx_api_keys_key_hash_unique"])
        self.assertIn("(key_hash)", indexes["idx_api_keys_key_hash_unique"])
        self.assertIn("idx_api_keys_created_at", indexes)
        self.assertIn("(created_at)", indexes["idx_api_keys_created_at"])
        self.assertIn("idx_api_keys_revoked_at", indexes)
        self.assertIn("(revoked_at)", indexes["idx_api_keys_revoked_at"])

    def test_valid_row_is_accepted(self) -> None:
        conn = self._migrated()
        insert_api_key_row(conn)
        row = conn.execute("SELECT * FROM api_keys").fetchone()
        self.assertEqual(row["id"], "a" * 32)
        self.assertEqual(row["key_hash"], "b" * 64)
        self.assertIsNone(row["last_used_at"])
        self.assertIsNone(row["revoked_at"])

    def test_invalid_ids_hashes_and_prefixes_are_rejected(self) -> None:
        conn = self._migrated()
        cases = (
            {"id": "A" * 32},
            {"id": "a" * 31},
            {"id": "a" * 33},
            {"key_hash": "B" * 64},
            {"key_hash": "b" * 63},
            {"key_hash": "b" * 65},
            {"prefix": "sk-lite-abc"},
            {"prefix": "sk-lite-abcde"},
            {"prefix": "SK-lite-abcd"},
            {"prefix": "sk-other-abcd"},
            {"prefix": "sk-lite-ab!d"},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_api_key_row(conn, **kwargs)

    def test_prefix_format_accepts_all_urlsafe_characters(self) -> None:
        conn = self._migrated()
        for index, prefix in enumerate(
            ("sk-lite-aB9_", "sk-lite-_-_-", "sk-lite-0000")
        ):
            with self.subTest(prefix=prefix):
                insert_api_key_row(
                    conn, id=f"{index:032x}", key_hash=f"{index:064x}", prefix=prefix
                )

    def test_name_boundaries_and_control_characters(self) -> None:
        conn = self._migrated()
        # 64 字节 ASCII 与 21 个中文字符（63 字节）可接受
        insert_api_key_row(conn, id="1" * 32, key_hash="1" * 64, name="n" * 64)
        insert_api_key_row(conn, id="2" * 32, key_hash="2" * 64, name="中" * 21)
        for kwargs in (
            {"name": ""},
            {"name": "n" * 65},
            {"name": "中" * 22},
            {"name": "line\nbreak"},
            {"name": "tab\there"},
            {"name": "del\x7f"},
            {"name": "nul\x00byte"},
            {"name": None},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_api_key_row(
                        conn, id="3" * 32, key_hash="3" * 64, **kwargs
                    )

    def test_timestamp_order_and_types_are_enforced(self) -> None:
        conn = self._migrated()
        cases = (
            {"created_at": ""},
            {"last_used_at": "2024-12-31T23:59:59.000000Z"},
            {"last_used_at": ""},
            {"revoked_at": "2024-12-31T23:59:59.000000Z"},
            {"revoked_at": ""},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_api_key_row(conn, **kwargs)
        insert_api_key_row(
            conn,
            id="4" * 32,
            key_hash="4" * 64,
            last_used_at="2025-01-01T00:00:01.000000Z",
            revoked_at="2025-01-01T00:00:02.000000Z",
        )

    def test_not_null_columns_are_enforced(self) -> None:
        conn = self._migrated()
        for column in ("id", "key_hash", "prefix", "name", "created_at"):
            with self.subTest(column=column):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_api_key_row(conn, **{column: None})

    def test_key_hash_is_unique(self) -> None:
        conn = self._migrated()
        insert_api_key_row(conn, id="a" * 32, key_hash="c" * 64)
        with self.assertRaises(sqlite3.IntegrityError):
            insert_api_key_row(conn, id="b" * 32, key_hash="c" * 64)

    def test_audit_log_rebuild_preserves_old_rows_and_indexes(self) -> None:
        conn = self._conn()
        phase3_dir = self._phase3_dir()
        self.assertEqual(migrate.run_migrations(conn, phase3_dir), (1, 2, 3))
        insert_account_row(conn, id="e" * 32)
        conn.execute(
            "INSERT INTO audit_log (actor, action, target_ref, ip, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("admin", "account.create", "e" * 32, "203.0.113.9", "2025-01-01T00:00:00.000000Z"),
        )
        conn.execute(
            "INSERT INTO audit_log (actor, action, target_ref, ip, created_at) "
            "VALUES (?, ?, NULL, NULL, ?)",
            ("system", "account.delete", "2025-01-01T00:00:01.000000Z"),
        )
        # 让 AUTOINCREMENT 序列高于现存最大 id，验证表重建不会丢失该序列。
        conn.execute(
            "INSERT INTO audit_log (actor, action, target_ref, ip, created_at) "
            "VALUES (?, ?, NULL, NULL, ?)",
            ("admin", "account.status.change", "2025-01-01T00:00:02.000000Z"),
        )
        conn.execute("DELETE FROM audit_log WHERE id = 3")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO audit_log (actor, action) VALUES ('admin', 'api_key.create')"
            )
        before = [tuple(row) for row in conn.execute("SELECT * FROM audit_log ORDER BY id")]
        self.assertEqual(len(before), 2)

        self.assertEqual(
            migrate.run_migrations(conn), (4, 5, 6, 8, 9, 10, 11, 12, 13)
        )
        after = [tuple(row) for row in conn.execute("SELECT * FROM audit_log ORDER BY id")]
        self.assertEqual(after, before)
        # 旧账号行不受 audit_log 表重建影响
        self.assertIsNotNone(
            conn.execute("SELECT id FROM accounts WHERE id = ?", ("e" * 32,)).fetchone()
        )
        # 旧索引被重建
        audit_indexes = _index_sql(conn, "audit_log")
        self.assertIn("idx_audit_log_created_at", audit_indexes)
        self.assertIn("idx_audit_log_target_ref", audit_indexes)
        # AUTOINCREMENT 继续在旧最大 id 之后分配
        conn.execute(
            "INSERT INTO audit_log (actor, action, target_ref, ip, created_at) "
            "VALUES ('admin', 'api_key.create', ?, NULL, ?)",
            ("f" * 32, "2025-01-01T00:00:02.000000Z"),
        )
        new_id = conn.execute("SELECT MAX(id) FROM audit_log").fetchone()[0]
        self.assertEqual(new_id, 4)
        # 旧动作与新增动作都合法，白名单外动作仍被拒绝
        conn.execute(
            "INSERT INTO audit_log (actor, action, target_ref) "
            "VALUES ('admin', 'account.refresh.request', ?)",
            ("a" * 32,),
        )
        conn.execute(
            "INSERT INTO audit_log (actor, action, target_ref) "
            "VALUES ('admin', 'api_key.revoke', ?)",
            ("b" * 32,),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO audit_log (actor, action) VALUES ('admin', 'api_key.delete')"
            )
        # 审计仍不接受自由文本/非法 target/ip
        for kwargs in (
            {"target_ref": "not-a-uuid"},
            {"ip": "x" * 46},
            {"actor": "user"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sqlite3.IntegrityError):
                    values = {"actor": "admin", "action": "account.create", **kwargs}
                    conn.execute(
                        "INSERT INTO audit_log (actor, action, target_ref, ip) "
                        "VALUES (:actor, :action, :target_ref, :ip)",
                        {
                            "actor": values["actor"],
                            "action": values["action"],
                            "target_ref": values.get("target_ref"),
                            "ip": values.get("ip"),
                        },
                    )

    def test_audit_sequence_survives_when_all_rows_deleted(self) -> None:
        conn = self._conn()
        migrate.run_migrations(conn, self._phase3_dir())
        for index in range(3):
            conn.execute(
                "INSERT INTO audit_log (actor, action, created_at) "
                "VALUES ('admin', 'account.create', ?)",
                (f"2025-01-01T00:00:0{index}.000000Z",),
            )
        conn.execute("DELETE FROM audit_log")
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0], 0
        )
        self.assertEqual(
            conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'audit_log'"
            ).fetchone()[0],
            3,
        )
        self.assertEqual(
            migrate.run_migrations(conn), (4, 5, 6, 8, 9, 10, 11, 12, 13)
        )
        conn.execute(
            "INSERT INTO audit_log (actor, action, target_ref) "
            "VALUES ('admin', 'api_key.create', ?)",
            ("c" * 32,),
        )
        self.assertEqual(
            conn.execute("SELECT MAX(id) FROM audit_log").fetchone()[0], 4
        )

    def test_audit_log_columns_unchanged_after_rebuild(self) -> None:
        conn = self._migrated()
        self.assertEqual(
            _columns(conn, "audit_log"),
            ["id", "actor", "action", "target_ref", "ip", "created_at"],
        )
        info = {str(row[1]): row for row in conn.execute("PRAGMA table_info(audit_log)")}
        self.assertEqual(info["id"][5], 1)


if __name__ == "__main__":
    unittest.main()
