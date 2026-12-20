"""账号保活候选选择：按 refresh_token 密文的更新时间，而不是额度刷新时间。"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from unittest import mock
from types import SimpleNamespace

from app.upstream.accounts import Credentials, UpstreamAccounts
from app.upstream.errors import UpstreamError, UpstreamInvalidAccount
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



class RefreshConcurrencyTests(unittest.TestCase):
    def test_concurrent_ensure_fresh_skips_second_refresh_after_reread(self) -> None:
        state = {"token": "old"}
        calls = []
        account_id = "a" * 32
        accounts = object.__new__(UpstreamAccounts)

        def credentials(account_id):
            return Credentials(account_id, state["token"], "refresh")

        def refresh(account_id, creds):
            calls.append(account_id)
            time.sleep(0.05)
            state["token"] = "fresh"
            return Credentials(account_id, "fresh", "refresh")

        with mock.patch.object(accounts, "credentials", side_effect=credentials), \
             mock.patch("app.upstream.accounts.extract_jwt_exp", side_effect=lambda token: 0 if token == "old" else int(time.time()) + 3600), \
             mock.patch.object(accounts, "_refresh", side_effect=refresh):
            results = []
            threads = [threading.Thread(target=lambda: results.append(accounts.ensure_fresh(account_id))) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(item.access_token == "fresh" for item in results))


class ReloginCandidateSelectionTests(unittest.TestCase):
    """自动重登候选：启用 + auth 失败 + 已存密码密文；最久未尝试优先。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = open_migrated_db(Path(self._tmp.name))
        self.addCleanup(self.conn.close)
        self.accounts = UpstreamAccounts(self.conn, make_cipher())

    def _insert(self, account_id: str, *, password: bool, disabled: int = 0,
                last_error: str = "upstream_auth_failed") -> str:
        insert_account_row(
            self.conn,
            id=account_id,
            disabled=disabled,
            status="disabled" if disabled else "active",
        )
        if password:
            insert_secret_row(self.conn, account_id, field="password")
        self.conn.execute(
            "UPDATE accounts SET last_error = ? WHERE id = ?", (last_error, account_id)
        )
        self.conn.commit()
        return account_id

    def _touch(self, account_id: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO account_relogin_state (account_id, attempts, "
            "window_started_at, last_attempt_at) VALUES (?, 1, ?, ?) "
            "ON CONFLICT(account_id) DO UPDATE SET last_attempt_at = excluded.last_attempt_at",
            (account_id, value, value),
        )
        self.conn.commit()

    def test_candidates_require_password_and_auth_error(self) -> None:
        with_password = self._insert("a" * 32, password=True)
        self._insert("b" * 32, password=False)
        self._insert("c" * 32, password=True, last_error="rate_limited")
        self._insert("d" * 32, password=True, disabled=1)
        self.assertEqual(
            self.accounts.relogin_candidates(limit=10), [with_password]
        )

    def test_candidates_are_ordered_by_last_attempt_then_id(self) -> None:
        reused = self._insert("a" * 32, password=True)
        fresh = self._insert("b" * 32, password=True)
        self._touch(reused, "2025-01-01T00:00:00.000000Z")
        self.assertEqual(
            self.accounts.relogin_candidates(limit=10), [fresh, reused]
        )
        self.assertEqual(self.accounts.relogin_candidates(limit=1), [fresh])


class MaintenanceReloginTests(unittest.TestCase):
    """维护线程：仅对明确的 auth 失败尝试自动重登，网络错误不打击账号。"""

    def setUp(self) -> None:
        from app.upstream import maintenance as maintenance_module

        self.maint = maintenance_module
        self.account_id = "a" * 32
        self.relogin_calls: list[tuple[str, bool]] = []
        self.failures: list[tuple[str, dict]] = []
        self.settings = SimpleNamespace(
            refresh_account_batch=1,
            refresh_token_keepalive_days=3,
            refresh_account_interval_minutes=360,
        )

    def _run_cycle(self, *, quota_error=None, refresh_error=None, targets=()):
        class FakeAccounts:
            def refresh_candidates(self, *, limit):
                return [self_outer.account_id]

            def quota(self, account_id, *, max_age_seconds=0):
                if quota_error is not None:
                    raise quota_error
                return {"quota": 1}

            def refresh_token_candidates(self, *, days, limit):
                return [self_outer.account_id] if refresh_error is not None else []

            def force_refresh(self, account_id):
                raise refresh_error

            def record_failure(self, account_id, *, quota_exhausted=False,
                               invalid=False, error_code=None):
                self_outer.failures.append(
                    (account_id, {"invalid": invalid, "error_code": error_code})
                )

        self_outer = self

        class FakeConn:
            def close(self):
                pass

        def fake_attempt(conn, accounts, account_id, *, automatic):
            self_outer.relogin_calls.append((account_id, automatic))

        with mock.patch.object(
            self.maint, "open_maintenance", lambda paths, settings: (FakeConn(), FakeAccounts())
        ), mock.patch.object(
            self.maint, "automatic_targets", lambda conn, accounts: list(targets)
        ), mock.patch.object(self.maint, "attempt_relogin", fake_attempt):
            self.maint.AccountWatcher(SimpleNamespace(), self.settings)._cycle()

    def test_dynamic_interval_prefers_saved_runtime_setting(self) -> None:
        from app.runtime_settings.models import RuntimeSettings, RuntimeSettingsSnapshot
        watcher = self.maint.AccountWatcher(SimpleNamespace(db_path=":memory:"), self.settings)
        snapshot = RuntimeSettingsSnapshot(
            values=RuntimeSettings(1, 300, 5, 30, 7, "round_robin"),
            saved_keys=frozenset({"accounts.refresh_interval_minutes"}),
        )
        conn = mock.Mock()
        with mock.patch.object(self.maint, "connect", return_value=conn), \
             mock.patch.object(self.maint.RuntimeSettingsService, "snapshot", return_value=snapshot):
            self.assertEqual(watcher._interval_minutes(), 7)
        conn.close.assert_called_once()

    def test_dynamic_interval_falls_back_to_environment_setting(self) -> None:
        watcher = self.maint.AccountWatcher(SimpleNamespace(db_path=":memory:"), self.settings)
        with mock.patch.object(self.maint, "connect", side_effect=OSError):
            self.assertEqual(watcher._interval_minutes(), 360)

    def test_invalid_account_from_quota_triggers_automatic_relogin(self) -> None:
        self._run_cycle(quota_error=UpstreamInvalidAccount())
        self.assertEqual(self.relogin_calls, [(self.account_id, True)])
        self.assertEqual(self.failures[0][1]["error_code"], "upstream_auth_failed")

    def test_network_error_from_quota_does_not_trigger_relogin(self) -> None:
        self._run_cycle(quota_error=UpstreamError("upstream_timeout"))
        self.assertEqual(self.relogin_calls, [])
        self.assertEqual(self.failures[0][1]["error_code"], "upstream_timeout")

    def test_invalid_account_from_token_refresh_triggers_relogin(self) -> None:
        self._run_cycle(refresh_error=UpstreamInvalidAccount(status_code=401))
        self.assertEqual(self.relogin_calls, [(self.account_id, True)])
        self.assertEqual(self.failures[0][1]["error_code"], "upstream_auth_failed")

    def test_network_error_from_token_refresh_is_not_auth_failure(self) -> None:
        self._run_cycle(refresh_error=UpstreamError("upstream_error"))
        self.assertEqual(self.relogin_calls, [])
        self.assertEqual(self.failures[0][1]["error_code"], "upstream_error")

    def test_automatic_candidates_are_processed_after_quota_and_tokens(self) -> None:
        self._run_cycle(targets=[self.account_id])
        self.assertEqual(self.relogin_calls, [(self.account_id, True)])


if __name__ == "__main__":
    unittest.main()
