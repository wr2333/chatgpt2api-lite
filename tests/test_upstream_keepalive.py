"""账号保活候选选择：按 refresh_token 密文的更新时间，而不是额度刷新时间。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.upstream.accounts import UpstreamAccounts
from tests.test_accounts_support import (
    insert_account_row,
    insert_secret_row,
    make_cipher,
    open_migrated_db,
)


class RefreshTokenKeepaliveTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = open_migrated_db(Path(self._tmp.name))
        self.addCleanup(self.conn.close)
        self.account_id = insert_account_row(
            self.conn,
            last_refresh_at=datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            ),
        )
        insert_secret_row(self.conn, self.account_id, field="refresh_token")
        self.accounts = UpstreamAccounts(self.conn, make_cipher())

    def _set_secret_updated(self, value: str) -> None:
        self.conn.execute(
            "UPDATE account_secrets SET updated_at = ? "
            "WHERE account_id = ? AND field = 'refresh_token'",
            (value, self.account_id),
        )
        self.conn.commit()

    def test_old_refresh_secret_is_selected_even_after_recent_quota_refresh(self) -> None:
        old = (datetime.now(timezone.utc) - timedelta(days=4)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        self._set_secret_updated(old)
        self.assertEqual(
            self.accounts.refresh_token_candidates(days=3, limit=10),
            [self.account_id],
        )

    def test_recent_refresh_secret_is_not_selected(self) -> None:
        recent = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        self._set_secret_updated(recent)
        self.assertEqual(self.accounts.refresh_token_candidates(days=3, limit=10), [])


if __name__ == "__main__":
    unittest.main()
