"""0002_accounts.sql：表/列/约束/索引、外键级联与审计留痕。"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db, migrate
from tests.test_accounts_support import (
    insert_account_row,
    insert_secret_row,
)

BUSINESS_TABLES = {
    "accounts",
    "account_secrets",
    "images",
    "api_keys",
    "oauth_sessions",
    "import_sessions",
    "audit_log",
}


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


class AccountsMigrationTests(unittest.TestCase):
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

    def test_all_migrations_create_phase1_tables_and_are_idempotent(self) -> None:
        with db.open_db(self.db_path) as conn:
            first = migrate.run_migrations(conn)
            second = migrate.run_migrations(conn)
            state = migrate.state(conn)
            tables = _table_names(conn)
            rows = conn.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version"
            ).fetchall()

        self.assertEqual(first, (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11))
        self.assertEqual(second, ())
        self.assertEqual(state.applied, (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11))
        self.assertEqual(state.current_version, 11)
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
            ],
        )
        self.assertLessEqual(
            {"app_meta", "settings", "accounts", "account_secrets", "audit_log"},
            tables,
        )
        # Phase 1 不创建其它业务表（0006 建 images；import_sessions 仍为占位）
        self.assertEqual(
            tables & BUSINESS_TABLES,
            {
                "accounts",
                "account_secrets",
                "audit_log",
                "oauth_sessions",
                "api_keys",
                "images",
            },
        )

    def test_phase0_only_migration_dir_has_no_business_tables(self) -> None:
        phase0_dir = self.root / "phase0_migrations"
        phase0_dir.mkdir()
        shutil.copyfile(
            migrate.MIGRATIONS_DIR / "0001_init.sql",
            phase0_dir / "0001_init.sql",
        )
        with db.open_db(self.db_path) as conn:
            applied = migrate.run_migrations(conn, phase0_dir)
            tables = _table_names(conn)
            self.assertEqual(applied, (1,))
            self.assertEqual(tables, {"app_meta", "settings", "schema_migrations"})
            self.assertEqual(tables & BUSINESS_TABLES, set())

    def test_accounts_columns_are_exact_and_have_no_plaintext_credentials(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            self.assertEqual(
                _columns(conn, "accounts"),
                [
                    "id",
                    "account_id",
                    "jwt_sub",
                    "email_hash",
                    "source_type",
                    "status",
                    "disabled",
                    "plan_type",
                    "quota_snapshot",
                    "quota_reset_at",
                    "last_refresh_at",
                    "consecutive_failures",
                    "created_at",
                    "updated_at",
                    "email_hint",
                    "success_count",
                    "fail_count",
                    "last_used_at",
                    "last_error",
                ],
            )
            self.assertEqual(
                _columns(conn, "account_secrets"),
                [
                    "account_id",
                    "field",
                    "key_version",
                    "nonce",
                    "ciphertext",
                    "updated_at",
                ],
            )
            self.assertEqual(
                _columns(conn, "audit_log"),
                ["id", "actor", "action", "target_ref", "ip", "created_at"],
            )
            for column in (
                "access_token",
                "refresh_token",
                "id_token",
                "email",
                "password",
                "totp_secret",
            ):
                self.assertNotIn(column, _columns(conn, "accounts"))
                self.assertNotIn(column, _columns(conn, "audit_log"))

    def test_partial_unique_indexes_exist(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            indexes = _index_sql(conn, "accounts")
        for name, column in (
            ("idx_accounts_account_id_unique", "account_id"),
            ("idx_accounts_jwt_sub_unique", "jwt_sub"),
            ("idx_accounts_email_hash_unique", "email_hash"),
        ):
            self.assertIn(name, indexes)
            self.assertIn(f"({column})", indexes[name])
            self.assertIn(f"WHERE {column} IS NOT NULL", indexes[name])
        self.assertIn("idx_accounts_status_quota_reset", indexes)
        self.assertIn("(status, quota_reset_at)", indexes["idx_accounts_status_quota_reset"])

    def test_account_relogin_state_has_constraints_and_cascades(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            self.assertEqual(
                _columns(conn, "account_relogin_state"),
                ["account_id", "attempts", "window_started_at", "last_attempt_at"],
            )
            account_id = insert_account_row(conn, id="a" * 32)
            conn.execute(
                "INSERT INTO account_relogin_state (account_id, attempts) VALUES (?, 3)",
                (account_id,),
            )
            conn.execute(
                "UPDATE account_relogin_state SET window_started_at = ?, "
                "last_attempt_at = ? WHERE account_id = ?",
                ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", account_id),
            )
            for sql, params in (
                (
                    "UPDATE account_relogin_state SET attempts = -1 WHERE account_id = ?",
                    (account_id,),
                ),
                (
                    "UPDATE account_relogin_state SET window_started_at = '' "
                    "WHERE account_id = ?",
                    (account_id,),
                ),
                (
                    "UPDATE account_relogin_state SET last_attempt_at = ? WHERE account_id = ?",
                    ("x" * 65, account_id),
                ),
                ("INSERT INTO account_relogin_state (account_id) VALUES (?)", ("b" * 32,)),
            ):
                with self.subTest(sql=sql):
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute(sql, params)

            conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM account_relogin_state").fetchone()[0],
                0,
            )

    def test_accounts_id_is_not_null_primary_key(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            info = {
                str(row[1]): row for row in conn.execute("PRAGMA table_info(accounts)")
            }
            self.assertEqual(info["id"][3], 1)  # notnull
            self.assertEqual(info["id"][5], 1)  # pk
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO accounts (id, source_type) VALUES (NULL, 'cpa')"
                )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0
            )

    def test_unique_constraints_allow_multiple_nulls_but_reject_duplicates(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            insert_account_row(conn, id="a" * 32)
            insert_account_row(conn, id="b" * 32)
            conn.execute("UPDATE accounts SET account_id = 'ext-1' WHERE id = ?", ("a" * 32,))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE accounts SET account_id = 'ext-1' WHERE id = ?", ("b" * 32,)
                )

            conn.execute("UPDATE accounts SET jwt_sub = 'sub-1' WHERE id = ?", ("a" * 32,))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE accounts SET jwt_sub = 'sub-1' WHERE id = ?", ("b" * 32,)
                )

            hash_value = "c" * 64
            conn.execute("UPDATE accounts SET email_hash = ? WHERE id = ?", (hash_value, "a" * 32))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE accounts SET email_hash = ? WHERE id = ?", (hash_value, "b" * 32)
                )

    def test_account_status_and_check_constraints(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            valid_statuses = (
                "active",
                "quota_exhausted",
                "pending_manual_oauth",
                "error",
                "disabled",
            )
            for index, status in enumerate(valid_statuses):
                insert_account_row(
                    conn,
                    id=f"{index:x}" * 32,
                    status=status,
                    disabled=1 if status == "disabled" else 0,
                )
            insert_account_row(conn, id="e" * 32, quota_snapshot='{"remaining":0}')

            for kwargs in (
                {"id": "Z" * 32},
                {"id": "a" * 31},
                {"source_type": "cpa_flat"},
                {"status": "paused", "disabled": 0},
                {"status": "active", "disabled": 1},
                {"status": "disabled", "disabled": 0},
                {"email_hash": "d" * 63},
                {"email_hash": "Z" * 64},
                {"consecutive_failures": -1},
                {"quota_snapshot": "{" + "x" * 4100 + "}"},
                {"quota_snapshot": ""},
                {"quota_snapshot": "[]"},
                {"quota_snapshot": "not-json"},
                {"quota_reset_at": ""},
                {"last_refresh_at": ""},
                {"account_id": ""},
            ):
                values = {"id": "f" * 32}
                values.update(kwargs)
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(sqlite3.IntegrityError):
                        insert_account_row(conn, **values)

            row = conn.execute(
                "SELECT created_at FROM accounts WHERE id = ?", ("0" * 32,)
            ).fetchone()
            self.assertTrue(str(row[0]).endswith("Z"))

    def test_secret_constraints_and_foreign_key(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            account_id = insert_account_row(conn, id="a" * 32)
            insert_secret_row(conn, account_id)
            for field in (
                "refresh_token",
                "id_token",
                "email",
                "password",
                "totp_secret",
            ):
                with self.subTest(field=field):
                    insert_secret_row(conn, account_id, field=field)

            for field in ("session_key", "accessToken", ""):
                with self.subTest(field=field):
                    with self.assertRaises(sqlite3.IntegrityError):
                        insert_secret_row(conn, account_id, field=field)

            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO account_secrets (account_id, field, key_version, nonce, ciphertext) "
                    "VALUES (?, 'refresh_token', 1, ?, ?)",
                    (account_id, b"\x00" * 11, b"\x01" * 16),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO account_secrets (account_id, field, key_version, nonce, ciphertext) "
                    "VALUES (?, 'refresh_token', 1, ?, ?)",
                    (account_id, b"\x00" * 12, b"\x01" * 15),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO account_secrets (account_id, field, key_version, nonce, ciphertext) "
                    "VALUES (?, 'refresh_token', 1, ?, ?)",
                    (account_id, "0" * 12, b"\x01" * 16),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                insert_secret_row(conn, "b" * 32, field="refresh_token")

    def test_delete_cascades_secrets_but_keeps_audit(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            account_id = insert_account_row(conn, id="a" * 32)
            insert_secret_row(conn, account_id)
            conn.execute(
                "INSERT INTO audit_log (actor, action, target_ref, ip) "
                "VALUES ('admin', 'account.delete', ?, '203.0.113.7')",
                (account_id,),
            )
            conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM account_secrets WHERE account_id = ?",
                    (account_id,),
                ).fetchone()[0],
                0,
            )
            audit = conn.execute("SELECT target_ref FROM audit_log").fetchall()
            self.assertEqual([row[0] for row in audit], [account_id])

    def test_audit_whitelist_and_no_free_text_column(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            target = "a" * 32
            for actor, action in (
                ("admin", "account.create"),
                ("system", "account.refresh.apply"),
            ):
                conn.execute(
                    "INSERT INTO audit_log (actor, action, target_ref) VALUES (?, ?, ?)",
                    (actor, action, target),
                )
            for actor, action, target_ref, ip in (
                ("root", "account.create", target, None),
                ("admin", "account.custom", target, None),
                ("admin", "account.create", "A" * 32, None),
                ("admin", "account.create", target, "1" * 46),
                ("admin", "account.create", target, ""),
            ):
                with self.subTest(actor=actor, action=action):
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute(
                            "INSERT INTO audit_log (actor, action, target_ref, ip) "
                            "VALUES (?, ?, ?, ?)",
                            (actor, action, target_ref, ip),
                        )


if __name__ == "__main__":
    unittest.main()
