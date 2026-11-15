"""0003 oauth_sessions：列/约束/索引与“verifier 消费即清空”的纯 SQLite 验证。"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db, migrate
from tests.test_oauth_support import insert_oauth_session_row

PHASE3_TABLE = "oauth_sessions"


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


class OAuthSessionsMigrationTests(unittest.TestCase):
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

    def test_migration_is_forward_only_idempotent_and_creates_table(self) -> None:
        with db.open_db(self.db_path) as conn:
            first = migrate.run_migrations(conn)
            second = migrate.run_migrations(conn)
            state = migrate.state(conn)
            tables = _table_names(conn)
        self.assertEqual(first, (1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13))
        self.assertEqual(second, ())
        self.assertEqual(state.applied, (1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13))
        self.assertEqual(state.current_version, 13)
        self.assertIn(PHASE3_TABLE, tables)
        self.assertLessEqual({"app_meta", "settings", "accounts"}, tables)

    def test_phase0_only_dir_does_not_create_oauth_sessions(self) -> None:
        phase0_dir = self.root / "phase0_migrations"
        phase0_dir.mkdir()
        shutil.copyfile(
            migrate.MIGRATIONS_DIR / "0001_init.sql",
            phase0_dir / "0001_init.sql",
        )
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn, phase0_dir)
            self.assertNotIn(PHASE3_TABLE, _table_names(conn))

    def test_columns_are_exact_and_contain_no_plaintext_columns(self) -> None:
        conn = self._migrated()
        self.assertEqual(
            _columns(conn, PHASE3_TABLE),
            [
                "id",
                "state_hash",
                "admin_subject_hash",
                "redirect_uri_hash",
                "verifier_key_version",
                "verifier_nonce",
                "verifier_ciphertext",
                "created_at",
                "expires_at",
                "consumed_at",
                "consumed_mode",
                "outcome_code",
            ],
        )
        columns = set(_columns(conn, PHASE3_TABLE))
        for forbidden in (
            "state",
            "code",
            "callback",
            "token",
            "access_token",
            "refresh_token",
            "client_secret",
            "pkce_verifier",
        ):
            self.assertNotIn(forbidden, columns)

    def test_state_hash_partial_unique_and_expiry_indexes(self) -> None:
        conn = self._migrated()
        indexes = _index_sql(conn, PHASE3_TABLE)
        self.assertIn("idx_oauth_sessions_state_hash_unique", indexes)
        self.assertIn("UNIQUE INDEX", indexes["idx_oauth_sessions_state_hash_unique"])
        self.assertIn("(state_hash)", indexes["idx_oauth_sessions_state_hash_unique"])
        self.assertIn(
            "WHERE state_hash IS NOT NULL",
            indexes["idx_oauth_sessions_state_hash_unique"],
        )
        self.assertIn("idx_oauth_sessions_expires_at", indexes)
        self.assertIn("(expires_at)", indexes["idx_oauth_sessions_expires_at"])

    def test_valid_unconsumed_row_has_complete_verifier(self) -> None:
        conn = self._migrated()
        insert_oauth_session_row(conn)
        row = conn.execute("SELECT * FROM oauth_sessions").fetchone()
        self.assertEqual(row["verifier_key_version"], 1)
        self.assertEqual(len(row["verifier_nonce"]), 12)
        self.assertEqual(len(row["verifier_ciphertext"]), 16)
        self.assertIsNone(row["consumed_at"])

    def test_invalid_hashes_and_ids_are_rejected(self) -> None:
        conn = self._migrated()
        cases = (
            {"id": "A" * 32},
            {"id": "a" * 31},
            {"state_hash": "1" * 63},
            {"state_hash": "Z" * 64},
            {"admin_subject_hash": "2" * 63},
            {"redirect_uri_hash": "3" * 65},
            {"verifier_nonce": b"\x01" * 11},
            {"verifier_ciphertext": b"\x02" * 15},
            {"verifier_key_version": 0},
            {"created_at": ""},
            {"expires_at": ""},
            {
                "created_at": "2025-01-01T00:10:00.000000Z",
                "expires_at": "2025-01-01T00:00:00.000000Z",
            },
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_oauth_session_row(conn, **kwargs)

    def test_unconsumed_row_requires_full_verifier_and_no_consumed_fields(self) -> None:
        conn = self._migrated()
        for kwargs in (
            {"verifier_key_version": None},
            {"verifier_nonce": None},
            {"verifier_ciphertext": None},
            {"consumed_mode": "callback"},
            {"outcome_code": "validated_no_exchange"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_oauth_session_row(conn, **kwargs)

    def test_consumed_row_must_clear_verifier_and_record_mode_outcome(self) -> None:
        conn = self._migrated()
        consumed = {
            "verifier_key_version": None,
            "verifier_nonce": None,
            "verifier_ciphertext": None,
            "consumed_at": "2025-01-01T00:05:00.000000Z",
            "consumed_mode": "callback",
            "outcome_code": "validated_no_exchange",
        }
        insert_oauth_session_row(conn, id="b" * 32, state_hash="4" * 64, **consumed)
        # 消费后仍保留 verifier 字段、模式/结果缺失或白名单外 -> 拒绝
        for kwargs in (
            {**consumed, "verifier_key_version": 1},
            {**consumed, "verifier_nonce": b"\x01" * 12},
            {**consumed, "verifier_ciphertext": b"\x02" * 16},
            {**consumed, "consumed_mode": None},
            {**consumed, "consumed_mode": "manual"},
            {**consumed, "outcome_code": None},
            {**consumed, "outcome_code": "Validated-No-Exchange"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_oauth_session_row(
                        conn, id="c" * 32, state_hash="5" * 64, **kwargs
                    )

    def test_state_hash_is_unique(self) -> None:
        conn = self._migrated()
        insert_oauth_session_row(conn, id="a" * 32, state_hash="1" * 64)
        with self.assertRaises(sqlite3.IntegrityError):
            insert_oauth_session_row(conn, id="b" * 32, state_hash="1" * 64)

    def test_no_client_secret_or_plaintext_state_columns(self) -> None:
        conn = self._migrated()
        self.assertNotIn("client_secret", " ".join(_columns(conn, PHASE3_TABLE)))
        self.assertNotIn("state ", " ".join(_columns(conn, PHASE3_TABLE)) + " ")


if __name__ == "__main__":
    unittest.main()
