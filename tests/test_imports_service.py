"""导入服务：只读预览查重、整批原子确认、暂存生命周期与无泄漏约束。

只使用构造的假数据；不读取、不引用任意真实凭据样本目录。
"""

from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.accounts import repository
from app.accounts.models import SourceType
from app.accounts.service import AccountService
from app.imports import (
    DUPLICATE_REASONS,
    ImportCommitFailure,
    ImportFailure,
    ImportKind,
    ImportPreview,
    ImportService,
    LocalImportStaging,
    ParseMode,
    PreparedImport,
    PreviewRecord,
)
from app.imports.adapters import parse_import
from tests.test_accounts_support import (
    audit_rows,
    candidate,
    jwt_token,
    make_cipher,
    open_migrated_db,
)

TOKEN_A = "fake-access-token-alpha"
TOKEN_B = "fake-access-token-bravo"
TOKEN_C = "fake-access-token-charlie"
REFRESH = "fake-refresh-token"
EMAIL_A = "alpha@example.test"
EMAIL_B = "bravo@example.test"

_DIGEST_RE = r"^[0-9a-f]{64}$"


def payload(*records: object) -> bytes:
    return json.dumps({"accounts": list(records)}, ensure_ascii=False).encode("utf-8")


def txt_payload(*lines: str) -> bytes:
    return "\n".join(lines).encode("utf-8")


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(f"{record.getMessage()} {record.args!r}")


class ImportTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db_dir = self.tmp / "db"
        self.conn = open_migrated_db(self.db_dir)
        self.addCleanup(self.conn.close)
        self.cipher = make_cipher()
        self.accounts = AccountService(self.conn, self.cipher)
        self.staging = LocalImportStaging(self.tmp / "media")
        self.service = ImportService(
            self.accounts, self.cipher, staging=self.staging
        )

    # ------------------------------------------------------------- helpers
    def prepare(self, data: bytes, kind: ImportKind = ImportKind.GENERIC_JSON):
        return self.service.prepare_bytes(data, kind)

    def confirm(self, prepared, selected_indexes=None):
        """辅助：显式传入预览返回的 confirmation_token（生产由会话层持有）。"""
        return self.service.confirm(
            prepared,
            selected_indexes,
            confirmation_token=prepared.confirmation_token,
        )

    def confirm_staged(self, prepared, selected_indexes=None):
        return self.service.confirm_staged(
            prepared,
            selected_indexes,
            confirmation_token=prepared.confirmation_token,
        )

    def account_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])

    def secret_count(self) -> int:
        return int(
            self.conn.execute("SELECT COUNT(*) FROM account_secrets").fetchone()[0]
        )

    def records_of(self, preview: ImportPreview) -> dict[int, PreviewRecord]:
        return {record.index: record for record in preview.records}

    def staged_files(self) -> list[str]:
        imports = self.tmp / "media" / "imports"
        return sorted(path.name for path in imports.iterdir())

    def db_bytes(self) -> bytes:
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        blobs = []
        for suffix in ("", "-wal", "-shm"):
            path = self.db_dir / f"app.sqlite3{suffix}"
            if path.exists():
                blobs.append(path.read_bytes())
        return b"".join(blobs)


class PreviewStateModelTests(unittest.TestCase):
    def test_duplicate_state_and_fixed_reasons(self) -> None:
        self.assertEqual(
            DUPLICATE_REASONS, {"account_id", "jwt_sub", "email", "batch"}
        )
        for reason in sorted(DUPLICATE_REASONS):
            record = PreviewRecord(
                index=0,
                path="$",
                state="duplicate",
                source_type=SourceType.CPA,
                reason=reason,
                warnings=(),
                discarded_field_count=0,
            )
            self.assertFalse(record.confirmable)
        with self.assertRaises(ValueError):
            PreviewRecord(
                index=0,
                path="$",
                state="duplicate",
                source_type=SourceType.CPA,
                reason="db_row",
                warnings=(),
                discarded_field_count=0,
            )
        with self.assertRaises(ValueError):
            PreviewRecord(
                index=0,
                path="$",
                state="duplicate",
                source_type=SourceType.CPA,
                reason=None,
                warnings=(),
                discarded_field_count=0,
            )

    def test_parser_never_produces_duplicate_state(self) -> None:
        result = parse_import(
            payload({"access_token": TOKEN_A}), ImportKind.GENERIC_JSON
        )
        self.assertEqual(
            {record.state for record in result.preview_records}, {"valid"}
        )


class PreviewTests(ImportTestBase):
    def test_counts_source_and_safe_preview(self) -> None:
        preview, prepared = self.prepare(
            payload(
                {"access_token": TOKEN_A, "email": EMAIL_A, "unknown_field": "x"},
                {"access_token": ""},
                {"email": "not-a-candidate@example.test"},
            )
        )
        self.assertIsInstance(preview, ImportPreview)
        self.assertIsInstance(prepared, PreparedImport)
        self.assertEqual(preview.kind, ImportKind.GENERIC_JSON)
        self.assertEqual(preview.mode, ParseMode.AUTO)
        self.assertEqual(preview.source_type, SourceType.GENERIC_JSON)
        self.assertEqual((preview.total, preview.valid, preview.duplicate), (2, 1, 0))
        self.assertEqual(preview.invalid, 1)
        self.assertEqual(preview.skipped, 1)
        self.assertEqual(preview.discarded_field_count, 1)
        self.assertEqual(preview.unknown_discarded_count, 1)
        self.assertRegex(preview.confirmation_token, _DIGEST_RE)
        self.assertEqual(preview.confirmation_token, prepared.confirmation_token)
        self.assertEqual(preview.valid_indexes, (0,))

        records = self.records_of(preview)
        self.assertEqual(records[0].state, "valid")
        self.assertEqual(records[1].state, "invalid")
        self.assertEqual(records[1].reason, "invalid_access_token")

    def test_warning_summary_is_aggregated_and_ordered(self) -> None:
        preview, _ = self.prepare(
            payload(
                {"access_token": TOKEN_A, "status": "expired", "sub": "s"},
                {"access_token": TOKEN_B, "status": "disabled"},
            )
        )
        self.assertEqual(
            preview.warnings, ("jwt_sub_ignored", "status_ignored")
        )
        self.assertEqual(preview.warning_count, 3)
        self.assertEqual(
            preview.warnings, tuple(sorted(set(preview.warnings)))
        )

    def test_db_duplicate_priority_account_id_then_sub_then_email(self) -> None:
        self.accounts.create_account(
            candidate(
                account_id="acct-1",
                access_token=jwt_token("sub-1"),
                email="user@example.test",
            )
        )
        preview, _ = self.prepare(
            payload(
                {
                    "account_id": "acct-1",
                    "access_token": jwt_token("sub-9"),
                    "email": "other@example.test",
                },
                {
                    "account_id": "acct-2",
                    "access_token": jwt_token("sub-1"),
                    "email": "other2@example.test",
                },
                {
                    "account_id": "acct-3",
                    "access_token": jwt_token("sub-3"),
                    "email": "  USER@Example.Test ",
                },
                {"account_id": "acct-4", "access_token": jwt_token("sub-4")},
            )
        )
        records = self.records_of(preview)
        self.assertEqual(
            [records[index].state for index in range(4)],
            ["duplicate", "duplicate", "duplicate", "valid"],
        )
        self.assertEqual(
            [records[index].reason for index in range(3)],
            ["account_id", "jwt_sub", "email"],
        )
        self.assertEqual(preview.valid_indexes, (3,))
        for record in preview.records:
            self.assertIn(record.state, {"valid", "duplicate", "invalid"})
            self.assertNotIn(jwt_token("sub-1"), repr(record))
            self.assertNotIn("user@example.test", repr(record))

    def test_batch_duplicate_priority_and_first_basis(self) -> None:
        preview, _ = self.prepare(
            payload(
                {"account_id": "A", "access_token": jwt_token("s1")},
                {"account_id": "A", "access_token": jwt_token("s2")},
                {"account_id": "B", "access_token": jwt_token("s1")},
                {"account_id": "C", "access_token": jwt_token("s3"), "email": "c@x.test"},
                {"account_id": "D", "access_token": jwt_token("s4"), "email": "c@x.test"},
                {"account_id": "E", "access_token": jwt_token("s5")},
            )
        )
        records = self.records_of(preview)
        self.assertEqual(
            [records[index].reason for index in range(6)],
            [None, "account_id", "jwt_sub", None, "email", None],
        )
        self.assertEqual((preview.valid, preview.duplicate), (3, 3))

    def test_batch_duplicate_prefers_higher_priority_basis(self) -> None:
        preview, _ = self.prepare(
            payload(
                {"access_token": jwt_token("s1"), "email": "same@x.test"},
                {"account_id": "A", "access_token": jwt_token("s2")},
                {"account_id": "A", "access_token": jwt_token("s1"), "email": "same@x.test"},
            )
        )
        records = self.records_of(preview)
        self.assertIsNone(records[0].reason)
        self.assertIsNone(records[1].reason)
        self.assertEqual(records[2].reason, "account_id")

    def test_tokens_without_identity_are_not_batch_duplicates(self) -> None:
        preview, _ = self.prepare(
            txt_payload("fake-token-same", "fake-token-same", "fake-token-other"),
            ImportKind.TXT,
        )
        self.assertEqual((preview.valid, preview.duplicate, preview.invalid), (3, 0, 0))

    def test_duplicate_and_invalid_are_not_confirmable(self) -> None:
        self.accounts.create_account(candidate(account_id="acct-1"))
        preview, prepared = self.prepare(
            payload(
                {"access_token": TOKEN_A},
                {"account_id": "acct-1", "access_token": TOKEN_B},
                {"access_token": ""},
            )
        )
        self.assertEqual(preview.valid_indexes, (0,))
        self.assertEqual(len(prepared.valid_entries), 1)
        self.assertEqual(prepared.duplicate_count, 1)
        self.assertEqual(prepared.invalid_count, 1)


class SelectionTests(ImportTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.accounts.create_account(candidate(account_id="acct-1"))
        self.preview, self.prepared = self.prepare(
            payload(
                {"access_token": TOKEN_A},
                {"account_id": "acct-1", "access_token": TOKEN_B},
                {"access_token": ""},
                {"access_token": TOKEN_C},
            )
        )

    def assert_rejected(self, selected) -> None:
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(self.prepared, selected)
        self.assertEqual(ctx.exception.code, "selection_invalid")
        self.assertEqual(self.account_count(), 1)
        self.assertEqual(len(audit_rows(self.conn)), 1)

    def test_unselectable_indexes_are_rejected(self) -> None:
        for selected in (
            [1],  # duplicate
            [2],  # invalid
            [9],  # 不存在
            [0, 0],  # 重复选择
            [-1],
            [True],
            [0.0],
            ["0"],
            [],
            (),
            "0",
            0,
            [0, 1],
        ):
            with self.subTest(selected=selected):
                self.assert_rejected(selected)

    def test_explicit_valid_selection_creates_only_selected(self) -> None:
        result = self.confirm(self.prepared, [3])
        self.assertEqual(result.created, 1)
        self.assertEqual(result.selected, 1)
        self.assertEqual(result.created_indexes, (3,))
        self.assertEqual(result.skipped_duplicate, 1)
        self.assertEqual(result.skipped_invalid, 1)
        self.assertEqual(self.account_count(), 2)


class ConfirmTests(ImportTestBase):
    def test_full_success_creates_all_valid_with_disabled_state(self) -> None:
        preview, prepared = self.prepare(
            payload(
                {
                    "access_token": TOKEN_A,
                    "refresh_token": REFRESH,
                    "email": EMAIL_A,
                    "disabled": False,
                },
                {"access_token": TOKEN_B, "email": EMAIL_B, "disabled": True},
                {"access_token": TOKEN_C, "email": EMAIL_A},
                {"access_token": ""},
            )
        )
        self.assertEqual((preview.valid, preview.duplicate, preview.invalid), (2, 1, 1))
        result = self.confirm(prepared)
        self.assertEqual(result.created, 2)
        self.assertEqual(result.created_indexes, (0, 1))
        self.assertEqual(result.skipped_duplicate, 1)
        self.assertEqual(result.skipped_invalid, 1)

        rows = list(
            self.conn.execute(
                "SELECT status, disabled, email_hash FROM accounts ORDER BY status"
            )
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            sorted((row["status"], row["disabled"]) for row in rows),
            [("active", 0), ("disabled", 1)],
        )
        self.assertEqual(
            [row["action"] for row in audit_rows(self.conn)],
            ["account.create", "account.create"],
        )
        self.assertGreaterEqual(self.secret_count(), 3)

    def test_selected_indexes_limit_creation(self) -> None:
        _, prepared = self.prepare(
            payload({"access_token": TOKEN_A}, {"access_token": TOKEN_B})
        )
        result = self.confirm(prepared, [1])
        self.assertEqual(result.created_indexes, (1,))
        self.assertEqual(self.account_count(), 1)

    def test_competing_duplicate_after_preview_rolls_back_whole_batch(self) -> None:
        _, prepared = self.prepare(
            payload(
                {"account_id": "acct-a", "access_token": TOKEN_A},
                {"account_id": "acct-b", "access_token": TOKEN_B},
            )
        )
        self.accounts.create_account(candidate(account_id="acct-a"))
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(prepared)
        self.assertEqual(ctx.exception.code, "duplicate_conflict")
        self.assertEqual(self.account_count(), 1)
        self.assertEqual(len(audit_rows(self.conn)), 1)
        self.assertEqual(self.secret_count(), 1)
        self.assertFalse(self.conn.in_transaction)

    def test_second_write_failure_rolls_back_first_insert(self) -> None:
        _, prepared = self.prepare(
            payload({"access_token": TOKEN_A}, {"access_token": TOKEN_B})
        )
        real_insert = repository.insert_account
        calls = {"n": 0}

        def flaky_insert(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise sqlite3.OperationalError("SENSITIVE-SIMULATED-WRITE-FAILURE")
            return real_insert(*args, **kwargs)

        with mock.patch.object(repository, "insert_account", side_effect=flaky_insert):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.confirm(prepared)
        self.assertEqual(ctx.exception.code, "commit_failed")
        self.assertNotIn("SENSITIVE", str(ctx.exception))
        self.assertNotIn("SENSITIVE", repr(ctx.exception))
        self.assertEqual(self.account_count(), 0)
        self.assertEqual(self.secret_count(), 0)
        self.assertEqual(len(audit_rows(self.conn)), 0)
        self.assertFalse(self.conn.in_transaction)

    def test_cipher_failure_rolls_back_whole_batch(self) -> None:
        _, prepared = self.prepare(
            payload({"access_token": TOKEN_A}, {"access_token": TOKEN_B})
        )
        real_encrypt = self.cipher.encrypt
        calls = {"n": 0}

        def flaky_encrypt(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("SENSITIVE-CIPHER-FAILURE")
            return real_encrypt(*args, **kwargs)

        with mock.patch.object(self.cipher, "encrypt", side_effect=flaky_encrypt):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.confirm(prepared)
        self.assertEqual(ctx.exception.code, "commit_failed")
        self.assertEqual(self.account_count(), 0)
        self.assertEqual(len(audit_rows(self.conn)), 0)

    def test_tampered_confirmation_token_is_rejected(self) -> None:
        _, prepared = self.prepare(payload({"access_token": TOKEN_A}))
        tampered = dataclasses.replace(prepared, confirmation_token="0" * 64)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(tampered)
        self.assertEqual(ctx.exception.code, "preview_expired")
        self.assertEqual(self.account_count(), 0)

    def test_tampered_binding_is_rejected(self) -> None:
        _, prepared = self.prepare(payload({"access_token": TOKEN_A}))
        tampered = dataclasses.replace(prepared, binding="0" * 64)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(tampered)
        self.assertEqual(ctx.exception.code, "preview_expired")
        self.assertEqual(self.account_count(), 0)

    def test_tampered_candidate_is_rejected(self) -> None:
        _, prepared = self.prepare(payload({"access_token": TOKEN_A}))
        entry = prepared.entries[0]
        swapped = dataclasses.replace(
            entry,
            candidate=candidate(
                access_token=TOKEN_B, source_type=SourceType.GENERIC_JSON
            ),
        )
        tampered = dataclasses.replace(prepared, entries=(swapped,))
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(tampered)
        self.assertEqual(ctx.exception.code, "preview_expired")
        self.assertEqual(self.account_count(), 0)

    def test_non_prepared_input_is_rejected(self) -> None:
        for value in (None, object(), self.preview_of_one()):
            with self.subTest(value=type(value).__name__):
                with self.assertRaises(ImportCommitFailure) as ctx:
                    self.service.confirm(
                    value,  # type: ignore[arg-type]
                    confirmation_token="0" * 64,
                )
                self.assertEqual(ctx.exception.code, "prepared_invalid")

    def preview_of_one(self) -> ImportPreview:
        preview, _ = self.prepare(payload({"access_token": TOKEN_A}))
        return preview

    def test_preview_can_be_reused_and_detects_new_duplicates(self) -> None:
        _, prepared = self.prepare(payload({"account_id": "acct-a", "access_token": TOKEN_A}))
        self.confirm(prepared)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(prepared)
        self.assertEqual(ctx.exception.code, "duplicate_conflict")
        self.assertEqual(self.account_count(), 1)


class LeakTests(ImportTestBase):
    def test_public_objects_and_logs_and_db_have_no_plaintext(self) -> None:
        sentinel_token = "SENSITIVE-ACCESS-TOKEN-VALUE"
        sentinel_refresh = "SENSITIVE-REFRESH-TOKEN-VALUE"
        sentinel_email = "sensitive-owner@example.test"
        capture = _LogCapture()
        root = logging.getLogger()
        previous = root.level
        root.addHandler(capture)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, capture)
        self.addCleanup(root.setLevel, previous)

        preview, prepared = self.prepare(
            payload(
                {
                    "access_token": sentinel_token,
                    "refresh_token": sentinel_refresh,
                    "email": sentinel_email,
                },
                {"access_token": ""},
            )
        )
        result = self.confirm(prepared)
        rendered = [
            repr(preview),
            repr(prepared),
            repr(preview.records),
            repr(result),
            repr(self.service),
            str(capture.messages),
        ]
        for text in rendered:
            for secret in (sentinel_token, sentinel_refresh, sentinel_email):
                self.assertNotIn(secret, text)

        blob = self.db_bytes()
        for secret in (sentinel_token, sentinel_refresh, sentinel_email):
            self.assertNotIn(secret.encode("utf-8"), blob)
        self.assertEqual(capture.messages, [])

    def test_failed_confirm_errors_are_safe(self) -> None:
        _, prepared = self.prepare(
            payload({"access_token": "SENSITIVE-TOKEN", "email": "SENSITIVE@x.test"})
        )
        tampered = dataclasses.replace(prepared, binding="1" * 64)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(tampered)
        self.assertNotIn("SENSITIVE", str(ctx.exception))
        self.assertNotIn("SENSITIVE", repr(ctx.exception))

        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm(prepared, [5])
        self.assertNotIn("SENSITIVE", str(ctx.exception))


class StagedImportTests(ImportTestBase):
    def stage(self, data: bytes):
        return self.staging.stage(data)

    def test_staged_preview_then_confirm_deletes_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        preview, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        self.assertEqual(prepared.staged_id, staged.opaque_id)
        self.assertNotIn(staged.opaque_id, repr(preview))
        self.assertEqual(len(self.staged_files()), 1)
        result = self.confirm_staged(prepared)
        self.assertEqual(result.created, 1)
        self.assertEqual(self.staged_files(), [])
        self.assertEqual(self.account_count(), 1)

    def test_cancel_deletes_file_without_writing(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        self.assertTrue(
            self.service.cancel_staged(
                prepared, confirmation_token=prepared.confirmation_token
            )
        )
        self.assertEqual(self.staged_files(), [])
        self.assertEqual(self.account_count(), 0)
        self.assertFalse(
            self.service.cancel_staged(
                prepared, confirmation_token=prepared.confirmation_token
            )
        )

    def test_confirm_failure_still_deletes_file(self) -> None:
        staged = self.stage(payload({"account_id": "acct-a", "access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        self.accounts.create_account(candidate(account_id="acct-a"))
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm_staged(prepared)
        self.assertEqual(ctx.exception.code, "duplicate_conflict")
        self.assertEqual(self.staged_files(), [])
        self.assertEqual(self.account_count(), 1)

    def test_tampered_token_on_staged_is_rejected_and_keeps_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        tampered = dataclasses.replace(prepared, confirmation_token="2" * 64)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm_staged(tampered)
        self.assertEqual(ctx.exception.code, "preview_expired")
        # 验证不通过：不得删除明文暂存，也不得入库。
        self.assertEqual(self.staged_files(), [staged.opaque_id])
        self.assertEqual(self.account_count(), 0)

    def test_parse_failure_deletes_file(self) -> None:
        staged = self.stage(b'{"accounts": [')
        with self.assertRaises(ImportFailure) as ctx:
            self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        self.assertEqual(ctx.exception.code, "invalid_json")
        self.assertEqual(self.staged_files(), [])

    def test_missing_staged_file_is_safe_error(self) -> None:
        _, prepared = self.prepare(payload({"access_token": TOKEN_A}))
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.confirm_staged(prepared)
        self.assertEqual(ctx.exception.code, "staging_required")

    def test_confirm_does_not_need_the_staged_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        self.staging.remove(prepared.staged_id)
        result = self.confirm_staged(prepared)
        self.assertEqual(result.created, 1)
        self.assertEqual(self.staged_files(), [])
        self.assertEqual(self.account_count(), 1)

    def test_service_without_staging_refuses_staged_operations(self) -> None:
        service = ImportService(self.accounts, self.cipher)
        self.assertEqual(
            repr(service), "ImportService(max_bytes=8388608, staging=False)"
        )
        with self.assertRaises(ImportCommitFailure) as ctx:
            service.prepare_staged("a" * 32, ImportKind.GENERIC_JSON)
        self.assertEqual(ctx.exception.code, "staging_required")

    def test_invalid_staged_handle_is_rejected(self) -> None:
        service = ImportService(self.accounts, self.cipher, staging=self.staging)
        with self.assertRaises(ImportFailure) as ctx:
            service.prepare_staged(123, ImportKind.GENERIC_JSON)
        self.assertEqual(ctx.exception.code, "invalid_opaque_id")
        with self.assertRaises(ImportFailure) as ctx:
            service.prepare_staged("../outside", ImportKind.GENERIC_JSON)
        self.assertEqual(ctx.exception.code, "invalid_opaque_id")

    def test_prepare_bytes_never_touches_staging(self) -> None:
        self.prepare(payload({"access_token": TOKEN_A}))
        self.assertEqual(self.staged_files(), [])


class ConfirmTokenBindingTests(ImportTestBase):
    """确认/取消必须显式传入 token；错 token 不删文件、不入库。"""

    def stage(self, data: bytes):
        return self.staging.stage(data)

    def test_token_is_required_keyword(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        with self.assertRaises(TypeError):
            self.service.confirm(prepared)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            self.service.confirm_staged(prepared)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            self.service.cancel_staged(prepared)  # type: ignore[call-arg]
        self.assertEqual(self.staged_files(), [staged.opaque_id])
        self.assertEqual(self.account_count(), 0)

    def test_empty_or_non_string_token_is_rejected(self) -> None:
        _, prepared = self.prepare(payload({"access_token": TOKEN_A}))
        for value in (None, "", 0, b"0" * 64):
            with self.subTest(value=type(value).__name__):
                with self.assertRaises(ImportCommitFailure) as ctx:
                    self.service.confirm(
                        prepared,
                        confirmation_token=value,  # type: ignore[arg-type]
                    )
                self.assertEqual(ctx.exception.code, "prepared_invalid")
        self.assertEqual(self.account_count(), 0)

    def test_wrong_token_keeps_staged_file_and_writes_nothing(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.service.confirm_staged(prepared, confirmation_token="f" * 64)
        self.assertEqual(ctx.exception.code, "preview_expired")
        self.assertEqual(self.staged_files(), [staged.opaque_id])
        self.assertEqual(self.account_count(), 0)

    def test_wrong_token_on_cancel_keeps_staged_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.service.cancel_staged(prepared, confirmation_token="f" * 64)
        self.assertEqual(ctx.exception.code, "preview_expired")
        self.assertEqual(self.staged_files(), [staged.opaque_id])

    def test_correct_token_consumes_staged_before_db_write(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        real_create = self.accounts.create_accounts
        seen: dict[str, list[str]] = {}

        def spy(candidates, *, actor="admin", ip=None):
            seen["files"] = self.staged_files()
            return real_create(candidates, actor=actor, ip=ip)

        with mock.patch.object(self.accounts, "create_accounts", side_effect=spy):
            result = self.confirm_staged(prepared)
        self.assertEqual(seen["files"], [])
        self.assertEqual(result.created, 1)
        self.assertEqual(self.staged_files(), [])
        self.assertEqual(self.account_count(), 1)

    def test_staged_prepared_via_confirm_also_consumes_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        result = self.confirm(prepared)
        self.assertEqual(result.created, 1)
        self.assertEqual(self.staged_files(), [])
        self.assertEqual(self.account_count(), 1)

    def test_staged_invalid_selection_still_consumes_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        with self.assertRaises(ImportCommitFailure) as ctx:
            self.service.confirm_staged(
                prepared,
                [5],
                confirmation_token=prepared.confirmation_token,
            )
        self.assertEqual(ctx.exception.code, "selection_invalid")
        self.assertEqual(self.staged_files(), [])
        self.assertEqual(self.account_count(), 0)
        self.assertEqual(len(audit_rows(self.conn)), 0)

    def test_delete_failure_blocks_db_write(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        with mock.patch.object(
            LocalImportStaging,
            "remove",
            side_effect=ImportFailure("staged_io_error"),
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.confirm_staged(prepared)
        self.assertEqual(ctx.exception.code, "staged_delete_failed")
        self.assertNotIn("staged_io_error", str(ctx.exception))
        self.assertEqual(self.account_count(), 0)
        self.assertEqual(len(audit_rows(self.conn)), 0)
        self.assertEqual(self.staged_files(), [staged.opaque_id])

    def test_cancel_delete_failure_is_fixed_error(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        _, prepared = self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        with mock.patch.object(
            LocalImportStaging,
            "remove",
            side_effect=ImportFailure("staged_io_error"),
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.service.cancel_staged(
                    prepared, confirmation_token=prepared.confirmation_token
                )
        self.assertEqual(ctx.exception.code, "staged_delete_failed")

    def test_prepare_staged_invalid_kind_or_mode_deletes_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        with self.assertRaises(ValueError):
            self.service.prepare_staged(
                staged, "not-a-kind"  # type: ignore[arg-type]
            )
        self.assertEqual(self.staged_files(), [])

        staged = self.stage(payload({"access_token": TOKEN_A}))
        with self.assertRaises(ValueError):
            self.service.prepare_staged(
                staged,
                ImportKind.GENERIC_JSON,
                "bogus-mode",  # type: ignore[arg-type]
            )
        self.assertEqual(self.staged_files(), [])

    def test_prepare_staged_cipher_failure_deletes_file(self) -> None:
        staged = self.stage(payload({"access_token": TOKEN_A}))
        with mock.patch.object(
            self.cipher,
            "sealed_digest",
            side_effect=RuntimeError("SENSITIVE-CIPHER"),
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.service.prepare_staged(staged, ImportKind.GENERIC_JSON)
        self.assertEqual(ctx.exception.code, "preview_failed")
        self.assertNotIn("SENSITIVE", str(ctx.exception))
        self.assertEqual(self.staged_files(), [])


class PreviewFailureTests(ImportTestBase):
    """预览阶段（账户层/密码器）异常必须固定化，不泄露原始异常文本。"""

    def test_preview_db_failure_is_fixed(self) -> None:
        with mock.patch.object(
            self.accounts,
            "preview_duplicate_bases",
            side_effect=sqlite3.OperationalError("SENSITIVE-DB-PREVIEW"),
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.prepare(payload({"access_token": TOKEN_A}))
        self.assertEqual(ctx.exception.code, "preview_failed")
        self.assertNotIn("SENSITIVE", str(ctx.exception))
        self.assertNotIn("SENSITIVE", repr(ctx.exception))

    def test_preview_cipher_failure_is_fixed(self) -> None:
        with mock.patch.object(
            self.cipher,
            "sealed_digest",
            side_effect=RuntimeError("SENSITIVE-CIPHER-PREVIEW"),
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.prepare(payload({"access_token": TOKEN_A}))
        self.assertEqual(ctx.exception.code, "preview_failed")
        self.assertNotIn("SENSITIVE", str(ctx.exception))

    def test_preview_basis_contract_mismatch_is_fixed(self) -> None:
        with mock.patch.object(
            self.accounts, "preview_duplicate_bases", return_value=()
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.prepare(
                    payload({"access_token": TOKEN_A}, {"access_token": TOKEN_B})
                )
        self.assertEqual(ctx.exception.code, "preview_failed")


class BatchContractTests(ImportTestBase):
    """账户层已成功提交后，不得因返回形状异常而报告“未写入”。"""

    def test_contract_error_does_not_claim_nothing_was_written(self) -> None:
        _, prepared = self.prepare(payload({"access_token": TOKEN_A}))
        with mock.patch.object(
            self.accounts, "create_accounts", return_value=["local-id"]
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.confirm(prepared)
        self.assertEqual(ctx.exception.code, "commit_contract_error")
        self.assertNotIn("未写入", str(ctx.exception))
        self.assertIn("入库已完成", str(ctx.exception))

    def test_short_tuple_from_account_layer_is_contract_error(self) -> None:
        _, prepared = self.prepare(
            payload({"access_token": TOKEN_A}, {"access_token": TOKEN_B})
        )
        with mock.patch.object(
            self.accounts, "create_accounts", return_value=("only-one",)
        ):
            with self.assertRaises(ImportCommitFailure) as ctx:
                self.confirm(prepared)
        self.assertEqual(ctx.exception.code, "commit_contract_error")

    def test_real_account_layer_returns_stable_tuple(self) -> None:
        _, prepared = self.prepare(
            payload({"access_token": TOKEN_A}, {"access_token": TOKEN_B})
        )
        result = self.confirm(prepared)
        self.assertEqual(result.created, 2)
        self.assertEqual(result.created_indexes, (0, 1))


class AccountServiceBridgeTests(ImportTestBase):
    """账户层为导入开放的最小接口：只读 basis 与整批原子创建。"""

    def test_find_duplicate_basis_returns_only_fixed_codes(self) -> None:
        view = self.accounts.create_account(
            candidate(
                account_id="acct-1",
                access_token=jwt_token("sub-1"),
                email="user@example.test",
            )
        )
        self.assertEqual(
            self.accounts.find_duplicate_basis(
                candidate(
                    account_id="acct-1",
                    access_token=jwt_token("sub-9"),
                    email="other@example.test",
                )
            ),
            "account_id",
        )
        self.assertEqual(
            self.accounts.find_duplicate_basis(
                candidate(access_token=jwt_token("sub-1"))
            ),
            "jwt_sub",
        )
        self.assertEqual(
            self.accounts.find_duplicate_basis(
                candidate(access_token=TOKEN_A, email="User@Example.Test")
            ),
            "email",
        )
        self.assertIsNone(
            self.accounts.find_duplicate_basis(candidate(access_token=TOKEN_C))
        )
        self.assertNotEqual(
            self.accounts.find_duplicate_basis(candidate(account_id="acct-1")),
            view.id,
        )

    def test_batch_duplicate_precheck_rolls_back_everything(self) -> None:
        from app.accounts.models import DuplicateAccount

        with self.assertRaises(DuplicateAccount) as ctx:
            self.accounts.create_accounts(
                (
                    candidate(account_id="acct-a", access_token=jwt_token("s1")),
                    candidate(account_id="acct-a", access_token=jwt_token("s2")),
                )
            )
        self.assertEqual(ctx.exception.reason, "account_id")
        self.assertEqual(self.account_count(), 0)
        self.assertEqual(len(audit_rows(self.conn)), 0)
        self.assertFalse(self.conn.in_transaction)

    def test_batch_create_is_atomic_inside_outer_transaction(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        local_ids = self.accounts.create_accounts(
            (
                candidate(access_token=TOKEN_A),
                candidate(access_token=TOKEN_B),
            )
        )
        self.assertEqual(len(local_ids), 2)
        self.assertEqual(self.account_count(), 2)
        self.conn.execute("ROLLBACK")
        self.assertEqual(self.account_count(), 0)
        self.assertEqual(len(audit_rows(self.conn)), 0)

    def test_batch_create_rejects_empty_and_non_candidates(self) -> None:
        for value in ((), [object()], "not-a-sequence"):
            with self.subTest(value=type(value).__name__):
                with self.assertRaises(ValueError):
                    self.accounts.create_accounts(value)  # type: ignore[arg-type]
        self.assertEqual(self.account_count(), 0)

    def test_batch_identity_uses_token_sub_not_candidate_field(self) -> None:
        self.accounts.create_accounts(
            (
                candidate(access_token=jwt_token("sub-1")),
                candidate(access_token=TOKEN_A),
            )
        )
        self.assertEqual(self.account_count(), 2)
        self.assertEqual(
            self.accounts.find_duplicate_basis(
                candidate(access_token=jwt_token("sub-1"))
            ),
            "jwt_sub",
        )


class ImportServiceConstructionTests(unittest.TestCase):
    def test_rejects_incomplete_dependencies(self) -> None:
        class NoDigest:
            pass

        class AccountsOnly:
            def preview_duplicate_bases(self, candidates):
                return ()

            def create_accounts(self, candidates, *, actor="admin", ip=None):
                return ()

        with self.assertRaises(ValueError):
            ImportService(AccountsOnly(), NoDigest())
        with self.assertRaises(ValueError):
            ImportService(object(), make_cipher())
        with self.assertRaises(ValueError):
            ImportService(AccountsOnly(), make_cipher(), limits=object())  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ImportService(AccountsOnly(), make_cipher(), staging=object())  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
