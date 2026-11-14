"""Phase 4A API Key 服务：创建/验证/吊销、边界、节流、审计与泄露检查。"""

from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import db
from app.api_keys import models, repository, service as service_module
from app.api_keys.models import (
    API_KEY_CREATE,
    API_KEY_DIGEST_LABEL,
    API_KEY_REVOKE,
    INVALID_FORMAT,
    LAST_USED_MIN_INTERVAL_SECONDS,
    REVOKED_KEY,
    UNKNOWN_KEY,
    ApiKeyError,
    ApiKeyNotFound,
    ApiKeyRejected,
    ApiKeyValidationError,
)
from app.security.aead import AEADError
from tests.test_accounts_support import make_cipher
from tests.test_api_keys_support import (
    api_key_rows,
    audit_actions,
    audit_rows,
    audit_text,
    digest_of,
    insert_api_key_row,
    open_service,
)

TOKEN_RE = re.compile(r"^sk-lite-[A-Za-z0-9_-]{32,}$")
VALID_UNKNOWN_TOKEN = "sk-lite-" + "A" * 43


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.conn, self.service = open_service(self.root)
        self.addCleanup(self.conn.close)

    def _count(self, table: str) -> int:
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def _row(self, key_id: str) -> sqlite3.Row:
        return self.conn.execute(
            "SELECT * FROM api_keys WHERE id = ?", (key_id,)
        ).fetchone()

    def _create(self, name: str = "fixture", **kwargs):
        return self.service.create(name, **kwargs)


class CreateTests(_Base):
    def test_create_returns_well_formed_token_once_and_persists_only_hash(self) -> None:
        created = self._create("主密钥", actor="admin", ip="198.51.100.7")
        token = created.token
        self.assertRegex(token, TOKEN_RE)
        self.assertEqual(len(token), len("sk-lite-") + 43)
        self.assertEqual(created.key.prefix, token[:12])
        self.assertIsNone(created.key.last_used_at)
        self.assertIsNone(created.key.revoked_at)
        self.assertEqual(created.key.name, "主密钥")
        self.assertRegex(created.key.id, r"^[0-9a-f]{32}$")

        row = self._row(created.key.id)
        self.assertEqual(row["key_hash"], digest_of(self.service._cipher, token))
        self.assertEqual(row["prefix"], token[:12])
        self.assertEqual(row["name"], "主密钥")
        persisted = "|".join("" if v is None else str(v) for v in tuple(row))
        self.assertNotIn(token, persisted)
        # 不是裸 SHA256，也不是另一个域标签的摘要
        self.assertNotEqual(row["key_hash"], hashlib.sha256(token.encode()).hexdigest())
        self.assertNotEqual(
            row["key_hash"],
            self.service._cipher.sealed_digest(token, "account.email"),
        )

        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])
        audit = audit_rows(self.conn)[0]
        self.assertEqual(audit["target_ref"], created.key.id)
        self.assertEqual(audit["actor"], "admin")
        self.assertEqual(audit["ip"], "198.51.100.7")

    def test_tokens_are_unique_and_prefix_is_short(self) -> None:
        first = self._create("one")
        second = self._create("two")
        self.assertNotEqual(first.token, second.token)
        self.assertNotEqual(first.key.id, second.key.id)
        self.assertEqual(len(first.key.prefix), 12)
        self.assertEqual(len(second.key.prefix), 12)
        self.assertNotEqual(self._row(first.key.id)["key_hash"], self._row(second.key.id)["key_hash"])

    def test_repr_never_contains_token_prefix_or_name(self) -> None:
        marker = "NAME-MARKER-0123456789"
        created = self._create(marker)
        for text in (repr(created), str(created), repr(created.key), str(created.key)):
            self.assertNotIn(created.token, text)
            self.assertNotIn(created.key.prefix, text)
            self.assertNotIn(marker, text)
            self.assertNotIn(self._row(created.key.id)["key_hash"], text)
        stored = repository.find_api_key_by_hash(
            self.conn, self._row(created.key.id)["key_hash"]
        )
        assert stored is not None
        self.assertNotIn(created.key.prefix, repr(stored))
        self.assertNotIn(created.token, repr(stored))

    def test_audit_and_database_contain_no_plaintext_token(self) -> None:
        created = self._create("plain-check")
        self.conn.execute("PRAGMA wal_checkpoint(FULL)")
        for path in self.root.rglob("*"):
            if not path.is_file():
                continue
            self.assertNotIn(created.token.encode(), path.read_bytes(), msg=str(path))
        text = audit_text(self.conn)
        self.assertNotIn(created.token, text)
        self.assertNotIn(created.key.prefix, text)
        self.assertNotIn(created.key.name, text)
        self.assertNotIn(self._row(created.key.id)["key_hash"], text)
        for column in (
            str(row[1]) for row in self.conn.execute("PRAGMA table_info(api_keys)")
        ):
            self.assertNotIn(column, {"token", "secret", "plaintext", "api_key"})

    def test_name_boundaries_are_enforced_without_writes(self) -> None:
        valid = ("n" * 64, "中" * 21)
        for name in valid:
            with self.subTest(name=len(name)):
                created = self._create(name)
                self.assertEqual(created.key.name, name)
        invalid = (
            "",
            "n" * 65,
            "中" * 22,
            "line\nbreak",
            "tab\there",
            "del\x7f",
            "nul\x00byte",
            None,
            123,
        )
        before = self._count("api_keys")
        for name in invalid:
            with self.subTest(name=repr(name)):
                with self.assertRaises(ApiKeyValidationError) as ctx:
                    self._create(name)
                if isinstance(name, str) and name:
                    self.assertNotIn(name, str(ctx.exception))
        self.assertEqual(self._count("api_keys"), before)
        self.assertEqual(self._count("audit_log"), before)

    def test_actor_and_ip_are_whitelisted(self) -> None:
        cases = (
            {"actor": "user"},
            {"actor": None},
            {"actor": 1},
            {"ip": "x" * 46},
            {"ip": ""},
            {"ip": "bad\nip"},
            {"ip": 123},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ApiKeyValidationError):
                    self._create("fixture", **kwargs)
        self.assertEqual(self._count("api_keys"), 0)
        self.assertEqual(self._count("audit_log"), 0)

    def test_digest_uses_independent_label(self) -> None:
        created = self._create("label-check")
        row = self._row(created.key.id)
        cipher = self.service._cipher
        self.assertEqual(row["key_hash"], cipher.sealed_digest(created.token, API_KEY_DIGEST_LABEL))
        self.assertNotEqual(
            row["key_hash"], cipher.sealed_digest(created.token, "api_key.token.v2")
        )
        self.assertEqual(API_KEY_DIGEST_LABEL, "api_key.token")

    def test_cipher_failure_is_safely_wrapped(self) -> None:
        class BrokenCipher:
            def sealed_digest(self, value: str, label: str) -> str:
                raise RuntimeError("SECRET-MARKER-CIPHER")

        conn = self.conn
        broken = service_module.ApiKeyService(conn, BrokenCipher())
        with self.assertRaises(ApiKeyError) as ctx:
            broken.create("fixture")
        self.assertNotIn("SECRET-MARKER-CIPHER", str(ctx.exception))
        self.assertNotIn("SECRET-MARKER-CIPHER", repr(ctx.exception))
        self.assertEqual(self._count("api_keys"), 0)

    def test_invalid_digest_shape_is_rejected(self) -> None:
        class BadDigestCipher:
            def sealed_digest(self, value: str, label: str) -> str:
                return "not-hex"

        broken = service_module.ApiKeyService(self.conn, BadDigestCipher())
        with self.assertRaises(ApiKeyError):
            broken.create("fixture")
        self.assertEqual(self._count("api_keys"), 0)


class VerifyTests(_Base):
    def test_verify_returns_safe_view_and_touches_last_used_once(self) -> None:
        created = self._create("verify")
        with mock.patch(
            "app.api_keys.service.hmac.compare_digest", wraps=hmac.compare_digest
        ) as spy:
            view = self.service.verify(created.token)
        self.assertTrue(spy.called)
        self.assertEqual(view.id, created.key.id)
        self.assertEqual(view.prefix, created.key.prefix)
        self.assertEqual(view.name, "verify")
        self.assertIsNotNone(view.last_used_at)
        self.assertIsNone(view.revoked_at)

        first_used = view.last_used_at
        second = self.service.verify(created.token)
        self.assertEqual(second.last_used_at, first_used)
        # 有效验证不写审计
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])
        self.assertEqual(LAST_USED_MIN_INTERVAL_SECONDS, 60)

    def test_last_used_is_updated_after_throttle_interval(self) -> None:
        created = self._create("throttle")
        first = self.service.verify(created.token)
        scheduled = "2000-01-01T00:00:00.000000Z"
        self.conn.execute(
            "UPDATE api_keys SET created_at = ?, last_used_at = ? WHERE id = ?",
            (scheduled, scheduled, created.key.id),
        )
        second = self.service.verify(created.token)
        self.assertGreater(second.last_used_at or "", scheduled)
        self.assertEqual(self._row(created.key.id)["last_used_at"], second.last_used_at)
        self.assertNotEqual(self._row(created.key.id)["last_used_at"], scheduled)
        self.assertIsNotNone(first.last_used_at)

    def test_unknown_revoked_and_malformed_are_fixed_codes(self) -> None:
        created = self._create("states")
        self.service.revoke(created.key.id)

        with self.assertRaises(ApiKeyRejected) as revoked:
            self.service.verify(created.token)
        self.assertEqual(revoked.exception.code, REVOKED_KEY)

        with self.assertRaises(ApiKeyRejected) as unknown:
            self.service.verify(VALID_UNKNOWN_TOKEN)
        self.assertEqual(unknown.exception.code, UNKNOWN_KEY)

        malformed = (
            None,
            123,
            b"sk-lite-" + b"A" * 43,
            "",
            "abc",
            "sk-lite-" + "A" * 31,
            "other-" + "A" * 43,
            "sk-lite-" + "A" * 43 + "\n",
            "sk-lite-" + "A" * 42 + "中",
            "sk-lite-" + "A" * 300,
        )
        for token in malformed:
            with self.subTest(token=repr(token)):
                with self.assertRaises(ApiKeyRejected) as ctx:
                    self.service.verify(token)
                self.assertEqual(ctx.exception.code, INVALID_FORMAT)
                if isinstance(token, str) and token:
                    self.assertNotIn(token, str(ctx.exception))

    def test_unknown_and_malformed_never_echo_input(self) -> None:
        marker = "sk-lite-" + "SECRETMARKER" + "A" * 43
        for token in (marker, VALID_UNKNOWN_TOKEN):
            with self.assertRaises(ApiKeyRejected) as ctx:
                self.service.verify(token)
            self.assertNotIn(token, str(ctx.exception))
            self.assertNotIn(token, repr(ctx.exception))
        self.assertEqual(self._count("audit_log"), 0)

    def test_revoked_key_is_not_touched(self) -> None:
        created = self._create("revoked")
        self.service.revoke(created.key.id)
        before = self._row(created.key.id)["last_used_at"]
        with self.assertRaises(ApiKeyRejected):
            self.service.verify(created.token)
        self.assertEqual(self._row(created.key.id)["last_used_at"], before)


class VerifyRevokeSerializationTests(_Base):
    """fake-only 证据：verify 与 revoke 交错时不返回已吊销的 key。

    不靠线程/时序：用第二个连接与可控 repository 把“交错”确定性地插到
    verify 内部特定步骤上。
    """

    def _other_connection(self) -> sqlite3.Connection:
        """同库第二个连接；``busy_timeout=0`` 让写锁竞争立即暴露。"""
        other = db.connect(self.root / "app.sqlite3")
        other.execute("PRAGMA busy_timeout=0")
        self.addCleanup(other.close)
        return other

    def test_revoke_cannot_commit_between_decision_and_return(self) -> None:
        created = self._create("serialized")
        other = self._other_connection()
        real = repository.find_api_key_by_hash
        locked_reads: list[bool] = []
        revoked_at = models.utc_now()

        def hook(conn: sqlite3.Connection, key_hash: str):
            in_transaction = conn.in_transaction
            if in_transaction:
                locked_reads.append(True)
                # 判定进行中：另一连接不得提交 revoke（拿不到写锁）。
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute(
                        "UPDATE api_keys SET revoked_at = ? WHERE id = ?",
                        (revoked_at, created.key.id),
                    )
            return real(conn, key_hash)

        with mock.patch.object(
            service_module.repository, "find_api_key_by_hash", side_effect=hook
        ):
            view = self.service.verify(created.token)

        # 至少有一次“在写锁事务内”的判定读取，否则并发 revoke 无从被阻塞。
        self.assertTrue(locked_reads)
        self.assertEqual(view.id, created.key.id)
        self.assertIsNone(view.revoked_at)
        self.assertIsNotNone(view.last_used_at)
        self.assertIsNone(self._row(created.key.id)["revoked_at"])

        # 事务结束后 revoke 才能提交；此后的 verify 必须固定拒绝且不再触碰 last_used。
        other.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ?",
            (revoked_at, created.key.id),
        )
        used_before = self._row(created.key.id)["last_used_at"]
        with self.assertRaises(ApiKeyRejected) as ctx:
            self.service.verify(created.token)
        self.assertEqual(ctx.exception.code, REVOKED_KEY)
        self.assertEqual(self._row(created.key.id)["last_used_at"], used_before)
        # 有效验证不写审计；revoke 由其他连接直接改库
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])

    def test_stale_snapshot_before_decision_never_yields_valid_view(self) -> None:
        created = self._create("stale-snapshot")
        digest = str(self._row(created.key.id)["key_hash"])
        self.service.revoke(created.key.id)
        stale = repository.StoredApiKey(
            id=created.key.id,
            key_hash=digest,
            prefix=created.key.prefix,
            name="stale-snapshot",
            created_at=created.key.created_at,
            last_used_at=None,
            revoked_at=None,  # 旧快照：看起来仍未吊销
        )
        real = repository.find_api_key_by_hash
        # 只有无锁快筛拿到旧快照；持锁后的权威重读必须是真实行。
        stale_budget = {"left": 1}

        def hook(conn: sqlite3.Connection, key_hash: str):
            if stale_budget["left"] > 0:
                stale_budget["left"] -= 1
                return stale
            return real(conn, key_hash)

        with mock.patch.object(
            service_module.repository, "find_api_key_by_hash", side_effect=hook
        ):
            with self.assertRaises(ApiKeyRejected) as ctx:
                self.service.verify(created.token)

        self.assertEqual(ctx.exception.code, REVOKED_KEY)
        self.assertEqual(stale_budget["left"], 0)
        self.assertIsNone(self._row(created.key.id)["last_used_at"])
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE, API_KEY_REVOKE])

    def test_lock_confirmation_miss_without_revocation_fails_closed(self) -> None:
        """条件写未命中但重读仍为 active（矛盾/过期）时也不交出视图。"""
        created = self._create("lock-miss")
        with mock.patch.object(
            service_module.repository, "confirm_active_key", return_value=False
        ):
            with self.assertRaises(ApiKeyError) as ctx:
                self.service.verify(created.token)
        self.assertNotIn(created.token, str(ctx.exception))
        self.assertIsNone(self._row(created.key.id)["last_used_at"])
        self.assertIsNone(self._row(created.key.id)["revoked_at"])
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])

    def test_junk_tokens_fail_fast_without_contending_for_write_lock(self) -> None:
        """另一连接持写锁时，未知/垃圾 token 的快筛不进入事务、不抢写锁。"""
        other = self._other_connection()
        # busy_timeout=0 只在回归时改变表现：若快筛误入 BEGIN IMMEDIATE，
        # 会立即报 database is locked 而不是等待 5s；正常路径完全无时序依赖。
        self.conn.execute("PRAGMA busy_timeout=0")
        other.execute("BEGIN IMMEDIATE")
        try:
            self.assertFalse(self.conn.in_transaction)
            cases = (
                (VALID_UNKNOWN_TOKEN, UNKNOWN_KEY),
                ("sk-lite-" + "!" * 43, INVALID_FORMAT),
                ("", INVALID_FORMAT),
                (None, INVALID_FORMAT),
            )
            for token, code in cases:
                with self.subTest(code=code, token=repr(token)):
                    with self.assertRaises(ApiKeyRejected) as ctx:
                        self.service.verify(token)
                    self.assertEqual(ctx.exception.code, code)
                    # 未进入事务，也没有试探写锁。
                    self.assertFalse(self.conn.in_transaction)
        finally:
            other.execute("ROLLBACK")
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self._count("audit_log"), 0)

    def test_verify_inside_outer_transaction_uses_savepoint(self) -> None:
        created = self._create("nested-verify")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            view = self.service.verify(created.token)
            self.assertEqual(view.id, created.key.id)
            self.assertIsNotNone(view.last_used_at)
            # 无值变更的条件写不改变吊销状态
            self.assertIsNone(self._row(created.key.id)["revoked_at"])
        finally:
            self.conn.execute("ROLLBACK")
        self.assertIsNone(self._row(created.key.id)["last_used_at"])
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])
        self.assertIsNotNone(self.service.verify(created.token).last_used_at)
        self.assertIsNotNone(self._row(created.key.id)["last_used_at"])

    def test_nested_verify_with_stale_read_snapshot_fails_closed(self) -> None:
        """外层 deferred 只读快照 + 并发吊销：节流也不能放过旧 active view。"""
        created = self._create("nested-stale")
        other = self._other_connection()
        self.conn.execute("PRAGMA busy_timeout=0")
        # last_used 处于 60s 节流窗口：条件更新本会“未命中”，不能据此放行。
        self.assertIsNotNone(self.service.verify(created.token).last_used_at)
        throttled = self._row(created.key.id)["last_used_at"]

        self.conn.execute("BEGIN")  # deferred：只读快照
        try:
            self.conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()
            other.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ?",
                (models.utc_now(), created.key.id),
            )
            with self.assertRaises(ApiKeyError) as ctx:
                self.service.verify(created.token)
            self.assertNotIn(created.token, str(ctx.exception))
            # 外层事务未被破坏，但快照内仍看不到吊销（正是危险点）。
            self.assertTrue(self.conn.in_transaction)
            snapshot = self.conn.execute(
                "SELECT revoked_at FROM api_keys WHERE id = ?", (created.key.id,)
            ).fetchone()
            self.assertIsNone(snapshot["revoked_at"])
        finally:
            self.conn.execute("ROLLBACK")

        # 无有效视图、未触碰 last_used、无多余审计（verify 从不写审计）。
        self.assertEqual(self._row(created.key.id)["last_used_at"], throttled)
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])
        with self.assertRaises(ApiKeyRejected) as ctx:
            self.service.verify(created.token)
        self.assertEqual(ctx.exception.code, REVOKED_KEY)
        self.assertEqual(self._row(created.key.id)["last_used_at"], throttled)


class RevokeTests(_Base):
    def test_revoke_is_idempotent_and_audited_once(self) -> None:
        created = self._create("revoke")
        first = self.service.revoke(created.key.id, actor="admin", ip="192.0.2.1")
        self.assertIsNotNone(first.revoked_at)
        second = self.service.revoke(created.key.id)
        self.assertEqual(second.revoked_at, first.revoked_at)
        self.assertEqual(self._row(created.key.id)["revoked_at"], first.revoked_at)
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE, API_KEY_REVOKE])
        audit = audit_rows(self.conn)[-1]
        self.assertEqual(audit["target_ref"], created.key.id)
        self.assertEqual(audit["ip"], "192.0.2.1")
        # 吊销不改变 hash/name/prefix
        self.assertEqual(self._row(created.key.id)["key_hash"], digest_of(self.service._cipher, created.token))

    def test_revoke_unknown_id_raises_without_values(self) -> None:
        with self.assertRaises(ApiKeyNotFound):
            self.service.revoke("f" * 32)
        self.assertEqual(self._count("audit_log"), 0)

    def test_revoke_input_boundaries(self) -> None:
        for key_id in (None, "", "A" * 32, "a" * 31, "a" * 33, 123):
            with self.subTest(key_id=repr(key_id)):
                with self.assertRaises(ApiKeyValidationError):
                    self.service.revoke(key_id)
        created = self._create("guarded")
        for kwargs in (
            {"actor": "user"},
            {"actor": None},
            {"ip": "x" * 46},
            {"ip": "bad\nip"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ApiKeyValidationError):
                    self.service.revoke(created.key.id, **kwargs)
        self.assertIsNone(self._row(created.key.id)["revoked_at"])
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])

    def test_verify_after_revoke_is_rejected(self) -> None:
        created = self._create("post-revoke")
        self.service.revoke(created.key.id)
        with self.assertRaises(ApiKeyRejected) as ctx:
            self.service.verify(created.token)
        self.assertEqual(ctx.exception.code, REVOKED_KEY)


class TransactionTests(_Base):
    def test_create_inside_outer_transaction_rolls_back_with_outer(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        created = self.service.create("nested")
        self.conn.execute("ROLLBACK")
        self.assertEqual(self._count("api_keys"), 0)
        self.assertEqual(self._count("audit_log"), 0)
        with self.assertRaises(ApiKeyRejected):
            self.service.verify(created.token)

    def test_create_inside_outer_transaction_commits_with_outer(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        created = self.service.create("nested")
        self.conn.execute("COMMIT")
        self.assertEqual(self._count("api_keys"), 1)
        self.assertEqual(self._count("audit_log"), 1)
        self.assertEqual(self.service.verify(created.token).id, created.key.id)

    def test_revoke_inside_outer_transaction_rolls_back(self) -> None:
        created = self._create("nested-revoke")
        self.conn.execute("BEGIN IMMEDIATE")
        self.service.revoke(created.key.id)
        self.conn.execute("ROLLBACK")
        self.assertIsNone(self._row(created.key.id)["revoked_at"])
        self.assertEqual(audit_actions(self.conn), [API_KEY_CREATE])
        self.assertEqual(self.service.verify(created.token).id, created.key.id)

    def test_audit_failure_rolls_back_key_creation(self) -> None:
        with mock.patch.object(
            service_module.repository,
            "insert_audit",
            side_effect=sqlite3.IntegrityError("audit unavailable"),
        ):
            with self.assertRaises(ApiKeyError) as ctx:
                self.service.create("rollback")
        self.assertNotIn("audit unavailable", str(ctx.exception))
        self.assertEqual(self._count("api_keys"), 0)
        self.assertEqual(self._count("audit_log"), 0)

    def test_non_hash_integrity_error_is_safely_wrapped(self) -> None:
        with mock.patch.object(
            service_module.repository,
            "insert_api_key",
            side_effect=sqlite3.IntegrityError("CHECK constraint failed: name"),
        ):
            with self.assertRaises(ApiKeyError) as ctx:
                self.service.create("fixture")
        self.assertNotIn("CHECK constraint failed", str(ctx.exception))
        self.assertEqual(self._count("api_keys"), 0)


class CollisionTests(_Base):
    def test_repeated_token_nonce_is_retried_then_fails_safely(self) -> None:
        fixed = "A" * 43
        with mock.patch.object(service_module.secrets, "token_urlsafe", return_value=fixed):
            created = self.service.create("first")
            with self.assertRaises(ApiKeyError) as ctx:
                self.service.create("second")
        self.assertEqual(created.token, "sk-lite-" + fixed)
        self.assertNotIn(fixed, str(ctx.exception))
        self.assertEqual(self._count("api_keys"), 1)
        self.assertEqual(self._count("audit_log"), 1)

    def test_collision_then_new_nonce_succeeds(self) -> None:
        fixed = "B" * 43
        sequence = [fixed, fixed, "C" * 43]
        with mock.patch.object(
            service_module.secrets, "token_urlsafe", side_effect=sequence
        ):
            first = self.service.create("first")
            second = self.service.create("second")
        self.assertNotEqual(first.token, second.token)
        self.assertEqual(self._count("api_keys"), 2)
        self.assertEqual(self._count("audit_log"), 2)


class ConstructorTests(unittest.TestCase):
    def test_foreign_keys_must_be_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn, _ = open_service(Path(tmp))
            try:
                conn.execute("PRAGMA foreign_keys=OFF")
                with self.assertRaises(ApiKeyError):
                    service_module.ApiKeyService(conn, make_cipher())
            finally:
                conn.close()

    def test_cipher_contract_is_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn, _ = open_service(Path(tmp))
            try:
                with self.assertRaises(ValueError):
                    service_module.ApiKeyService(conn, object())
            finally:
                conn.close()

    def test_reject_code_whitelist(self) -> None:
        self.assertEqual(ApiKeyRejected("bogus").code, UNKNOWN_KEY)
        self.assertEqual(ApiKeyRejected(REVOKED_KEY).code, REVOKED_KEY)
        self.assertEqual(models.INVALID_FORMAT, INVALID_FORMAT)


class ListKeysTests(_Base):
    """Phase 4C：只读安全列表（不改 schema/审计，不返回 hash/token）。"""

    def test_list_returns_safe_views_in_created_desc_id_desc_order(self) -> None:
        insert_api_key_row(
            self.conn, id="a" * 32, key_hash="1" * 64, name="first",
            created_at="2025-01-01T00:00:00.000000Z",
        )
        insert_api_key_row(
            self.conn, id="b" * 32, key_hash="2" * 64, name="second",
            created_at="2025-01-01T00:00:00.000000Z",
        )
        insert_api_key_row(
            self.conn, id="c" * 32, key_hash="3" * 64, name="third",
            created_at="2025-01-02T00:00:00.000000Z",
        )
        views = self.service.list_keys()
        self.assertEqual([view.id for view in views], ["c" * 32, "b" * 32, "a" * 32])
        for view in views:
            self.assertFalse(hasattr(view, "key_hash"))
            self.assertFalse(hasattr(view, "token"))
            self.assertNotIn("sk-lite", repr(view))
            self.assertNotIn(view.name, repr(view))
        self.assertEqual(self.service.list_keys(limit=2)[0].id, "c" * 32)
        self.assertEqual(len(self.service.list_keys(limit=2)), 2)
        self.assertEqual(self.service.list_keys(limit=100).__len__(), 3)
        self.assertEqual(audit_actions(self.conn), [])

    def test_revoked_keys_remain_visible_with_status(self) -> None:
        created = self._create("listed")
        self.service.revoke(created.key.id)
        view = self.service.list_keys()[0]
        self.assertEqual(view.id, created.key.id)
        self.assertIsNotNone(view.revoked_at)
        self.assertEqual(view.prefix, created.key.prefix)

    def test_limit_is_bounded_and_bool_is_rejected(self) -> None:
        for limit in (0, -1, 101, True, False, 1.5, "10", None):
            with self.subTest(limit=limit):
                with self.assertRaises(ApiKeyValidationError):
                    self.service.list_keys(limit)  # type: ignore[arg-type]
        self.assertEqual(self.service.list_keys(1), ())

    def test_list_does_not_modify_schema_or_audit(self) -> None:
        before = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='api_keys'"
        ).fetchone()[0]
        self.service.list_keys()
        after = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='api_keys'"
        ).fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(audit_rows(self.conn), [])

    def test_repository_list_also_validates_limit(self) -> None:
        with self.assertRaises(ValueError):
            repository.list_keys(self.conn, limit=101)
        with self.assertRaises(ValueError):
            repository.list_keys(self.conn, limit=True)
        self.assertEqual(repository.list_keys(self.conn, limit=100), ())


if __name__ == "__main__":
    unittest.main()
