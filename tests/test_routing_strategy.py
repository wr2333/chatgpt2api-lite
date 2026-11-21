import unittest
from unittest.mock import Mock

from app.upstream.accounts import UpstreamAccounts


class CandidateStrategyTests(unittest.TestCase):
    def setUp(self):
        self.conn = Mock()
        self.accounts = UpstreamAccounts.__new__(UpstreamAccounts)
        self.accounts._conn = self.conn

    def test_round_robin_keeps_existing_query_order_and_statuses(self):
        self.conn.execute.return_value.fetchall.return_value = [("b", "plus"), ("a", "plus")]
        self.assertEqual(self.accounts.candidate_ids(), ["b", "a"])
        sql = self.conn.execute.call_args.args[0]
        self.assertIn("status IN ('active', 'quota_exhausted')", sql)
        self.assertIn("ORDER BY COALESCE(last_refresh_at, '') ASC, id ASC", sql)

    def test_fill_uses_only_active_in_created_id_order(self):
        self.conn.execute.return_value.fetchall.return_value = [("first", "plus"), ("second", "plus")]
        self.assertEqual(self.accounts.candidate_ids(strategy="fill"), ["first", "second"])
        sql = self.conn.execute.call_args.args[0]
        self.assertIn("status = 'active'", sql)
        self.assertIn("ORDER BY created_at ASC, id ASC", sql)

    def test_fill_advances_when_exhausted_account_leaves_active_candidates(self):
        cursor = Mock()
        self.conn.execute.return_value = cursor
        cursor.fetchall.side_effect = [
            [("first", "plus"), ("second", "plus")],
            [("second", "plus")],
        ]
        self.assertEqual(self.accounts.candidate_ids(strategy="fill"), ["first", "second"])
        # _apply_quota moves first to quota_exhausted, so the next active-only query advances.
        self.assertEqual(self.accounts.candidate_ids(strategy="fill"), ["second"])


if __name__ == "__main__":
    unittest.main()
