"""密码 + TOTP 重登：状态恢复、冷却/每日上限、无凭据跳过与不泄露。

全部使用临时库与假密码器/假登录函数；不访问网络、不使用真实凭据。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from app.db import connect
from app.accounts.models import (
    AccountCandidate,
    AccountStatus,
    SourceType,
)
from app.accounts.repository import get_account
from app.accounts.service import AccountService
from app.upstream import relogin as relogin_module
from app.upstream.accounts import UpstreamAccounts
from app.upstream.password_login import PasswordLoginError
from app.upstream.relogin import (
    COOLDOWN_SECONDS,
    ReloginError,
    attempt_relogin,
    automatic_targets,
    cooling_down,
    daily_exhausted,
    record_attempt,
    relogin_account,
)
from tests.test_accounts_support import make_cipher, open_migrated_db

TOTP_SECRET = "JBSWY3DPEHPK3PXP"
PASSWORD = "fake-password-0123456789abcdef"
NEW_ACCESS = "new-access-token"
NEW_REFRESH = "new-refresh-token"
NEW_ID = "new-id-token"


def _open_accounts_for_tests(conn, paths, settings):
    """Windows 单测放宽密钥权限校验（生产路径不变）。"""
    from app.upstream.runtime import open_accounts

    return open_accounts(conn, paths, settings, allow_non_posix=True)


def _candidate(email: str, *, password: str | None = PASSWORD) -> AccountCandidate:
    return AccountCandidate(
        source_type=SourceType.OAUTH,
        access_token="seed-access-token",
        email=email,
        password=password,
        totp_secret=TOTP_SECRET if password else None,
    )


class ReloginStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = open_migrated_db(Path(self._tmp.name))
        self.addCleanup(self.conn.close)
        self.cipher = make_cipher()
        self.service = AccountService(self.conn, self.cipher)
        self.accounts = UpstreamAccounts(self.conn, self.cipher)
        self.now = datetime.now(timezone.utc)

    def _create(self, email: str, *, password: str | None = PASSWORD) -> str:
        return self.service.create_accounts(
            [_candidate(email, password=password)], actor="admin"
        )[0]

    def _mark_auth_failed(self, account_id: str) -> None:
        self.accounts.record_failure(
            account_id, invalid=True, error_code="upstream_auth_failed"
        )

    def _state_rows(self, account_id: str) -> int:
        return int(
            self.conn.execute(
                "SELECT COUNT(*) FROM account_relogin_state WHERE account_id = ?",
                (account_id,),
            ).fetchone()[0]
        )

    def _fake_login(self, result: dict | None = None):
        calls: list[dict] = []

        def fake(email: str, password: str, **kwargs):
            calls.append({"email": email, "password": password, **kwargs})
            if result is None:
                raise PasswordLoginError("invalid_password")
            return result

        return fake, calls

    def test_success_restores_active_and_clears_errors(self) -> None:
        account_id = self._create("user1@example.test")
        self._mark_auth_failed(account_id)
        self._mark_auth_failed(account_id)
        self.assertIs(get_account(self.conn, account_id).status, AccountStatus.ERROR)
        record_attempt(self.conn, account_id, now=self.now)
        fake, calls = self._fake_login(
            {
                "access_token": NEW_ACCESS,
                "refresh_token": NEW_REFRESH,
                "id_token": NEW_ID,
                "email": "user1@example.test",
            }
        )
        with mock.patch.object(relogin_module, "login_with_password", fake), mock.patch.object(
            self.accounts, "quota", wraps=self.accounts.quota
        ) as quota:
            result = attempt_relogin(
                self.conn, self.accounts, account_id, automatic=False, now=self.now
            )
        self.assertIsNone(result)
        quota.assert_called_once_with(account_id, max_age_seconds=0)
        view = get_account(self.conn, account_id)
        self.assertIs(view.status, AccountStatus.ACTIVE)
        self.assertIsNone(view.last_error)
        self.assertEqual(view.consecutive_failures, 0)
        tokens = self.service.read_temporary_credentials(
            account_id, fields=("access_token", "refresh_token", "id_token")
        )
        self.assertEqual(tokens["access_token"], NEW_ACCESS)
        self.assertEqual(tokens["refresh_token"], NEW_REFRESH)
        self.assertEqual(tokens["id_token"], NEW_ID)
        self.assertEqual(self._state_rows(account_id), 0)
        # TOTP 已解密密文并传入登录函数（不出现在异常/返回值）。
        self.assertEqual(calls[0]["totp_secret"], TOTP_SECRET)

    def test_missing_password_is_skipped_without_recording_attempt(self) -> None:
        account_id = self._create("user2@example.test", password=None)
        self._mark_auth_failed(account_id)
        fake, calls = self._fake_login({"access_token": NEW_ACCESS})
        with mock.patch.object(relogin_module, "login_with_password", fake):
            with self.assertRaises(ReloginError) as ctx:
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=True, now=self.now
                )
        self.assertEqual(ctx.exception.code, "no_credentials")
        self.assertEqual(calls, [])
        self.assertEqual(self._state_rows(account_id), 0)
        self.assertEqual(self.accounts.relogin_candidates(limit=10), [])

    def test_unknown_account_returns_fixed_code(self) -> None:
        with self.assertRaises(ReloginError) as ctx:
            attempt_relogin(
                self.conn, self.accounts, "f" * 32, automatic=False, now=self.now
            )
        self.assertEqual(ctx.exception.code, "account_not_found")

    def test_invalid_password_records_fixed_auth_error(self) -> None:
        account_id = self._create("user3@example.test")
        self._mark_auth_failed(account_id)
        fake, calls = self._fake_login(None)
        with mock.patch.object(relogin_module, "login_with_password", fake):
            with self.assertRaises(ReloginError) as ctx:
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=False, now=self.now
                )
        self.assertEqual(ctx.exception.code, "invalid_password")
        self.assertEqual(len(calls), 1)
        view = get_account(self.conn, account_id)
        self.assertIs(view.status, AccountStatus.ERROR)
        self.assertEqual(view.last_error, "upstream_auth_failed")
        self.assertEqual(self._state_rows(account_id), 1)

    def test_cooldown_blocks_automatic_but_not_manual(self) -> None:
        account_id = self._create("user4@example.test")
        self._mark_auth_failed(account_id)
        fake, calls = self._fake_login(None)
        with mock.patch.object(relogin_module, "login_with_password", fake):
            with self.assertRaises(ReloginError):
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=False, now=self.now
                )
            self.assertTrue(cooling_down(self.conn, account_id, now=self.now))
            with self.assertRaises(ReloginError) as ctx:
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=True, now=self.now
                )
            self.assertEqual(ctx.exception.code, "relogin_cooldown")
            self.assertEqual(len(calls), 1)
            # 手动按钮绕过冷却，但同样记录状态。
            with self.assertRaises(ReloginError):
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=False, now=self.now
                )
            self.assertEqual(len(calls), 2)
            later = self.now + timedelta(seconds=COOLDOWN_SECONDS + 1)
            self.assertFalse(cooling_down(self.conn, account_id, now=later))
            with self.assertRaises(ReloginError) as ctx:
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=True, now=later
                )
            self.assertEqual(ctx.exception.code, "invalid_password")
            self.assertEqual(len(calls), 3)

    def test_daily_limit_blocks_automatic_attempts(self) -> None:
        account_id = self._create("user5@example.test")
        self._mark_auth_failed(account_id)
        for minutes in (0, 31, 62):
            record_attempt(
                self.conn,
                account_id,
                now=self.now + timedelta(minutes=minutes),
            )
        self.conn.execute(
            "UPDATE account_relogin_state SET window_started_at = ?, last_attempt_at = ? "
            "WHERE account_id = ?",
            (
                self.now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                (self.now - timedelta(minutes=31)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                account_id,
            ),
        )
        self.conn.commit()
        self.assertTrue(daily_exhausted(self.conn, account_id, now=self.now))
        fake, calls = self._fake_login(None)
        with mock.patch.object(relogin_module, "login_with_password", fake):
            with self.assertRaises(ReloginError) as ctx:
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=True, now=self.now
                )
            self.assertEqual(ctx.exception.code, "relogin_limit")
            self.assertEqual(calls, [])
            with self.assertRaises(ReloginError) as ctx:
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=False, now=self.now
                )
            self.assertEqual(ctx.exception.code, "invalid_password")
        # 成功会清零冷却/计数。
        fake_ok, _calls = self._fake_login(
            {"access_token": NEW_ACCESS, "refresh_token": NEW_REFRESH}
        )
        with mock.patch.object(relogin_module, "login_with_password", fake_ok):
            attempt_relogin(
                self.conn, self.accounts, account_id, automatic=False, now=self.now
            )
        self.assertEqual(self._state_rows(account_id), 0)
        self.assertFalse(daily_exhausted(self.conn, account_id, now=self.now))

    def test_automatic_targets_orders_and_limits_candidates(self) -> None:
        ids = []
        for index in range(4):
            account_id = self._create(f"user6-{index}@example.test")
            self._mark_auth_failed(account_id)
            ids.append(account_id)
        no_password = self._create("user6-nopass@example.test", password=None)
        self._mark_auth_failed(no_password)
        # 最旧尝试优先；未尝试（NULL）排在最前。
        record_attempt(self.conn, ids[0], now=self.now)
        record_attempt(
            self.conn, ids[1], now=self.now - timedelta(minutes=40)
        )
        record_attempt(
            self.conn, ids[2], now=self.now - timedelta(minutes=50)
        )
        targets = automatic_targets(self.conn, self.accounts, now=self.now)
        self.assertEqual(len(targets), 3)
        # ids[0] 处于冷却中，不会进入本轮候选。
        self.assertNotIn(ids[0], targets)
        self.assertNotIn(no_password, targets)
        candidates = self.accounts.relogin_candidates(limit=10)
        self.assertNotIn(no_password, candidates)
        self.assertEqual(candidates[0], ids[3])

    def test_manual_relogin_success_via_wrapper(self) -> None:
        from app.security.aead import FieldCipher
        from tests.support import bootstrap_for_tests, settings_for

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = settings_for(Path(tmp.name))
        bootstrap_for_tests(settings.paths)
        open_patcher = mock.patch.object(
            relogin_module,
            "open_accounts",
            lambda conn, paths, settings: _open_accounts_for_tests(conn, paths, settings),
        )
        open_patcher.start()
        self.addCleanup(open_patcher.stop)
        cipher = FieldCipher.from_secrets_dir(
            settings.paths.secrets_dir, allow_non_posix=os.name != "posix"
        )
        conn = connect(settings.paths.db_path)
        service = AccountService(conn, cipher)
        account_id = service.create_accounts(
            [_candidate("user7@example.test")], actor="admin"
        )[0]
        conn.close()
        fake, _calls = self._fake_login(
            {"access_token": NEW_ACCESS, "refresh_token": NEW_REFRESH}
        )
        with mock.patch.object(relogin_module, "login_with_password", fake):
            relogin_account(
                settings.paths, settings, account_id, automatic=False
            )
        conn = connect(settings.paths.db_path)
        try:
            view = get_account(conn, account_id)
            self.assertIs(view.status, AccountStatus.ACTIVE)
            self.assertIsNone(view.last_error)
        finally:
            conn.close()

    def test_secrets_never_appear_in_exceptions_or_repr(self) -> None:
        account_id = self._create("user8@example.test")
        self._mark_auth_failed(account_id)
        stored = self.accounts.password_credentials(account_id)
        self.assertNotIn(PASSWORD, repr(stored))
        self.assertNotIn(TOTP_SECRET, repr(stored))
        fake, _calls = self._fake_login(None)
        with mock.patch.object(relogin_module, "login_with_password", fake):
            with self.assertRaises(ReloginError) as ctx:
                attempt_relogin(
                    self.conn, self.accounts, account_id, automatic=False, now=self.now
                )
        rendered = f"{ctx.exception!s}{ctx.exception!r}"
        self.assertNotIn(PASSWORD, rendered)
        self.assertNotIn(TOTP_SECRET, rendered)
        self.assertNotIn("user8@example.test", rendered)


class ManualReloginRouteTests(unittest.TestCase):
    """管理面手动重登按钮：固定错误映射与成功跳转（不联网）。"""

    def setUp(self) -> None:
        from tests.support import HAS_FASTAPI

        if not HAS_FASTAPI:  # pragma: no cover - 本机缺依赖时如实 skip
            self.skipTest("本机未安装 fastapi/httpx（禁止联网安装）")
        import re

        from fastapi.testclient import TestClient

        from app.admin import initial
        from app.admin import routes as admin_routes
        from app.main import create_app
        from app.security.aead import FieldCipher
        from tests.support import bootstrap_for_tests, settings_for

        self._re = re
        self._admin_routes = admin_routes
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = settings_for(Path(tmp.name))
        bootstrap_patcher = mock.patch(
            "app.main.bootstrap", lambda paths: bootstrap_for_tests(paths)
        )
        bootstrap_patcher.start()
        self.addCleanup(bootstrap_patcher.stop)
        cipher_patcher = mock.patch.object(
            admin_routes,
            "_open_cipher",
            lambda paths: FieldCipher.from_secrets_dir(
                paths.secrets_dir, allow_non_posix=os.name != "posix"
            ),
        )
        cipher_patcher.start()
        self.addCleanup(cipher_patcher.stop)
        self.client = TestClient(
            create_app(settings), base_url="https://testserver", follow_redirects=False
        )
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.initial_password = initial.read_initial_password(
            settings.paths.admin_initial_password_path,
            allow_non_posix=os.name != "posix",
        )
        self.csrf = self._sign_in()

    def _csrf_of(self, response) -> str:
        match = self._re.search(r'name="csrf" value="([0-9a-f]{64})"', response.text)
        self.assertIsNotNone(match, msg=response.text)
        return match.group(1)

    def _login(self, password: str):
        page = self.client.get("/admin/login")
        return self.client.post(
            "/admin/login",
            data={"username": "admin", "password": password, "csrf": self._csrf_of(page)},
        )

    def _sign_in(self) -> str:
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        page = self.client.get("/admin/password")
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": "admin",
                "new_password": "changed-password-0123456789",
                "csrf": self._csrf_of(page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(self._login("changed-password-0123456789").status_code, 303)
        listing = self.client.get("/admin/accounts")
        self.assertEqual(listing.status_code, 200, msg=listing.text)
        return self._csrf_of(listing)

    def _post(self):
        return self.client.post(
            f"/admin/accounts/{'a' * 32}/password-login",
            data={"csrf": self.csrf},
        )

    def test_fixed_error_mapping(self) -> None:
        cases = {
            "no_credentials": (400, "账号未保存邮箱/密码"),
            "invalid_totp": (400, "2FA 验证码无效或已过期"),
            "need_verification_code": (400, "账号需要 2FA 验证码；请先保存 TOTP 密钥"),
            "invalid_password": (400, "邮箱或密码错误"),
            "rate_limited": (429, "上游限流，请稍后重试"),
            "login_failed": (502, "登录失败"),
        }
        for code, (status, message) in cases.items():
            with self.subTest(code=code):
                def raiser(*_args, **_kwargs):
                    raise ReloginError(code)

                with mock.patch.object(self._admin_routes, "relogin_account", raiser):
                    response = self._post()
                self.assertEqual(response.status_code, status, msg=response.text)
                self.assertIn(message, response.text)

    def test_success_redirects_to_accounts(self) -> None:
        patched = mock.MagicMock(return_value=None)
        with mock.patch.object(self._admin_routes, "relogin_account", patched):
            response = self._post()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/admin/accounts")
        self.assertEqual(patched.call_count, 1)
        self.assertFalse(patched.call_args.kwargs["automatic"])


if __name__ == "__main__":
    unittest.main()
