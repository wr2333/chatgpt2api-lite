"""AccountService：加密入库、去重优先级、状态机、刷新、审计与删除。"""

from __future__ import annotations

import dataclasses
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.accounts import repository
from app.accounts.models import (
    ACCOUNT_LIST_PAGE_SIZE,
    ALLOWED_TRANSITIONS,
    AUDIT_ACTIONS,
    AccountCandidate,
    AccountError,
    AccountNotFound,
    AccountStatus,
    AdminAccountListItem,
    AdminAccountPage,
    DuplicateAccount,
    InvalidTransition,
    ManualRefreshResult,
    RefreshMetadata,
    SourceType,
    ValidationError,
    can_transition,
    mask_local_id,
)
from app.accounts.service import AccountService
from tests.test_accounts_support import (
    FAKE_ACCESS_TOKEN,
    FAKE_EMAIL,
    FAKE_ID_TOKEN,
    FAKE_PASSWORD,
    FAKE_REFRESH_TOKEN,
    audit_actions,
    audit_rows,
    candidate,
    insert_account_row,
    insert_secret_row,
    jwt_token,
    make_cipher,
    open_migrated_db,
    set_account_status,
)

ACCOUNTS_DIR = Path(__file__).resolve().parent.parent / "app" / "accounts"

EXPECTED_TRANSITIONS = {
    "active": {"quota_exhausted", "pending_manual_oauth", "disabled", "error"},
    "quota_exhausted": {"active", "pending_manual_oauth", "disabled", "error"},
    "pending_manual_oauth": {"active", "disabled", "error"},
    "error": {"active", "quota_exhausted", "pending_manual_oauth", "disabled"},
    "disabled": {"active"},
}


class AccountServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "db" / "app.sqlite3"
        self.conn = open_migrated_db(self.db_path.parent)
        self.addCleanup(self.conn.close)
        self.service = AccountService(self.conn, make_cipher())

    def create(self, **overrides):
        return self.service.create_account(candidate(**overrides))

    def _set_state(self, account_id: str, status: AccountStatus) -> None:
        set_account_status(self.conn, account_id, status)

    # ---------------------------------------------------------------- 创建
    def test_create_returns_safe_view_writes_secrets_and_audit(self) -> None:
        view = self.create(
            refresh_token=FAKE_REFRESH_TOKEN,
            id_token=FAKE_ID_TOKEN,
            email="  User@Example.Test ",
            password=FAKE_PASSWORD,
            account_id="ext-fake-1",
            plan_type="plus",
        )
        self.assertRegex(view.id, r"^[0-9a-f]{32}$")
        self.assertEqual(view.account_id, "ext-fake-1")
        self.assertEqual(view.source_type, SourceType.CPA)
        self.assertEqual(view.status, AccountStatus.ACTIVE)
        self.assertFalse(view.disabled)
        self.assertEqual(view.email_hash, self.service._email_hash("user@example.test"))
        self.assertTrue(view.created_at.endswith("Z"))
        self.assertTrue(view.updated_at.endswith("Z"))

        fields = repository.secret_fields(self.conn, view.id)
        self.assertEqual(
            set(fields),
            {"access_token", "refresh_token", "id_token", "email", "password"},
        )
        rows = audit_rows(self.conn)
        self.assertEqual([row["action"] for row in rows], ["account.create"])
        self.assertEqual(rows[0]["actor"], "admin")
        self.assertEqual(rows[0]["target_ref"], view.id)

        view_text = repr(view)
        for secret in (FAKE_ACCESS_TOKEN, FAKE_REFRESH_TOKEN, FAKE_EMAIL, FAKE_PASSWORD):
            self.assertNotIn(secret, view_text)

    def test_batch_create_persists_email_hint(self) -> None:
        views = self.service.create_accounts(
            [
                candidate(
                    email="batch.user@example.test",
                )
            ]
        )
        self.assertEqual(len(views), 1)
        stored = repository.get_account(self.conn, views[0])
        self.assertEqual(stored.email_hint, "b***@example.test")

    def test_backfill_email_hints_updates_only_missing_masked_email(self) -> None:
        view = self.create(email="history.user@example.test")
        self.conn.execute("UPDATE accounts SET email_hint = NULL WHERE id = ?", (view.id,))
        self.conn.commit()
        self.assertEqual(self.service.backfill_email_hints(), 1)
        stored = repository.get_account(self.conn, view.id)
        self.assertEqual(stored.email_hint, "h***@example.test")
        self.assertEqual(self.service.backfill_email_hints(), 0)

    def test_duplicate_priority_is_account_id_then_jwt_sub_then_email(self) -> None:
        self.create(
            account_id="ext-1",
            access_token=jwt_token("sub-1"),
            email="User@Example.test",
        )
        cases = (
            (
                {
                    "account_id": "ext-1",
                    "access_token": jwt_token("sub-9"),
                    "email": "other@example.test",
                },
                "account_id",
            ),
            (
                {
                    "account_id": "ext-2",
                    "access_token": jwt_token("sub-1"),
                    "email": "other@example.test",
                },
                "jwt_sub",
            ),
            (
                {
                    "account_id": "ext-3",
                    "access_token": jwt_token("sub-3"),
                    "email": "  USER@example.TEST ",
                },
                "email",
            ),
        )
        for overrides, reason in cases:
            with self.subTest(reason=reason):
                with self.assertRaises(DuplicateAccount) as ctx:
                    self.create(**overrides)
                self.assertEqual(ctx.exception.reason, reason)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 1
        )
        self.assertEqual(audit_actions(self.conn), ["account.create"])

    def test_jwt_sub_is_derived_locally_for_dedupe(self) -> None:
        token = jwt_token("fake-sub-derived")
        first = self.create(access_token=token)
        self.assertEqual(first.jwt_sub, "fake-sub-derived")
        with self.assertRaises(DuplicateAccount) as ctx:
            self.create(access_token=token)
        self.assertEqual(ctx.exception.reason, "jwt_sub")

    def test_candidate_cannot_supply_or_override_jwt_sub(self) -> None:
        field_names = {item.name for item in dataclasses.fields(AccountCandidate)}
        self.assertNotIn("jwt_sub", field_names)
        with self.assertRaises(TypeError):
            AccountCandidate(  # type: ignore[call-arg]
                source_type=SourceType.CPA,
                access_token=jwt_token("sub-from-token"),
                jwt_sub="sub-claimed-by-importer",
            )
        # 库中 jwt_sub 永远来自 token 本地解析，不是候选声称值
        view = self.create(access_token=jwt_token("sub-from-token"))
        self.assertEqual(view.jwt_sub, "sub-from-token")
        with self.assertRaises(DuplicateAccount) as ctx:
            self.create(access_token=jwt_token("sub-from-token"))
        self.assertEqual(ctx.exception.reason, "jwt_sub")

    def test_disabled_candidate_is_written_as_disabled_status(self) -> None:
        view = self.create(disabled=True)
        self.assertEqual(view.status, AccountStatus.DISABLED)
        self.assertTrue(view.disabled)
        row = self.conn.execute(
            "SELECT status, disabled FROM accounts WHERE id = ?", (view.id,)
        ).fetchone()
        self.assertEqual((row["status"], row["disabled"]), ("disabled", 1))
        self.assertEqual(audit_actions(self.conn), ["account.create"])

        enabled = self.service.enable(view.id)
        self.assertEqual(enabled.status, AccountStatus.ACTIVE)
        self.assertFalse(enabled.disabled)
        self.assertEqual(
            audit_actions(self.conn), ["account.create", "account.status.change"]
        )

    def test_disabled_candidate_only_accepts_real_bool(self) -> None:
        for value in (1, 0, "true", None):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    AccountCandidate(
                        source_type=SourceType.CPA,
                        access_token=FAKE_ACCESS_TOKEN,
                        disabled=value,  # type: ignore[arg-type]
                    )

    def test_access_token_is_never_a_dedupe_key(self) -> None:
        first = self.create(access_token="opaque-fake-token-without-jwt")
        second = self.create(access_token="opaque-fake-token-without-jwt")
        self.assertNotEqual(first.id, second.id)
        self.assertNotEqual(first.id, "opaque-fake-token-without-jwt")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 2
        )

    def test_email_normalisation_prevents_case_and_space_duplicates(self) -> None:
        self.create(email="User@Example.TEST")
        with self.assertRaises(DuplicateAccount) as ctx:
            self.create(email="  user@example.test  ")
        self.assertEqual(ctx.exception.reason, "email")

    def test_quota_snapshot_limits_and_metadata(self) -> None:
        view = self.create(
            quota_snapshot={"remaining": 0, "plan": "fake"},
            quota_reset_at="2025-02-03T04:05:06Z",
        )
        self.assertEqual(view.quota_snapshot, {"remaining": 0, "plan": "fake"})
        self.assertEqual(view.quota_reset_at, "2025-02-03T04:05:06Z")
        self.assertIsNone(self.create(quota_reset_at="").quota_reset_at)

        for value in ([], "text", ["x"], 5):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    candidate(quota_snapshot=value)
        with self.assertRaises(ValidationError):
            candidate(quota_snapshot={"blob": "x" * 4100})
        for timestamp in ("2025-13-40T99:99:99Z", "2025-01-01 00:00:00", "now"):
            with self.subTest(timestamp=timestamp):
                with self.assertRaises(ValidationError):
                    candidate(quota_reset_at=timestamp)

    def test_totp_secret_is_normalized_stored_and_hidden(self) -> None:
        view = self.create(totp_secret="jbswy3dp ehpk3pxp")
        self.assertIn("totp_secret", repository.secret_fields(self.conn, view.id))
        self.assertEqual(
            self.service.read_temporary_credentials(view.id, fields=["totp_secret"]),
            {"totp_secret": "JBSWY3DPEHPK3PXP"},
        )
        self.assertNotIn("JBSWY3DP", repr(view))
        self.assertFalse(hasattr(view, "totp_secret"))

        for value in (None, ""):
            with self.subTest(value=value):
                self.assertIsNone(candidate(totp_secret=value).totp_secret)
        self.assertEqual(
            candidate(
                totp_secret="otpauth://totp/Example?secret=JBSWY3DPEHPK3PXP&issuer=x"
            ).totp_secret,
            "JBSWY3DPEHPK3PXP",
        )
        self.assertEqual(
            candidate(totp_secret="mzxw-6ytb oi==").totp_secret, "MZXW6YTBOI"
        )
        for value in ("not base32!", 123, "ABC", ["JBSWY3DPEHPK3PXP"]):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as ctx:
                    candidate(totp_secret=value)
                self.assertNotIn(str(value), str(ctx.exception))
        with self.assertRaises(ValidationError) as ctx:
            candidate(totp_secret="otpauth://totp/Example?issuer=x")
        self.assertNotIn("issuer", str(ctx.exception))

    def test_candidate_repr_hides_sensitive_fields(self) -> None:
        item = candidate(
            refresh_token=FAKE_REFRESH_TOKEN,
            email=FAKE_EMAIL,
            password=FAKE_PASSWORD,
            id_token=FAKE_ID_TOKEN,
        )
        text = repr(item)
        for secret in (
            FAKE_ACCESS_TOKEN,
            FAKE_REFRESH_TOKEN,
            FAKE_ID_TOKEN,
            FAKE_EMAIL,
            FAKE_PASSWORD,
        ):
            self.assertNotIn(secret, text)

    def test_service_requires_foreign_keys_on(self) -> None:
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.addCleanup(self.conn.execute, "PRAGMA foreign_keys=ON")
        with self.assertRaises(AccountError) as ctx:
            AccountService(self.conn, make_cipher())
        self.assertIn("外键", str(ctx.exception))
        self.conn.execute("PRAGMA foreign_keys=ON")
        AccountService(self.conn, make_cipher())

    # ---------------------------------------------------------------- 事务
    def test_create_inside_existing_transaction_uses_savepoint(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            first = self.service.create_account(candidate(account_id="ext-tx-1"))
            second = self.service.create_account(candidate(account_id="ext-tx-2"))
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 2
        )
        self.assertEqual(
            {first.account_id, second.account_id}, {"ext-tx-1", "ext-tx-2"}
        )

    def test_nested_savepoint_rollback_does_not_abort_outer_transaction(self) -> None:
        with self.service._transaction():
            first = self.service.create_account(candidate(account_id="ext-outer"))
            with self.assertRaises(DuplicateAccount):
                # duplicate 在内部 savepoint 内抛出，只回滚内部保存点
                self.service.create_account(candidate(account_id="ext-outer"))
            second = self.service.create_account(candidate(account_id="ext-second"))
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 2
        )
        self.assertNotEqual(first.id, second.id)
        self.assertFalse(self.conn.in_transaction)

    # -------------------------------------------------- 数据库约束错误映射
    def test_create_maps_only_accounts_unique_violations_to_duplicate(self) -> None:
        cases = (
            ("UNIQUE constraint failed: accounts.account_id", "account_id"),
            ("UNIQUE constraint failed: accounts.jwt_sub", "jwt_sub"),
            ("UNIQUE constraint failed: accounts.email_hash", "email"),
        )
        for message, reason in cases:
            with self.subTest(reason=reason):
                with mock.patch.object(
                    repository,
                    "insert_account",
                    side_effect=sqlite3.IntegrityError(message),
                ):
                    with self.assertRaises(DuplicateAccount) as ctx:
                        self.create(account_id="marker-ext-value")
                self.assertEqual(ctx.exception.reason, reason)
                self.assertNotIn("marker-ext-value", str(ctx.exception))
                self.assertEqual(
                    self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0
                )
                self.assertEqual(audit_actions(self.conn), [])

    def test_create_maps_real_unique_violation_race_to_duplicate(self) -> None:
        self.create(account_id="ext-race", email="race@example.test")
        # 模拟并发竞争：事务内查重未命中，INSERT 时触发真实 partial unique index。
        with mock.patch.object(repository, "find_duplicate", return_value=None):
            with self.assertRaises(DuplicateAccount) as ctx:
                self.create(account_id="ext-race", email="other@example.test")
        self.assertEqual(ctx.exception.reason, "account_id")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 1
        )
        self.assertEqual(audit_actions(self.conn), ["account.create"])

    def test_create_maps_other_integrity_errors_to_safe_account_error(self) -> None:
        messages = (
            "CHECK constraint failed: accounts",
            "FOREIGN KEY constraint failed",
            "NOT NULL constraint failed: accounts.source_type",
            # account_secrets 的主键冲突不是账号去重依据
            "UNIQUE constraint failed: account_secrets.account_id, account_secrets.field",
        )
        for message in messages:
            with self.subTest(message=message):
                with mock.patch.object(
                    repository,
                    "insert_account",
                    side_effect=sqlite3.IntegrityError(message),
                ):
                    with self.assertRaises(AccountError) as ctx:
                        self.create(account_id="marker-constraint-value")
                self.assertNotIsInstance(ctx.exception, DuplicateAccount)
                self.assertEqual(str(ctx.exception), "账号写入违反数据库约束")
                self.assertNotIn("marker-constraint-value", str(ctx.exception))
                self.assertEqual(audit_actions(self.conn), [])

    def test_update_credentials_maps_integrity_errors_safely(self) -> None:
        account = self.create(email="first@example.test")
        with mock.patch.object(
            repository,
            "upsert_secret",
            side_effect=sqlite3.IntegrityError("CHECK constraint failed: account_secrets"),
        ):
            with self.assertRaises(AccountError) as ctx:
                self.service.update_credentials(account.id, access_token="marker-new-token")
        self.assertNotIsInstance(ctx.exception, DuplicateAccount)
        self.assertEqual(str(ctx.exception), "凭据更新违反数据库约束")
        self.assertNotIn("marker-new-token", str(ctx.exception))
        self.assertEqual(
            self.service.read_temporary_credentials(account.id, fields=["access_token"]),
            {"access_token": FAKE_ACCESS_TOKEN},
        )
        self.assertEqual(audit_actions(self.conn), ["account.create"])

        with mock.patch.object(
            repository,
            "update_metadata",
            side_effect=sqlite3.IntegrityError(
                "UNIQUE constraint failed: accounts.email_hash"
            ),
        ):
            with self.assertRaises(DuplicateAccount) as ctx:
                self.service.update_credentials(account.id, email="second@example.test")
        self.assertEqual(ctx.exception.reason, "email")

    def test_update_credentials_maps_real_email_unique_violation(self) -> None:
        first = self.create(email="first@example.test")
        second = self.create(email="second@example.test")
        # 模拟并发竞争：查重未命中，UPDATE 时触发真实 partial unique index。
        with mock.patch.object(repository, "find_by", return_value=None):
            with self.assertRaises(DuplicateAccount) as ctx:
                self.service.update_credentials(second.id, email="first@example.test")
        self.assertEqual(ctx.exception.reason, "email")
        self.assertEqual(
            repository.get_account(self.conn, second.id).email_hash,
            self.service._email_hash("second@example.test"),
        )
        self.assertEqual(
            repository.get_account(self.conn, first.id).email_hash,
            self.service._email_hash("first@example.test"),
        )

    # ---------------------------------------------------------------- 状态机
    def test_transition_graph_matches_frozen_whitelist(self) -> None:
        for current in AccountStatus:
            for target in AccountStatus:
                with self.subTest(current=current.value, target=target.value):
                    expected = target.value in EXPECTED_TRANSITIONS[current.value]
                    self.assertEqual(can_transition(current, target), expected)
                    self.assertEqual(
                        target.value in {s.value for s in ALLOWED_TRANSITIONS[current]},
                        expected,
                    )

    def test_every_allowed_transition_writes_status_and_one_audit(self) -> None:
        account = self.create()
        for current_name, targets in EXPECTED_TRANSITIONS.items():
            for target_name in sorted(targets):
                with self.subTest(current=current_name, target=target_name):
                    self._set_state(account.id, AccountStatus(current_name))
                    self.conn.execute("DELETE FROM audit_log")
                    view = self.service.set_status(account.id, target_name)
                    self.assertEqual(view.status.value, target_name)
                    self.assertEqual(view.disabled, target_name == "disabled")
                    self.assertEqual(audit_actions(self.conn), ["account.status.change"])
                    row = self.conn.execute(
                        "SELECT disabled FROM accounts WHERE id = ?", (account.id,)
                    ).fetchone()
                    self.assertEqual(row[0], 1 if target_name == "disabled" else 0)

    def test_invalid_transition_writes_nothing_and_no_audit(self) -> None:
        account = self.create()
        statuses = [status.value for status in AccountStatus]
        for current_name in statuses:
            for target_name in statuses:
                if target_name == current_name:
                    continue
                if target_name in EXPECTED_TRANSITIONS[current_name]:
                    continue
                with self.subTest(current=current_name, target=target_name):
                    self._set_state(account.id, AccountStatus(current_name))
                    self.conn.execute("DELETE FROM audit_log")
                    before = repository.get_account(self.conn, account.id)
                    with self.assertRaises(InvalidTransition):
                        self.service.set_status(account.id, target_name)
                    after = repository.get_account(self.conn, account.id)
                    self.assertEqual(before, after)
                    self.assertEqual(audit_actions(self.conn), [])

    def test_same_status_is_a_noop_without_write_or_audit(self) -> None:
        account = self.create()
        for status in AccountStatus:
            with self.subTest(status=status.value):
                self._set_state(account.id, status)
                self.conn.execute("DELETE FROM audit_log")
                before = repository.get_account(self.conn, account.id)
                after = self.service.set_status(account.id, status)
                self.assertEqual(before, after)
                self.assertEqual(audit_actions(self.conn), [])

    def test_enable_disable_cycle_mirrors_disabled_column(self) -> None:
        account = self.create()
        disabled = self.service.disable(account.id)
        self.assertEqual(disabled.status, AccountStatus.DISABLED)
        self.assertTrue(disabled.disabled)
        enabled = self.service.enable(account.id)
        self.assertEqual(enabled.status, AccountStatus.ACTIVE)
        self.assertFalse(enabled.disabled)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action = 'account.status.change'"
            ).fetchone()[0],
            2,
        )

    # ---------------------------------------------------------------- 刷新
    def test_request_manual_refresh_only_audits_and_never_uses_network(self) -> None:
        account = self.create()
        self.conn.execute("DELETE FROM audit_log")
        with mock.patch("socket.socket", side_effect=AssertionError("no network")):
            with mock.patch(
                "socket.create_connection", side_effect=AssertionError("no network")
            ):
                result = self.service.request_manual_refresh(
                    account.id, ip="203.0.113.9"
                )
        self.assertIsInstance(result, ManualRefreshResult)
        self.assertEqual(result.account_id, account.id)
        self.assertEqual(result.status, "not_implemented")
        self.assertTrue(result.requested_at.endswith("Z"))
        rows = audit_rows(self.conn)
        self.assertEqual([row["action"] for row in rows], ["account.refresh.request"])
        self.assertEqual(rows[0]["ip"], "203.0.113.9")

    def test_apply_refresh_metadata_updates_only_metadata_and_audits(self) -> None:
        account = self.create()
        self.conn.execute("DELETE FROM audit_log")
        view = self.service.apply_refresh_metadata(
            account.id,
            RefreshMetadata(
                quota_snapshot={"remaining": 3},
                quota_reset_at="2025-03-04T05:06:07Z",
                consecutive_failures=2,
                last_refresh_at="2025-03-04T05:00:00Z",
            ),
        )
        self.assertEqual(view.quota_snapshot, {"remaining": 3})
        self.assertEqual(view.quota_reset_at, "2025-03-04T05:06:07Z")
        self.assertEqual(view.consecutive_failures, 2)
        self.assertEqual(view.last_refresh_at, "2025-03-04T05:00:00Z")
        self.assertEqual(view.status, AccountStatus.ACTIVE)
        rows = audit_rows(self.conn)
        self.assertEqual([row["action"] for row in rows], ["account.refresh.apply"])
        self.assertEqual(rows[0]["actor"], "system")

    def test_apply_refresh_metadata_defaults_last_refresh_and_validates(self) -> None:
        account = self.create()
        view = self.service.apply_refresh_metadata(
            account.id, RefreshMetadata(consecutive_failures=0)
        )
        self.assertTrue(view.last_refresh_at.endswith("Z"))

        with self.assertRaises(ValidationError):
            RefreshMetadata()
        with self.assertRaises(ValidationError):
            RefreshMetadata(consecutive_failures=-1)
        with self.assertRaises(ValidationError):
            RefreshMetadata(consecutive_failures=True)
        with self.assertRaises(ValidationError):
            RefreshMetadata(quota_snapshot=[])
        with self.assertRaises(ValidationError):
            RefreshMetadata(quota_reset_at="not-a-time")

    # ---------------------------------------------------------------- 凭据
    def test_update_credentials_writes_new_ciphertext_and_audit(self) -> None:
        account = self.create(refresh_token=FAKE_REFRESH_TOKEN)
        self.conn.execute("DELETE FROM audit_log")
        view = self.service.update_credentials(
            account.id,
            access_token="fake-new-access-token",
            refresh_token="fake-new-refresh-token",
            actor="admin",
        )
        self.assertEqual(view.id, account.id)
        self.assertEqual(
            self.service.read_temporary_credentials(account.id),
            {
                "access_token": "fake-new-access-token",
                "refresh_token": "fake-new-refresh-token",
            },
        )
        self.assertEqual(audit_actions(self.conn), ["account.credentials.update"])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM account_secrets WHERE account_id = ?",
                (account.id,),
            ).fetchone()[0],
            2,
        )

    def test_update_totp_secret_replaces_and_empty_keeps_existing(self) -> None:
        account = self.create(totp_secret="JBSWY3DPEHPK3PXP")
        self.service.update_credentials(account.id, totp_secret="mzxw6ytboi")
        self.assertEqual(
            self.service.read_temporary_credentials(account.id, fields=["totp_secret"]),
            {"totp_secret": "MZXW6YTBOI"},
        )
        # 空值等同未提供：即使同时更新其它字段也不清除旧 TOTP。
        self.service.update_credentials(account.id, password="fake-new-password", totp_secret="")
        self.assertEqual(
            self.service.read_temporary_credentials(
                account.id, fields=["totp_secret", "password"]
            ),
            {"totp_secret": "MZXW6YTBOI", "password": "fake-new-password"},
        )
        with self.assertRaises(ValidationError):
            self.service.update_credentials(account.id, totp_secret="")
        with self.assertRaises(ValidationError):
            self.service.update_credentials(account.id, totp_secret="not base32!")
        self.assertEqual(
            self.service.read_temporary_credentials(account.id, fields=["totp_secret"]),
            {"totp_secret": "MZXW6YTBOI"},
        )

    def test_update_email_recomputes_hash_and_rejects_conflict(self) -> None:
        first = self.create(email="first@example.test")
        second = self.create(email="second@example.test")
        self.service.update_credentials(second.id, email=" Third@Example.test ")
        updated = repository.get_account(self.conn, second.id)
        self.assertEqual(
            updated.email_hash, self.service._email_hash("third@example.test")
        )
        with self.assertRaises(DuplicateAccount) as ctx:
            self.service.update_credentials(second.id, email="FIRST@example.test")
        self.assertEqual(ctx.exception.reason, "email")
        after = repository.get_account(self.conn, second.id)
        self.assertEqual(after.email_hash, updated.email_hash)
        self.assertNotIn("first@example.test", str(ctx.exception))
        self.assertNotEqual(first.id, second.id)

    def test_access_token_sub_must_match_existing_jwt_sub(self) -> None:
        account = self.create(access_token=jwt_token("sub-existing"))
        with self.assertRaises(ValidationError) as ctx:
            self.service.update_credentials(
                account.id, access_token=jwt_token("sub-different")
            )
        self.assertNotIn("sub-different", str(ctx.exception))
        self.assertEqual(
            self.service.read_temporary_credentials(account.id, fields=["access_token"]),
            {"access_token": jwt_token("sub-existing")},
        )

    def test_credential_update_requires_whitelisted_fields_and_account(self) -> None:
        account = self.create()
        with self.assertRaises(ValidationError):
            self.service.update_credentials(account.id)
        with self.assertRaises(ValidationError):
            self.service.update_credentials(account.id, access_token=" ")
        with self.assertRaises(ValidationError):
            self.service.update_credentials(account.id, access_token="x" * 8193)
        with self.assertRaises(AccountNotFound):
            self.service.update_credentials("a" * 32, access_token="fake-token")

    def test_read_temporary_credentials_is_scoped_and_validated(self) -> None:
        account = self.create(email=FAKE_EMAIL)
        self.assertEqual(
            self.service.read_temporary_credentials(account.id, fields=["email"]),
            {"email": FAKE_EMAIL},
        )
        for fields in (["access_token", "session_key"], "access_token", []):
            with self.subTest(fields=fields):
                with self.assertRaises(ValidationError):
                    self.service.read_temporary_credentials(account.id, fields=fields)
        with self.assertRaises(AccountNotFound):
            self.service.read_temporary_credentials("b" * 32)
        with self.assertRaises(ValidationError):
            self.service.read_temporary_credentials("not-a-local-id")

    # ---------------------------------------------------------------- 审计/删除
    def test_delete_cascades_secrets_but_keeps_audit_trace(self) -> None:
        account = self.create(email=FAKE_EMAIL)
        self.conn.execute("DELETE FROM audit_log")
        self.service.delete(account.id, actor="admin")
        self.assertIsNone(repository.get_account(self.conn, account.id))
        self.assertEqual(repository.secret_fields(self.conn, account.id), ())
        rows = audit_rows(self.conn)
        self.assertEqual([row["action"] for row in rows], ["account.delete"])
        self.assertEqual(rows[0]["target_ref"], account.id)
        with self.assertRaises(AccountNotFound):
            self.service.delete(account.id)

    def test_audit_contains_no_secrets_or_hashes(self) -> None:
        account = self.create(
            refresh_token=FAKE_REFRESH_TOKEN,
            email=FAKE_EMAIL,
            password=FAKE_PASSWORD,
        )
        self.service.disable(account.id)
        self.service.request_manual_refresh(account.id)
        self.service.delete(account.id)
        dump = repr(audit_rows(self.conn))
        for secret in (
            FAKE_ACCESS_TOKEN,
            FAKE_REFRESH_TOKEN,
            FAKE_EMAIL,
            FAKE_PASSWORD,
        ):
            self.assertNotIn(secret, dump)
        self.assertNotIn(self.service._email_hash(FAKE_EMAIL), dump)
        rows = audit_rows(self.conn)
        self.assertTrue(all(row["target_ref"] == account.id for row in rows))
        self.assertLessEqual({row["action"] for row in rows}, AUDIT_ACTIONS)
        self.assertEqual(
            {row["action"] for row in rows},
            {"account.create", "account.status.change", "account.refresh.request", "account.delete"},
        )

    def test_actor_and_ip_are_whitelisted(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.create_account(candidate(), actor="root")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
        for ip in ("1" * 46, "not\nprintable", ""):
            with self.subTest(ip=ip):
                with self.assertRaises(ValidationError):
                    self.service.create_account(candidate(), ip=ip)
        view = self.service.create_account(candidate(), ip="2001:db8::1")
        self.assertEqual(audit_rows(self.conn)[-1]["ip"], "2001:db8::1")
        self.assertRegex(view.id, r"^[0-9a-f]{32}$")

    def test_full_database_dump_contains_no_plaintext_credentials(self) -> None:
        self.create(
            refresh_token=FAKE_REFRESH_TOKEN,
            id_token=FAKE_ID_TOKEN,
            email=FAKE_EMAIL,
            password=FAKE_PASSWORD,
            quota_snapshot={"plan": "fake"},
        )
        plaintexts = (
            FAKE_ACCESS_TOKEN,
            FAKE_REFRESH_TOKEN,
            FAKE_ID_TOKEN,
            FAKE_EMAIL,
            FAKE_PASSWORD,
        )
        rows = self.conn.execute("SELECT nonce, ciphertext FROM account_secrets").fetchall()
        for row in rows:
            blob = bytes(row["nonce"]) + bytes(row["ciphertext"])
            for text in plaintexts:
                self.assertNotIn(text.encode(), blob)
        for table in ("accounts", "audit_log"):
            dump = repr(self.conn.execute(f"SELECT * FROM {table}").fetchall())
            for text in plaintexts:
                self.assertNotIn(text, dump)

        file_bytes = b""
        for path in self.db_path.parent.glob("app.sqlite3*"):
            file_bytes += path.read_bytes()
        for text in plaintexts:
            self.assertNotIn(text.encode(), file_bytes)

    def test_empty_access_token_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            AccountCandidate(source_type=SourceType.TXT, access_token="")


class AdminAccountListTests(unittest.TestCase):
    """Phase 4E：只读安全列表（分页/筛选/掩码/零凭据访问）。"""

    SAFE_FIELD_NAMES = {
        "id",
        "source_type",
        "status",
        "plan_type",
        "quota_reset_at",
        "last_refresh_at",
        "created_at",
        "has_quota_snapshot",
        "quota_remaining",
        "email_hint",
        "success_count",
        "fail_count",
        "last_used_at",
        "last_error",
    }

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "db" / "app.sqlite3"
        self.conn = open_migrated_db(self.db_path.parent)
        self.addCleanup(self.conn.close)
        self.service = AccountService(self.conn, make_cipher())

    def insert(self, local_id: str, **overrides: object) -> str:
        return insert_account_row(self.conn, id=local_id, **overrides)

    # ------------------------------------------------------------ 排序/字段
    def test_list_is_ordered_by_created_at_then_id_desc(self) -> None:
        self.insert("1" * 32, created_at="2025-01-01T00:00:00.000000Z")
        self.insert("2" * 32, created_at="2025-03-01T00:00:00.000000Z")
        self.insert("3" * 32, created_at="2025-02-01T00:00:00.000000Z")
        # 同一时间戳时按 id DESC 稳定排序
        self.insert("a" * 32, created_at="2025-03-01T00:00:00.000000Z")
        self.insert("9" * 32, created_at="2025-03-01T00:00:00.000000Z")
        page = self.service.list_accounts()
        self.assertEqual(
            [item.id for item in page.items],
            ["a" * 32, "9" * 32, "2" * 32, "3" * 32, "1" * 32],
        )
        self.assertEqual(page.total, 5)
        self.assertEqual(page.page, 1)
        self.assertEqual(page.page_size, ACCOUNT_LIST_PAGE_SIZE)
        self.assertEqual(page.total_pages, 1)
        self.assertFalse(page.has_previous)
        self.assertFalse(page.has_next)

    def test_non_numeric_quota_snapshot_is_unknown(self) -> None:
        local_id = self.insert("d" * 32, quota_snapshot='{"quota":"unknown"}')
        item = self.service.get_account_summary(local_id)
        self.assertIsNotNone(item)
        self.assertTrue(item.has_quota_snapshot)
        self.assertIsNone(item.quota_remaining)

    def test_list_ids_is_unbounded_and_can_filter_disabled(self) -> None:
        for index in range(1001):
            self.insert(
                f"{index:032x}",
                disabled=1 if index == 0 else 0,
                status="disabled" if index == 0 else "active",
            )
        all_ids = self.service.list_ids()
        enabled_ids = self.service.list_ids(only_enabled=True)
        self.assertEqual(len(all_ids), 1001)
        self.assertEqual(len(enabled_ids), 1000)
        self.assertNotIn("0" * 32, enabled_ids)
        self.assertEqual(len(self.service.list_ids(limit=7)), 7)
        for invalid in (0, -1, True, 1.0, "2"):
            with self.subTest(limit=invalid):
                with self.assertRaises(ValueError):
                    repository.list_account_ids(self.conn, limit=invalid)  # type: ignore[arg-type]

    def test_list_item_exposes_only_safe_fields_and_masked_id(self) -> None:
        local_id = self.insert(
            "b" * 32,
            account_id="ext-account-1",
            jwt_sub="sub-secret-looking",
            email_hash="f" * 64,
            plan_type="plus",
            quota_snapshot='{"plan":"fake"}',
            quota_reset_at="2025-04-01T00:00:00.000000Z",
            last_refresh_at="2025-03-30T00:00:00.000000Z",
            created_at="2025-03-01T00:00:00.000000Z",
        )
        insert_secret_row(self.conn, local_id)
        item = self.service.list_accounts().items[0]
        self.assertEqual(
            {field.name for field in dataclasses.fields(item)}, self.SAFE_FIELD_NAMES
        )
        self.assertEqual(item.id, local_id)
        self.assertEqual(item.masked_id, mask_local_id(local_id))
        self.assertNotEqual(item.masked_id, local_id)
        self.assertLess(len(item.masked_id), len(local_id))
        self.assertIn(item.masked_id, repr(item))
        self.assertTrue(item.has_quota_snapshot)
        self.assertEqual(item.plan_type, "plus")
        self.assertEqual(item.status, AccountStatus.ACTIVE)
        self.assertEqual(item.source_type, SourceType.CPA)
        for forbidden in (
            local_id,
            "ext-account-1",
            "sub-secret-looking",
            "f" * 64,
            '{"plan":"fake"}',
        ):
            self.assertNotIn(forbidden, repr(item))

    def test_mask_keeps_fixed_prefix_and_suffix_only(self) -> None:
        local_id = "0123456789abcdef0123456789abcdef"
        self.assertEqual(mask_local_id(local_id), "012345\u2026abcdef")
        self.assertNotEqual(mask_local_id("0" * 32), mask_local_id("1" * 32))
        for invalid in ("", "not-an-id", "A" * 32, "0" * 31, "0" * 33):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValidationError):
                    mask_local_id(invalid)

    # ------------------------------------------------------------ 分页
    def test_pagination_is_fixed_25_and_rejects_page_out_of_range(self) -> None:
        for index in range(26):
            self.insert(
                f"{index:032x}", created_at=f"2025-01-01T00:00:{index:02d}.000000Z"
            )
        first = self.service.list_accounts(page=1)
        second = self.service.list_accounts(page=2)
        self.assertEqual(len(first.items), 25)
        self.assertEqual(len(second.items), 1)
        self.assertEqual(first.total, 26)
        self.assertEqual(first.total_pages, 2)
        self.assertTrue(first.has_next)
        self.assertFalse(first.has_previous)
        self.assertTrue(second.has_previous)
        self.assertFalse(second.has_next)
        self.assertFalse(
            {item.id for item in first.items} & {item.id for item in second.items}
        )
        # 超出最大页不溢出：固定账号错误，不做负 OFFSET/巨大页号查询
        with self.assertRaises(ValidationError):
            self.service.list_accounts(page=3)
        with self.assertRaises(ValidationError):
            self.service.list_accounts(page=2**31)

    def test_page_must_be_positive_integer(self) -> None:
        self.insert("c" * 32)
        for invalid in (0, -1, True, False, "1", 1.0, None):
            with self.subTest(page=invalid):
                with self.assertRaises(ValidationError):
                    self.service.list_accounts(page=invalid)  # type: ignore[arg-type]

    def test_empty_result_is_one_page_and_rejects_page_two(self) -> None:
        page = self.service.list_accounts()
        self.assertEqual(page.items, ())
        self.assertEqual(page.total, 0)
        self.assertEqual(page.total_pages, 1)
        self.assertFalse(page.has_next)
        with self.assertRaises(ValidationError):
            self.service.list_accounts(page=2)

    def test_repository_limit_and_offset_are_guarded(self) -> None:
        for invalid_limit in (0, -1, ACCOUNT_LIST_PAGE_SIZE + 1, True):
            with self.subTest(limit=invalid_limit):
                with self.assertRaises(ValueError):
                    repository.list_accounts(  # type: ignore[arg-type]
                        self.conn, limit=invalid_limit
                    )
        for invalid_offset in (-1, True):
            with self.subTest(offset=invalid_offset):
                with self.assertRaises(ValueError):
                    repository.list_accounts(  # type: ignore[arg-type]
                        self.conn, offset=invalid_offset
                    )
        self.assertEqual(repository.count_accounts(self.conn), 0)
        self.assertEqual(repository.list_accounts(self.conn, offset=1000), ())

    # ------------------------------------------------------------ 筛选
    def test_status_and_source_filters_are_optional_and_composable(self) -> None:
        self.insert("1" * 32, status="active")
        self.insert("2" * 32, status="disabled", disabled=1)
        self.insert("3" * 32, source_type="txt", status="active")
        self.insert("4" * 32, source_type="txt", status="error")
        self.assertEqual(self.service.list_accounts().total, 4)
        self.assertEqual(self.service.list_accounts(status="active").total, 2)
        self.assertEqual(
            self.service.list_accounts(status=AccountStatus.DISABLED).total, 1
        )
        self.assertEqual(self.service.list_accounts(source_type="txt").total, 2)
        self.assertEqual(
            self.service.list_accounts(source_type=SourceType.TXT).total, 2
        )
        combined = self.service.list_accounts(status="active", source_type="txt")
        self.assertEqual([item.id for item in combined.items], ["3" * 32])
        self.assertEqual(combined.total, 1)
        self.assertEqual(repository.count_accounts(self.conn, status="active"), 2)

    def test_invalid_filters_are_fixed_errors(self) -> None:
        self.insert("d" * 32)
        for invalid in ("bogus", "ACTIVE", " active", "Active"):
            with self.subTest(status=invalid):
                with self.assertRaises(ValidationError):
                    self.service.list_accounts(status=invalid)
        for invalid in ("bogus", "CPA", " generic_json"):
            with self.subTest(source=invalid):
                with self.assertRaises(ValidationError):
                    self.service.list_accounts(source_type=invalid)
        with self.assertRaises(ValidationError):
            self.service.list_accounts(status=1)  # type: ignore[arg-type]

    # -------------------------------------------------- 零凭据/只读保证
    def test_list_never_reads_secrets_or_decrypts(self) -> None:
        local_id = self.insert("e" * 32, quota_snapshot='{"plan":"fake"}')
        insert_secret_row(self.conn, local_id)
        insert_secret_row(self.conn, local_id, field="refresh_token")

        class _NoCipherAccess:
            def __getattr__(self, name: str) -> object:
                raise AssertionError(f"列表不得使用 cipher.{name}")

        self.service._cipher = _NoCipherAccess()  # type: ignore[assignment]
        statements: list[str] = []
        self.conn.set_trace_callback(statements.append)
        self.addCleanup(self.conn.set_trace_callback, None)
        with mock.patch.object(
            repository, "read_secret", side_effect=AssertionError("不得读密文")
        ), mock.patch.object(
            repository, "secret_fields", side_effect=AssertionError("不得读密文列")
        ):
            page = self.service.list_accounts()
            summary = self.service.get_account_summary(local_id)
        self.assertEqual(len(page.items), 1)
        self.assertIsNotNone(summary)
        joined = "\n".join(statements).lower()
        for forbidden in (
            "account_secrets",
            "account_id",
            "jwt_sub",
            "email_hash",
        ):
            self.assertNotIn(forbidden, joined)
        self.assertIn("order by created_at desc, id desc", joined)
        self.assertIn("limit 25 offset 0", joined)

    def test_list_is_read_only_and_writes_no_audit(self) -> None:
        local_id = self.insert("f" * 32)
        self.conn.execute("DELETE FROM audit_log")
        before = self.conn.execute(
            "SELECT updated_at FROM accounts WHERE id = ?", (local_id,)
        ).fetchone()[0]
        self.service.list_accounts(status="active")
        self.service.get_account_summary(local_id)
        self.assertEqual(audit_rows(self.conn), [])
        after = self.conn.execute(
            "SELECT updated_at FROM accounts WHERE id = ?", (local_id,)
        ).fetchone()[0]
        self.assertEqual(before, after)

    def test_get_account_summary_is_safe_and_validated(self) -> None:
        local_id = self.insert("7" * 32, account_id="ext-7", plan_type="pro")
        item = self.service.get_account_summary(local_id)
        self.assertIsInstance(item, AdminAccountListItem)
        self.assertEqual(item.plan_type, "pro")
        self.assertNotIn("ext-7", repr(item))
        self.assertIsNone(self.service.get_account_summary("8" * 32))
        with self.assertRaises(ValidationError):
            self.service.get_account_summary("not-a-local-id")

    def test_page_model_rejects_invalid_shapes(self) -> None:
        item = AdminAccountListItem(
            id="0" * 32,
            source_type=SourceType.CPA,
            status=AccountStatus.ACTIVE,
            plan_type=None,
            quota_reset_at=None,
            last_refresh_at=None,
            created_at="2025-01-01T00:00:00.000000Z",
            has_quota_snapshot=False,
        )
        for overrides in (
            {"page": 0},
            {"page": True},
            {"page_size": 0},
            {"total": -1},
            {"items": [item]},
            {"items": ("not-an-item",)},
        ):
            arguments: dict[str, object] = {
                "items": (item,),
                "page": 1,
                "page_size": 25,
                "total": 1,
            }
            arguments.update(overrides)
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValidationError):
                    AdminAccountPage(**arguments)  # type: ignore[arg-type]

    # ------------------------------------------------------ 模块边界（静态）
    def test_list_api_has_no_admin_http_network_or_credential_imports(self) -> None:
        service_source = (ACCOUNTS_DIR / "service.py").read_text(encoding="utf-8")
        repository_source = (ACCOUNTS_DIR / "repository.py").read_text(encoding="utf-8")
        for source in (service_source, repository_source):
            self.assertNotIn("app.admin", source)
            self.assertIsNone(
                re.search(
                    r"^\s*(?:from|import)\s+"
                    r"(fastapi|starlette|httpx|requests|urllib|socket|http|aiohttp)\b",
                    source,
                    re.MULTILINE,
                )
            )
        bodies = (
            _service_method_source(service_source, "list_accounts"),
            _service_method_source(service_source, "get_account_summary"),
            _module_function_source(repository_source, "list_accounts"),
            _module_function_source(repository_source, "count_accounts"),
            _module_function_source(repository_source, "get_account_summary"),
            _module_function_source(repository_source, "_list_where"),
        )
        for body in bodies:
            self.assertTrue(body.strip())
            for forbidden in (
                "account_secrets",
                "decrypt",
                "read_secret",
                "read_temporary_credentials",
            ):
                self.assertNotIn(forbidden, body)


def _service_method_source(source: str, name: str) -> str:
    return _slice(source, rf"^    def {re.escape(name)}\(", r"^    def |^    @")


def _module_function_source(source: str, name: str) -> str:
    return _slice(source, rf"^def {re.escape(name)}\(", r"^def |^@")


def _slice(source: str, start_pattern: str, next_pattern: str) -> str:
    match = re.search(start_pattern, source, re.MULTILINE)
    if match is None:  # pragma: no cover - 防御性
        raise AssertionError(f"缺少定义：{start_pattern}")
    following = re.search(next_pattern, source[match.end() :], re.MULTILINE)
    end = match.end() + following.start() if following else len(source)
    return source[match.start() : end]


class AccountAdminDataLayerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = open_migrated_db(Path(self._tmp.name) / "db")
        self.addCleanup(self.conn.close)
        self.service = AccountService(self.conn, make_cipher())

    def create(self, **overrides):
        return self.service.create_account(candidate(**overrides))

    def test_health_summary_and_error_ids(self) -> None:
        active = self.create(quota_snapshot={"quota": 12})
        self.create(quota_snapshot={"quota": -4})
        exhausted = self.create()
        self.service.set_status(exhausted.id, AccountStatus.QUOTA_EXHAUSTED)
        errored = self.create()
        self.service.set_status(errored.id, AccountStatus.ERROR)
        pending = self.create()
        self.service.set_status(pending.id, AccountStatus.PENDING_MANUAL_OAUTH)
        disabled = self.create(disabled=True)
        self.assertEqual(self.service.health_summary(), {
            "total": 6, "active": 2, "quota_exhausted": 1,
            "error": 2, "disabled": 1, "total_quota_remaining": 12,
        })
        self.assertEqual(set(self.service.list_error_ids()), {errored.id, pending.id})
        self.assertEqual(len(self.service.list_error_ids(limit=1)), 1)
        self.assertNotIn(active.id, self.service.list_error_ids())
        self.assertEqual(disabled.status, AccountStatus.DISABLED)

    def test_search_sort_escaping_and_invalid_sort(self) -> None:
        plain = self.create(plan_type="silver", email="plain@example.test")
        wildcard = self.create(plan_type="gold_100%", email="wild@example.test")
        other = self.create(plan_type="bronze", email="other@example.test")
        self.conn.execute("UPDATE accounts SET email_hint = 'm***@example.test' WHERE id = ?", (plain.id,))
        self.conn.execute("UPDATE accounts SET fail_count = 8 WHERE id = ?", (other.id,))
        self.conn.commit()
        self.assertEqual([x.id for x in self.service.list_accounts(query=" M*** ").items], [plain.id])
        self.assertEqual([x.id for x in self.service.list_accounts(query="gold_100%").items], [wildcard.id])
        self.assertEqual(self.service.list_accounts(query="%_").total, 0)
        self.assertEqual([x.id for x in self.service.list_accounts(sort="fail_desc").items][0], other.id)
        expected = [x.id for x in self.service.list_accounts().items]
        self.assertEqual([x.id for x in self.service.list_accounts(sort="inject SQL").items], expected)
        self.assertEqual(self.service.list_accounts(query="no-match").total, 0)

    def test_quota_sorting_and_batch_delete_audit(self) -> None:
        low = self.create(quota_snapshot={"quota": 2})
        high = self.create(quota_snapshot={"quota": 20})
        unknown = self.create()
        self.assertEqual([x.id for x in self.service.list_accounts(sort="quota_desc").items][:2], [high.id, low.id])
        self.assertEqual([x.id for x in self.service.list_accounts(sort="quota_asc").items][:2], [low.id, high.id])
        self.assertEqual(self.service.delete_accounts([low.id, high.id, low.id, "f" * 32]), 2)
        self.assertIsNone(self.service.get_account(low.id))
        self.assertIsNotNone(self.service.get_account(unknown.id))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'account.delete'").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
