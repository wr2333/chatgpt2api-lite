"""0005_admin.sql：迁移链、两表列/CHECK/索引与 audit_log 不扩展。"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db, migrate

VALID_VERIFIER = (
    "pbkdf2_sha256$v1$100$" + "a" * 32 + "$" + "b" * 64
)
VALID_USERNAME = "admin"
FIXED_AT = "2025-01-01T00:00:00.000000Z"
LATER_AT = "2025-01-01T00:30:00.000000Z"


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


class AdminMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "db" / "app.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _migrated(self) -> sqlite3.Connection:
        conn = db.connect(self.db_path)
        self.addCleanup(conn.close)
        migrate.run_migrations(conn)
        return conn

    def _phase4_dir(self) -> Path:
        target = self.root / "phase4_migrations"
        target.mkdir()
        for name in (
            "0001_init.sql",
            "0002_accounts.sql",
            "0003_oauth_sessions.sql",
            "0004_api_keys.sql",
        ):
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
        self.assertEqual(first, (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12))
        self.assertEqual(second, ())
        self.assertEqual(state.applied, (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12))
        self.assertEqual(state.current_version, 12)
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
                (7, "account_operations"),
                (8, "image_tags"),
                (9, "call_logs"),
                (10, "image_tasks"),
                (11, "remote_sources"),
                (12, "remove_account_proxy"),
            ],
        )
        self.assertLessEqual(
            {"admin_credentials", "admin_sessions"},
            tables,
        )

    def test_phase4_only_dir_does_not_create_admin_tables(self) -> None:
        with db.open_db(self.db_path) as conn:
            applied = migrate.run_migrations(conn, self._phase4_dir())
            tables = _table_names(conn)
        self.assertEqual(applied, (1, 2, 3, 4))
        self.assertNotIn("admin_credentials", tables)
        self.assertNotIn("admin_sessions", tables)

    def test_columns_are_exact_and_contain_no_plaintext_secret_columns(self) -> None:
        conn = self._migrated()
        self.assertEqual(
            _columns(conn, "admin_credentials"),
            [
                "id",
                "username",
                "password_verifier",
                "must_change",
                "failed_attempts",
                "locked_until",
                "created_at",
                "updated_at",
            ],
        )
        self.assertEqual(
            _columns(conn, "admin_sessions"),
            [
                "id",
                "token_hash",
                "created_at",
                "last_seen_at",
                "idle_expires_at",
                "absolute_expires_at",
            ],
        )
        for table in ("admin_credentials", "admin_sessions"):
            for forbidden in (
                "password",
                "token",
                "csrf",
                "secret",
                "plaintext",
                "raw",
            ):
                self.assertNotIn(forbidden, _columns(conn, table), msg=table)

    def test_indexes_cover_token_uniqueness_and_expiry(self) -> None:
        conn = self._migrated()
        indexes = _index_sql(conn, "admin_sessions")
        self.assertIn("idx_admin_sessions_token_hash_unique", indexes)
        self.assertIn(
            "UNIQUE INDEX", indexes["idx_admin_sessions_token_hash_unique"]
        )
        self.assertIn("(token_hash)", indexes["idx_admin_sessions_token_hash_unique"])
        self.assertIn("idx_admin_sessions_idle_expires_at", indexes)
        self.assertIn("(idle_expires_at)", indexes["idx_admin_sessions_idle_expires_at"])
        self.assertIn("idx_admin_sessions_absolute_expires_at", indexes)
        self.assertIn(
            "(absolute_expires_at)",
            indexes["idx_admin_sessions_absolute_expires_at"],
        )

    def test_credentials_single_row_and_valid_verifier(self) -> None:
        conn = self._migrated()
        conn.execute(
            """
            INSERT INTO admin_credentials
                (id, username, password_verifier, must_change, failed_attempts,
                 locked_until, created_at, updated_at)
            VALUES (1, ?, ?, 1, 0, NULL, ?, ?)
            """,
            (VALID_USERNAME, VALID_VERIFIER, FIXED_AT, FIXED_AT),
        )
        row = conn.execute("SELECT * FROM admin_credentials").fetchone()
        self.assertEqual(row["id"], 1)
        self.assertEqual(row["username"], VALID_USERNAME)
        self.assertEqual(row["must_change"], 1)

        for values in (
            (2, VALID_USERNAME, VALID_VERIFIER, 1, 0, None, FIXED_AT, FIXED_AT),
            (1, VALID_USERNAME, "plaintext", 1, 0, None, FIXED_AT, FIXED_AT),
            (1, VALID_USERNAME, VALID_VERIFIER, 2, 0, None, FIXED_AT, FIXED_AT),
            (1, VALID_USERNAME, VALID_VERIFIER, 1, -1, None, FIXED_AT, FIXED_AT),
            (1, VALID_USERNAME, VALID_VERIFIER, 1, 0, None, LATER_AT, FIXED_AT),
            # 用户名 CHECK：空串/超长/非法字符/非文本一律拒绝。
            (1, "", VALID_VERIFIER, 1, 0, None, FIXED_AT, FIXED_AT),
            (1, "a" * 65, VALID_VERIFIER, 1, 0, None, FIXED_AT, FIXED_AT),
            (1, "bad name", VALID_VERIFIER, 1, 0, None, FIXED_AT, FIXED_AT),
            (1, "名字", VALID_VERIFIER, 1, 0, None, FIXED_AT, FIXED_AT),
            (1, None, VALID_VERIFIER, 1, 0, None, FIXED_AT, FIXED_AT),
        ):
            with self.subTest(values=values):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO admin_credentials
                            (id, username, password_verifier, must_change,
                             failed_attempts, locked_until, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        values,
                    )

    def test_username_check_policy_accepts_admin(self) -> None:
        conn = self._migrated()
        for name in ("admin", "a", "A.b_c-9", "a" * 64):
            with self.subTest(name=name):
                conn.execute("DELETE FROM admin_credentials")
                conn.execute(
                    """
                    INSERT INTO admin_credentials
                        (id, username, password_verifier, must_change,
                         failed_attempts, locked_until, created_at, updated_at)
                    VALUES (1, ?, ?, 1, 0, NULL, ?, ?)
                    """,
                    (name, VALID_VERIFIER, FIXED_AT, FIXED_AT),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT username FROM admin_credentials WHERE id = 1"
                    ).fetchone()[0],
                    name,
                )

    def test_sessions_accept_only_hex_ids_hashes_and_ordered_utc(self) -> None:
        conn = self._migrated()
        conn.execute(
            """
            INSERT INTO admin_sessions
                (id, token_hash, created_at, last_seen_at,
                 idle_expires_at, absolute_expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("a" * 32, "b" * 64, FIXED_AT, FIXED_AT, LATER_AT, LATER_AT),
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0], 1
        )
        for values in (
            ("A" * 32, "b" * 64, FIXED_AT, FIXED_AT, LATER_AT, LATER_AT),
            ("a" * 31, "b" * 64, FIXED_AT, FIXED_AT, LATER_AT, LATER_AT),
            ("c" * 32, "B" * 64, FIXED_AT, FIXED_AT, LATER_AT, LATER_AT),
            ("c" * 32, "b" * 63, FIXED_AT, FIXED_AT, LATER_AT, LATER_AT),
            ("c" * 32, "d" * 64, LATER_AT, FIXED_AT, LATER_AT, LATER_AT),
            ("c" * 32, "d" * 64, FIXED_AT, FIXED_AT, LATER_AT, FIXED_AT),
        ):
            with self.subTest(values=values):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        """
                        INSERT INTO admin_sessions
                            (id, token_hash, created_at, last_seen_at,
                             idle_expires_at, absolute_expires_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        values,
                    )
        conn.execute(
            """
            INSERT INTO admin_sessions
                (id, token_hash, created_at, last_seen_at,
                 idle_expires_at, absolute_expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("c" * 32, "d" * 64, FIXED_AT, FIXED_AT, LATER_AT, LATER_AT),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO admin_sessions
                    (id, token_hash, created_at, last_seen_at,
                     idle_expires_at, absolute_expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("e" * 32, "d" * 64, FIXED_AT, FIXED_AT, LATER_AT, LATER_AT),
            )

    def test_audit_whitelist_is_not_extended_for_admin_events(self) -> None:
        conn = self._migrated()
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='audit_log'"
        ).fetchone()[0]
        self.assertNotIn("admin.login", sql)
        self.assertNotIn("admin.session", sql)
        for action in ("account.create", "api_key.create", "api_key.revoke"):
            conn.execute(
                "INSERT INTO audit_log (actor, action) VALUES ('admin', ?)",
                (action,),
            )
        for action in (
            "admin.login",
            "admin.logout",
            "admin.password.change",
            "admin.session.create",
        ):
            with self.subTest(action=action):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO audit_log (actor, action) VALUES ('admin', ?)",
                        (action,),
                    )

    def test_admin_migration_does_not_touch_old_tables(self) -> None:
        conn = self._migrated()
        self.assertLessEqual(
            {
                "app_meta",
                "settings",
                "accounts",
                "account_secrets",
                "oauth_sessions",
                "api_keys",
                "audit_log",
            },
            _table_names(conn),
        )
        # api_keys schema 未被 0005 改动。
        self.assertEqual(
            _columns(conn, "api_keys"),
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


if __name__ == "__main__":
    unittest.main()
