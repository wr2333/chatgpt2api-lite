"""管理员服务：登录/会话/CSRF/TTL/改密/事务/无审计与无泄漏。"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.admin import models, repository
from app.admin.models import (
    AdminAuthenticationError,
    AdminInitialFileError,
    AdminPasswordPolicyError,
    AdminSessionInvalid,
)
from app.admin.service import AdminService
from tests.test_accounts_support import make_cipher
from tests.test_admin_support import (
    INITIAL_PASSWORD,
    NEW_PASSWORD,
    NEW_USERNAME,
    audit_rows,
    credential_row,
    open_admin,
    row_text,
    session_rows,
)


class AdminServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.conn, self.service, self.clock, self.path = open_admin(
            self.root / "data"
        )
        self.addCleanup(self.conn.close)
        self.cipher = make_cipher()

    def _count(self, table: str) -> int:
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def test_login_returns_token_and_csrf_but_persists_only_digests(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.assertTrue(result.must_change)
        self.assertRegex(result.session_id, r"^[0-9a-f]{32}$")
        self.assertRegex(result.session_token, r"^[A-Za-z0-9_-]{32,128}$")
        self.assertRegex(result.csrf_token, r"^[0-9a-f]{64}$")
        self.assertNotIn(result.session_token, repr(result))
        self.assertNotIn(result.csrf_token, repr(result))

        rows = session_rows(self.conn)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            row["token_hash"],
            self.cipher.sealed_digest(
                result.session_token, models.ADMIN_SESSION_DIGEST_LABEL
            ),
        )
        text = row_text(row)
        self.assertNotIn(result.session_token, text)
        self.assertNotIn(result.csrf_token, text)
        self.assertNotIn(result.csrf_token, row["token_hash"])
        self.assertNotEqual(
            row["token_hash"],
            self.cipher.sealed_digest(result.session_token, models.ADMIN_CSRF_LABEL),
        )
        self.assertEqual(self._count("audit_log"), 0)

        auth = self.service.authenticate(result.session_token)
        self.assertEqual(auth.session_id, result.session_id)
        self.assertTrue(auth.must_change)
        self.assertNotIn(auth.csrf_token, repr(auth))
        self.assertTrue(self.service.verify_csrf(result.session_token, auth.csrf_token))
        self.assertFalse(
            self.service.verify_csrf(result.session_token, "0" * 64)
        )
        self.assertFalse(self.service.verify_csrf("not-a-session", auth.csrf_token))

    def test_login_without_credentials_fails_uniformly(self) -> None:
        self.conn.execute("DELETE FROM admin_credentials")
        with self.assertRaises(AdminAuthenticationError) as ctx:
            self.service.login("admin", INITIAL_PASSWORD)
        self.assertEqual(str(ctx.exception), "管理员认证失败")
        self.assertEqual(self._count("admin_sessions"), 0)

    def test_login_requires_username_plus_password(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.assertTrue(result.must_change)
        self.assertEqual(self._count("admin_sessions"), 1)
        self.assertEqual(credential_row(self.conn)["username"], "admin")

    def test_wrong_or_malformed_username_fails_uniformly(self) -> None:
        messages = set()
        for username in (
            "administrator",
            "Admin",
            "",
            "bad name",
            "名字",
            None,
            1,
            b"admin",
        ):
            with self.subTest(username=username):
                with self.assertRaises(AdminAuthenticationError) as ctx:
                    self.service.login(username, INITIAL_PASSWORD)
                messages.add(str(ctx.exception))
        self.assertEqual(messages, {"管理员认证失败"})
        # 用户名错误一律不建会话，也不改凭据行。
        self.assertEqual(self._count("admin_sessions"), 0)
        self.assertEqual(credential_row(self.conn)["username"], "admin")
        self.assertEqual(credential_row(self.conn)["failed_attempts"], 0)

    def test_failed_logins_have_identical_error_and_no_lockout_state(self) -> None:
        messages = set()
        for password in ("wrong-password-012345", "", "x" * 300, None):
            with self.subTest(password=password):
                with self.assertRaises(AdminAuthenticationError) as ctx:
                    self.service.login("admin", password)
                messages.add(str(ctx.exception))
        self.assertEqual(messages, {"管理员认证失败"})
        # 登录已无失败计数/锁定：失败一律不写 failed_attempts/locked_until。
        self.assertEqual(credential_row(self.conn)["failed_attempts"], 0)
        self.assertIsNone(credential_row(self.conn)["locked_until"])

    def test_repeated_failures_do_not_lock_or_backoff(self) -> None:
        for _ in range(10):
            with self.assertRaises(AdminAuthenticationError):
                self.service.login("admin", "wrong-password-012345")
            row = credential_row(self.conn)
            self.assertEqual(row["failed_attempts"], 0)
            self.assertIsNone(row["locked_until"])
        # 连续失败后正确密码立即生效（无锁定、无退避、无计数字段写入）。
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.assertTrue(result.must_change)
        row = credential_row(self.conn)
        self.assertEqual(row["failed_attempts"], 0)
        self.assertIsNone(row["locked_until"])

    def test_session_slides_idle_but_never_past_absolute(self) -> None:
        start = self.clock.value
        result = self.service.login("admin", INITIAL_PASSWORD)
        absolute = models.add_seconds(
            models.SESSION_ABSOLUTE_TTL_SECONDS, base=start
        )
        self.clock.advance(1_000)
        self.service.authenticate(result.session_token)
        row = session_rows(self.conn)[0]
        self.assertEqual(row["last_seen_at"], self.clock.value)
        self.assertEqual(
            row["idle_expires_at"],
            models.add_seconds(models.SESSION_IDLE_TTL_SECONDS, base=self.clock.value),
        )

        # 接近绝对上限前持续滑动，续期被钳制在绝对过期时间。
        for _ in range(42):
            self.clock.advance(1_000)
            self.service.authenticate(result.session_token)
        self.assertEqual(self.clock.value, models.add_seconds(43_000, base=start))
        row = session_rows(self.conn)[0]
        self.assertEqual(row["idle_expires_at"], absolute)
        self.assertLessEqual(row["idle_expires_at"], absolute)

        self.clock.set(absolute)
        with self.assertRaises(AdminSessionInvalid):
            self.service.authenticate(result.session_token)
        self.assertEqual(self._count("admin_sessions"), 0)

    def test_idle_expiry_rejects_and_deletes_session(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.clock.advance(models.SESSION_IDLE_TTL_SECONDS)
        with self.assertRaises(AdminSessionInvalid):
            self.service.authenticate(result.session_token)
        self.assertEqual(self._count("admin_sessions"), 0)

    def test_login_purges_expired_sessions_before_creating_new(self) -> None:
        first = self.service.login("admin", INITIAL_PASSWORD)
        second = self.service.login("admin", INITIAL_PASSWORD)
        self.assertEqual(self._count("admin_sessions"), 2)
        self.clock.advance(models.SESSION_IDLE_TTL_SECONDS)
        third = self.service.login("admin", INITIAL_PASSWORD)
        rows = session_rows(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], third.session_id)
        for token in (first.session_token, second.session_token):
            with self.assertRaises(AdminSessionInvalid):
                self.service.authenticate(token)

    def test_purge_expired_sessions_method_is_safe_and_counted(self) -> None:
        self.service.login("admin", INITIAL_PASSWORD)
        self.assertEqual(self.service.purge_expired_sessions(), 0)
        self.clock.advance(models.SESSION_IDLE_TTL_SECONDS)
        self.assertEqual(self.service.purge_expired_sessions(), 1)
        self.assertEqual(self.service.purge_expired_sessions(), 0)

    def test_logout_is_idempotent_and_invalidates_session(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.assertTrue(self.service.logout(result.session_token))
        self.assertFalse(self.service.logout(result.session_token))
        self.assertFalse(self.service.logout("not-a-session"))
        self.assertFalse(self.service.logout(None))
        with self.assertRaises(AdminSessionInvalid):
            self.service.authenticate(result.session_token)

    # ------------------------------------------------- 授权入口 authenticate_csrf
    # ---------------------------------------------------------- 预登录 CSRF
    def test_prelogin_csrf_is_domain_separated_and_not_persisted(self) -> None:
        seed = "prelogin-seed-0123456789abcdef0123"
        token = self.service.prelogin_csrf(seed)
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertNotEqual(
            token, self.cipher.sealed_digest(seed, models.ADMIN_CSRF_LABEL)
        )
        self.assertNotEqual(
            token,
            self.cipher.sealed_digest(seed, models.ADMIN_SESSION_DIGEST_LABEL),
        )
        self.assertTrue(self.service.verify_prelogin_csrf(seed, token))
        self.assertFalse(self.service.verify_prelogin_csrf(seed + "x", token))
        self.assertFalse(
            self.service.verify_prelogin_csrf(seed, token[:-1] + ("0" if token[-1] != "0" else "1"))
        )
        self.assertFalse(self.service.verify_prelogin_csrf("short", token))
        self.assertFalse(self.service.verify_prelogin_csrf(seed, "not-a-digest"))
        self.assertEqual(self._count("admin_sessions"), 0)
        self.assertEqual(self._count("admin_credentials"), 1)
        self.assertNotIn(token, row_text(credential_row(self.conn)))

    def test_prelogin_csrf_matches_deterministic_digest(self) -> None:
        seed = "prelogin-seed-0123456789abcdef0123"
        expected = self.cipher.sealed_digest(
            seed, models.ADMIN_PRELOGIN_CSRF_LABEL
        )
        self.assertEqual(self.service.prelogin_csrf(seed), expected)

    def test_invalid_csrf_does_not_touch_or_slide_session(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.clock.advance(100)
        row = session_rows(self.conn)[0]
        before = (
            row["last_seen_at"],
            row["idle_expires_at"],
            row["absolute_expires_at"],
        )
        wrong_digest = ("0" if result.csrf_token[0] != "0" else "1") + result.csrf_token[1:]
        self.assertNotEqual(wrong_digest, result.csrf_token)
        # CSRF 未匹配就不允许写会话行。
        with mock.patch.object(
            repository,
            "touch_session",
            side_effect=AssertionError("CSRF 失败不得 touch 会话"),
        ):
            for supplied in (wrong_digest, "", "0" * 63, None, 12345):
                with self.subTest(supplied=repr(supplied)):
                    with self.assertRaises(AdminAuthenticationError) as ctx:
                        self.service.authenticate_csrf(result.session_token, supplied)
                    self.assertEqual(str(ctx.exception), "管理员认证失败")
        row = session_rows(self.conn)[0]
        self.assertEqual(
            (
                row["last_seen_at"],
                row["idle_expires_at"],
                row["absolute_expires_at"],
            ),
            before,
        )
        # 会话仍然有效：正确的 CSRF 可以继续使用同一会话。
        auth = self.service.authenticate_csrf(
            result.session_token, result.csrf_token
        )
        self.assertEqual(auth.session_id, result.session_id)
        self.assertTrue(auth.must_change)

    def test_valid_csrf_touches_session_but_never_past_absolute(self) -> None:
        start = self.clock.value
        result = self.service.login("admin", INITIAL_PASSWORD)
        absolute = models.add_seconds(
            models.SESSION_ABSOLUTE_TTL_SECONDS, base=start
        )
        self.clock.advance(1_000)
        auth = self.service.authenticate_csrf(
            result.session_token, result.csrf_token
        )
        row = session_rows(self.conn)[0]
        self.assertEqual(row["last_seen_at"], self.clock.value)
        self.assertEqual(
            row["idle_expires_at"],
            models.add_seconds(models.SESSION_IDLE_TTL_SECONDS, base=self.clock.value),
        )
        self.assertEqual(row["absolute_expires_at"], absolute)
        for _ in range(42):
            self.clock.advance(1_000)
            self.service.authenticate_csrf(result.session_token, auth.csrf_token)
        row = session_rows(self.conn)[0]
        self.assertEqual(row["idle_expires_at"], absolute)
        self.assertLessEqual(row["last_seen_at"], absolute)
        self.clock.set(absolute)
        with self.assertRaises(AdminAuthenticationError):
            self.service.authenticate_csrf(result.session_token, auth.csrf_token)
        self.assertEqual(self._count("admin_sessions"), 0)

    def test_csrf_rejected_after_logout_expiry_and_password_change(self) -> None:
        first = self.service.login("admin", INITIAL_PASSWORD)
        self.assertTrue(self.service.logout(first.session_token))
        with self.assertRaises(AdminAuthenticationError):
            self.service.authenticate_csrf(first.session_token, first.csrf_token)

        second = self.service.login("admin", INITIAL_PASSWORD)
        self.clock.advance(models.SESSION_IDLE_TTL_SECONDS)
        with self.assertRaises(AdminAuthenticationError) as ctx:
            self.service.authenticate_csrf(second.session_token, second.csrf_token)
        self.assertEqual(str(ctx.exception), "管理员认证失败")
        self.assertEqual(self._count("admin_sessions"), 0)

        third = self.service.login("admin", INITIAL_PASSWORD)
        self.service.change_password(
            third.session_token, INITIAL_PASSWORD, NEW_USERNAME, NEW_PASSWORD
        )
        with self.assertRaises(AdminAuthenticationError):
            self.service.authenticate_csrf(third.session_token, third.csrf_token)
        self.assertEqual(self._count("admin_sessions"), 0)

    def test_csrf_errors_are_fixed_and_contain_no_token_or_db_text(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        messages: list[str] = []
        for token, supplied in (
            ("not-a-session", result.csrf_token),
            (result.session_token, "0" * 64),
            (result.session_token, None),
            (None, None),
        ):
            with self.subTest(csrf=repr(supplied)):
                with self.assertRaises(AdminAuthenticationError) as ctx:
                    self.service.authenticate_csrf(token, supplied)
                self.assertEqual(str(ctx.exception), "管理员认证失败")
                messages.extend((str(ctx.exception), repr(ctx.exception)))
        with mock.patch.object(
            repository,
            "touch_session",
            side_effect=sqlite3.Error("SECRET-SQL-TEXT"),
        ):
            with self.assertRaises(models.AdminError) as ctx2:
                self.service.authenticate_csrf(
                    result.session_token, result.csrf_token
                )
        self.assertEqual(str(ctx2.exception), "管理员会话校验失败")
        messages.extend((str(ctx2.exception), repr(ctx2.exception)))
        joined = "\n".join(messages)
        self.assertNotIn(result.session_token, joined)
        self.assertNotIn(result.csrf_token, joined)
        self.assertNotIn("SECRET-SQL-TEXT", joined)
        self.assertNotIn(INITIAL_PASSWORD, joined)

    def test_change_password_updates_verifier_clears_sessions_and_deletes_file(self) -> None:
        first = self.service.login("admin", INITIAL_PASSWORD)
        second = self.service.login("admin", INITIAL_PASSWORD)
        self.assertTrue(self.path.exists())
        self.service.change_password(
            first.session_token, INITIAL_PASSWORD, NEW_USERNAME, NEW_PASSWORD
        )
        row = credential_row(self.conn)
        self.assertEqual(row["must_change"], 0)
        # 改密同时更新用户名。
        self.assertEqual(row["username"], NEW_USERNAME)
        self.assertTrue(
            self.service._hasher.verify(NEW_PASSWORD, row["password_verifier"])
        )
        self.assertNotIn(NEW_PASSWORD, row["password_verifier"])
        self.assertNotIn(INITIAL_PASSWORD, row["password_verifier"])
        self.assertEqual(self._count("admin_sessions"), 0)
        self.assertFalse(self.path.exists())
        for token in (first.session_token, second.session_token):
            with self.assertRaises(AdminSessionInvalid):
                self.service.authenticate(token)
        # 旧用户名 + 旧密码、新用户名 + 旧密码都不再能登录。
        for username in ("admin", NEW_USERNAME):
            with self.assertRaises(AdminAuthenticationError):
                self.service.login(username, INITIAL_PASSWORD)
        with self.assertRaises(AdminAuthenticationError):
            self.service.login("admin", NEW_PASSWORD)
        result = self.service.login(NEW_USERNAME, NEW_PASSWORD)
        self.assertFalse(result.must_change)
        auth = self.service.authenticate(result.session_token)
        self.assertEqual(auth.username, NEW_USERNAME)
        self.assertEqual(self._count("audit_log"), 0)

    def test_short_initial_password_login_and_current_password_are_allowed(self) -> None:
        """初始密码固定为 admin（短口令）：登录/当前密码只校验形态。"""
        short = models.DEFAULT_ADMIN_PASSWORD
        self.assertEqual(short, "admin")
        self.conn.execute(
            "UPDATE admin_credentials SET password_verifier = ? WHERE id = 1",
            (self.service._hasher.hash_initial(short),),
        )
        self.path.write_text(short + "\n", encoding="utf-8")
        self.conn.commit()
        result = self.service.login("admin", short)
        self.assertTrue(result.must_change)
        self.service.change_password(
            result.session_token, short, NEW_USERNAME, NEW_PASSWORD
        )
        self.assertEqual(credential_row(self.conn)["username"], NEW_USERNAME)
        self.assertTrue(
            self.service._hasher.verify(
                NEW_PASSWORD, credential_row(self.conn)["password_verifier"]
            )
        )
        self.assertFalse(self.path.exists())

    def test_change_password_requires_valid_session_and_current_password(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        with self.assertRaises(AdminAuthenticationError):
            self.service.change_password(
                result.session_token, "wrong-password-012345", NEW_USERNAME, NEW_PASSWORD
            )
        row = credential_row(self.conn)
        self.assertEqual(row["must_change"], 1)
        self.assertEqual(row["username"], "admin")
        self.assertEqual(self._count("admin_sessions"), 1)
        self.assertTrue(self.path.exists())
        # 用户名先于会话/密码校验：非法用户名固定策略错误且零写入。
        for candidate in ("", "bad name", "名", None, 1, "a" * 65):
            with self.subTest(username=repr(candidate)):
                with self.assertRaises(models.AdminUsernamePolicyError):
                    self.service.change_password(
                        result.session_token, INITIAL_PASSWORD, candidate, NEW_PASSWORD
                    )
        self.assertEqual(credential_row(self.conn)["username"], "admin")
        with self.assertRaises(AdminSessionInvalid):
            self.service.change_password(
                "not-a-session", INITIAL_PASSWORD, NEW_USERNAME, NEW_PASSWORD
            )

    def test_change_password_validates_new_password_before_writing(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        before = credential_row(self.conn)["password_verifier"]
        for candidate in ("short", "a" * 257, "valid-password-\x00-tail"):
            with self.subTest(candidate=repr(candidate)):
                with self.assertRaises(AdminPasswordPolicyError):
                    self.service.change_password(
                        result.session_token, INITIAL_PASSWORD, NEW_USERNAME, candidate
                    )
        self.assertEqual(credential_row(self.conn)["password_verifier"], before)
        self.assertEqual(credential_row(self.conn)["username"], "admin")
        self.assertEqual(self._count("admin_sessions"), 1)
        self.assertTrue(self.path.exists())

    def test_change_password_file_cleanup_failure_is_fixed_and_safe(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        with mock.patch(
            "app.admin.service.initial_files.delete_initial_password_file",
            side_effect=models.AdminInitializationError("SECRET path"),
        ):
            with self.assertRaises(AdminInitialFileError) as ctx:
                self.service.change_password(
                    result.session_token, INITIAL_PASSWORD, NEW_USERNAME, NEW_PASSWORD
                )
        message = str(ctx.exception)
        self.assertEqual(message, "初始密码文件清理失败")
        self.assertNotIn("SECRET", message)
        self.assertNotIn(str(self.path), message)
        # 用户名/密码与会话变更已提交（安全），遗留文件由下次 bootstrap 清理。
        self.assertEqual(credential_row(self.conn)["must_change"], 0)
        self.assertEqual(credential_row(self.conn)["username"], NEW_USERNAME)
        self.assertEqual(self._count("admin_sessions"), 0)
        self.assertTrue(self.path.exists())
        from app.admin import initial

        cleanup = initial.ensure_initial_admin(
            self.conn,
            path=self.path,
            hasher=self.service._hasher,
            allow_non_posix=os.name != "posix",
            now=self.clock.value,
        )
        self.assertTrue(cleanup.removed_stale_password_file)
        self.assertFalse(self.path.exists())

    def test_nested_transaction_rollback_reverts_login_and_session(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.assertEqual(self._count("admin_sessions"), 1)
        self.conn.execute("ROLLBACK")
        self.assertEqual(self._count("admin_sessions"), 0)
        with self.assertRaises(AdminSessionInvalid):
            self.service.authenticate(result.session_token)

    def test_nested_change_password_does_not_delete_file_until_bootstrap(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        self.conn.execute("BEGIN IMMEDIATE")
        self.service.change_password(
            result.session_token, INITIAL_PASSWORD, NEW_USERNAME, NEW_PASSWORD
        )
        self.conn.execute("ROLLBACK")
        # 外层回滚后数据库仍是初始密码/用户名/must_change；文件未被提前删除。
        row = credential_row(self.conn)
        self.assertEqual(row["must_change"], 1)
        self.assertEqual(row["username"], "admin")
        self.assertTrue(self.path.exists())
        self.service.login("admin", INITIAL_PASSWORD)

    def test_nested_failure_does_not_rollback_outer_writes(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES ('k', '{}', ?)",
            (self.clock.value,),
        )
        with self.assertRaises(AdminAuthenticationError):
            self.service.login("admin", "wrong-password-012345")
        self.conn.execute("COMMIT")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0], 1)
        # 失败登录不再写入失败计数。
        self.assertEqual(credential_row(self.conn)["failed_attempts"], 0)

    def test_all_session_and_csrf_values_absent_from_database_text(self) -> None:
        result = self.service.login("admin", INITIAL_PASSWORD)
        auth = self.service.authenticate(result.session_token)
        texts = [row_text(row) for row in session_rows(self.conn)]
        texts.append(row_text(credential_row(self.conn)))
        combined = "\n".join(texts)
        self.assertNotIn(result.session_token, combined)
        self.assertNotIn(result.csrf_token, combined)
        self.assertNotIn(auth.csrf_token, combined)
        self.assertNotIn(INITIAL_PASSWORD, combined)

    def test_foreign_keys_must_be_enabled(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        with self.assertRaises(models.AdminError):
            AdminService(conn, make_cipher())


if __name__ == "__main__":
    unittest.main()
