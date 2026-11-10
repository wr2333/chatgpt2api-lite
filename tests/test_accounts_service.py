"""AccountService：加密入库、去重优先级、状态机、刷新、审计与删除。"""

from __future__ import annotations

import dataclasses
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.accounts import repository
from app.accounts.models import (
    ALLOWED_TRANSITIONS,
    AUDIT_ACTIONS,
    AccountCandidate,
    AccountError,
    AccountNotFound,
    AccountStatus,
    DuplicateAccount,
    InvalidTransition,
    ManualRefreshResult,
    RefreshMetadata,
    SourceType,
    ValidationError,
    can_transition,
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
    jwt_token,
    make_cipher,
    open_migrated_db,
    set_account_status,
)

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


if __name__ == "__main__":
    unittest.main()
