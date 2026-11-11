"""bootstrap 启动时清理 OAuth 会话 + 失败 fail-fast（假数据，无网络）。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import bootstrap, db
from app.config import Paths
from tests.support import bootstrap_for_tests
from tests.test_oauth_support import insert_oauth_session_row


class OAuthBootstrapPurgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")

    def test_expired_session_is_purged_at_startup_but_active_kept(self) -> None:
        bootstrap_for_tests(self.paths)
        conn = db.connect(self.paths.db_path)
        try:
            insert_oauth_session_row(
                conn,
                id="a" * 32,
                state_hash="1" * 64,
                created_at="2020-01-01T00:00:00.000000Z",
                expires_at="2020-01-01T00:10:00.000000Z",
            )
            insert_oauth_session_row(
                conn,
                id="b" * 32,
                state_hash="2" * 64,
                created_at="2099-01-01T00:00:00.000000Z",
                expires_at="2099-01-01T00:10:00.000000Z",
            )
            insert_oauth_session_row(
                conn,
                id="c" * 32,
                state_hash="3" * 64,
                created_at="2099-01-01T00:00:00.000000Z",
                expires_at="2099-01-01T00:10:00.000000Z",
                consumed_at="2099-01-01T00:05:00.000000Z",
                consumed_mode="callback",
                outcome_code="validated_no_exchange",
                verifier_key_version=None,
                verifier_nonce=None,
                verifier_ciphertext=None,
            )
        finally:
            conn.close()

        bootstrap_for_tests(self.paths)

        conn = db.connect(self.paths.db_path)
        try:
            ids = {
                str(row[0]) for row in conn.execute("SELECT id FROM oauth_sessions")
            }
        finally:
            conn.close()
        self.assertEqual(ids, {"b" * 32})

    def test_purge_failure_blocks_startup_with_safe_message(self) -> None:
        secret = "SECRET-PURGE-MARKER"
        with mock.patch(
            "app.bootstrap.oauth_repository.purge_sessions",
            side_effect=sqlite3.OperationalError(secret),
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap_for_tests(self.paths)
        message = str(ctx.exception)
        self.assertIn("OAuth 会话清理失败", message)
        self.assertNotIn(secret, message)


if __name__ == "__main__":
    unittest.main()
