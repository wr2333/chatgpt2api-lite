"""首启管理员初始化：文件创建/读取/权限/symlink/清理与固定错误。"""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import bootstrap
from app.admin import initial, repository
from app.admin.models import DEFAULT_ADMIN_PASSWORD, AdminInitializationError
from app.admin.passwords import PasswordHasher
from app.config import Paths
from tests.support import bootstrap_for_tests
from tests.test_admin_support import (
    TEST_ITERATIONS,
    FIXED_NOW,
    credential_row,
    open_migrated_db,
)

PASSWORD = "initial-password-0123456789"


class InitialAdminFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = self.root / "secrets" / initial.INITIAL_PASSWORD_FILENAME
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = open_migrated_db(self.root / "db")
        self.addCleanup(self.conn.close)
        self.hasher = PasswordHasher(iterations=TEST_ITERATIONS)
        self.allow_non_posix = os.name != "posix"

    def _ensure(self, **kwargs):
        return initial.ensure_initial_admin(
            self.conn,
            path=self.path,
            hasher=self.hasher,
            allow_non_posix=self.allow_non_posix,
            now=FIXED_NOW,
            **kwargs,
        )

    def _write_initial(self, password: str = PASSWORD, mode: int = 0o400) -> None:
        self.path.write_text(password + "\n", encoding="utf-8")
        os.chmod(self.path, mode)

    def test_creates_single_admin_file_and_verifier_without_plaintext(self) -> None:
        result = self._ensure()
        self.assertTrue(result.created_credentials)
        self.assertTrue(result.created_password_file)
        self.assertTrue(self.path.is_file())
        content = self.path.read_text(encoding="utf-8").rstrip("\n")
        row = credential_row(self.conn)
        # 初始密码固定为 admin（首次登录强制改密）。
        self.assertEqual(content, DEFAULT_ADMIN_PASSWORD)
        self.assertIsNotNone(row)
        self.assertEqual(row["username"], "admin")
        self.assertEqual(row["must_change"], 1)
        self.assertEqual(row["failed_attempts"], 0)
        self.assertIsNone(row["locked_until"])
        self.assertEqual(row["created_at"], FIXED_NOW)
        self.assertTrue(self.hasher.verify(content, row["password_verifier"]))
        self.assertNotEqual(content, row["password_verifier"])
        self.assertNotIn(content, row["password_verifier"])
        self.assertTrue(row["password_verifier"].startswith("pbkdf2_sha256$v1$"))
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM admin_credentials").fetchone()[0], 1
        )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0], 0)

    @unittest.skipUnless(os.name == "posix", "POSIX 权限位语义")
    def test_created_file_is_owner_read_only(self) -> None:
        self._ensure()
        st = self.path.stat()
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o400)
        self.assertEqual(st.st_uid, os.geteuid())

    def test_second_start_is_idempotent(self) -> None:
        self._ensure()
        before = credential_row(self.conn)
        before_text = self.path.read_text(encoding="utf-8")
        result = self._ensure()
        after = credential_row(self.conn)
        self.assertFalse(result.created_credentials)
        self.assertFalse(result.created_password_file)
        self.assertFalse(result.removed_stale_password_file)
        self.assertEqual(before["password_verifier"], after["password_verifier"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before_text)

    def test_existing_file_completes_unfinished_initialization(self) -> None:
        self._write_initial()
        result = self._ensure()
        self.assertTrue(result.created_credentials)
        self.assertFalse(result.created_password_file)
        self.assertTrue(result.used_existing_password_file)
        row = credential_row(self.conn)
        self.assertTrue(self.hasher.verify(PASSWORD, row["password_verifier"]))
        self.assertEqual(
            self.path.read_text(encoding="utf-8").rstrip("\n"), PASSWORD
        )

    def test_existing_file_is_not_overwritten(self) -> None:
        self._write_initial()
        with self.assertRaises(AdminInitializationError):
            initial.write_initial_password_file(self.path, "other-password-0123456789")
        self.assertEqual(
            self.path.read_text(encoding="utf-8").rstrip("\n"), PASSWORD
        )

    def test_symlink_is_rejected_for_read_and_delete(self) -> None:
        target = self.root / "real-initial.txt"
        target.write_text(PASSWORD + "\n", encoding="utf-8")
        os.chmod(target, 0o400)
        try:
            os.symlink(target, self.path)
        except (OSError, NotImplementedError):
            self.skipTest("当前主机不支持创建符号链接")
        with self.assertRaises(AdminInitializationError) as ctx:
            initial.read_initial_password(
                self.path, allow_non_posix=self.allow_non_posix
            )
        self.assertNotIn(str(self.path), str(ctx.exception))
        with self.assertRaises(AdminInitializationError):
            initial.delete_initial_password_file(
                self.path, allow_non_posix=self.allow_non_posix
            )

    @unittest.skipUnless(os.name == "posix", "POSIX 权限语义")
    def test_loose_posix_permissions_are_rejected(self) -> None:
        for mode in (0o644, 0o600, 0o440, 0o660):
            with self.subTest(mode=oct(mode)):
                self._write_initial(mode=mode)
                with self.assertRaises(AdminInitializationError):
                    initial.read_initial_password(
                        self.path, allow_non_posix=False
                    )
                with self.assertRaises(AdminInitializationError):
                    initial.delete_initial_password_file(
                        self.path, allow_non_posix=False
                    )

    @unittest.skipIf(os.name == "posix", "仅非 POSIX 主机的严格性")
    def test_non_posix_requires_explicit_override(self) -> None:
        self._write_initial()
        with self.assertRaises(AdminInitializationError):
            initial.read_initial_password(self.path, allow_non_posix=False)
        self.assertEqual(
            initial.read_initial_password(self.path, allow_non_posix=True), PASSWORD
        )

    def test_missing_file_with_pending_change_blocks(self) -> None:
        self._ensure()
        self.path.unlink()
        with self.assertRaises(AdminInitializationError) as ctx:
            self._ensure()
        self.assertIn("初始密码文件缺失", str(ctx.exception))
        self.assertNotIn(str(self.root), str(ctx.exception))

    def test_mismatched_existing_file_blocks(self) -> None:
        self._ensure()
        self._write_initial("different-password-012345")
        with self.assertRaises(AdminInitializationError):
            self._ensure()

    def test_stale_file_is_removed_after_password_change(self) -> None:
        self._ensure()
        repository.update_credentials(
            self.conn,
            username="admin",
            password_verifier=self.hasher.hash("changed-password-0123"),
            updated_at=FIXED_NOW,
        )
        self.assertEqual(credential_row(self.conn)["must_change"], 0)
        result = self._ensure()
        self.assertTrue(result.removed_stale_password_file)
        self.assertFalse(self.path.exists())
        self.assertFalse(self._ensure().removed_stale_password_file)

    def test_short_initial_password_is_accepted_but_malformed_is_rejected(self) -> None:
        # 初始密码固定为短口令 admin：初始化合法。
        self._ensure()
        self.assertEqual(
            self.path.read_text(encoding="utf-8").rstrip("\n"),
            DEFAULT_ADMIN_PASSWORD,
        )
        # 空内容/控制字符/超长仍非法。
        for content in ("", "valid-password-0123\x00\n", "a" * 300 + "\n"):
            with self.subTest(content=repr(content)):
                if self.path.exists():
                    os.chmod(self.path, 0o600)
                self.path.unlink(missing_ok=True)
                self.path.write_text(content, encoding="utf-8")
                os.chmod(self.path, 0o400)
                with self.assertRaises(AdminInitializationError):
                    self._ensure()

    def test_post_write_verification_failure_cleans_new_file_and_rolls_back(self) -> None:
        with mock.patch.object(
            initial,
            "_verify_written_file",
            side_effect=AdminInitializationError("bad permissions"),
        ):
            with self.assertRaises(AdminInitializationError):
                self._ensure()
        self.assertFalse(self.path.exists())
        self.assertIsNone(repository.get_credentials(self.conn))

    def test_ensure_rolls_back_on_write_failure(self) -> None:
        with mock.patch.object(
            initial,
            "write_initial_password_file",
            side_effect=AdminInitializationError("write failed"),
        ):
            with self.assertRaises(AdminInitializationError):
                self._ensure()
        self.assertIsNone(repository.get_credentials(self.conn))
        self.assertFalse(self.path.exists())

    # ------------------------------------------------ 续跑分支（已有文件）
    def test_resume_branch_fsyncs_parent_before_db_insert(self) -> None:
        self._write_initial()
        events: list[str] = []
        real_fsync = initial._fsync_parent_directory
        real_insert = repository.insert_credentials

        def tracking_fsync(path):
            events.append("fsync")
            return real_fsync(path)

        def tracking_insert(conn, **kwargs):
            events.append("insert")
            # 初始化固定写入默认用户名 admin（登录需用户名 + 密码）。
            self.assertEqual(kwargs.get("username"), "admin")
            return real_insert(conn, **kwargs)

        with mock.patch.object(
            initial, "_fsync_parent_directory", side_effect=tracking_fsync
        ), mock.patch.object(
            repository, "insert_credentials", side_effect=tracking_insert
        ):
            result = self._ensure()
        self.assertEqual(events, ["fsync", "insert"])
        self.assertTrue(result.created_credentials)
        self.assertTrue(result.used_existing_password_file)
        self.assertFalse(result.created_password_file)
        self.assertEqual(
            credential_row(self.conn)["created_at"], FIXED_NOW
        )

    def test_resume_branch_fsync_failure_writes_no_db_and_keeps_file(self) -> None:
        self._write_initial()
        with mock.patch.object(
            initial, "_fsync_parent_directory", side_effect=OSError("boom")
        ):
            with self.assertRaises(AdminInitializationError) as ctx:
                self._ensure()
        message = str(ctx.exception)
        self.assertEqual(message, "管理员初始化失败")
        self.assertNotIn("boom", message)
        self.assertNotIn(str(self.root), message)
        # 既有文件不是本次新建：必须保留且内容不变。
        self.assertTrue(self.path.is_file())
        self.assertEqual(
            self.path.read_text(encoding="utf-8").rstrip("\n"), PASSWORD
        )
        self.assertIsNone(repository.get_credentials(self.conn))
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM admin_credentials").fetchone()[0],
            0,
        )
        # 目录项持久化恢复后，同一文件仍可完成初始化。
        retry = self._ensure()
        self.assertTrue(retry.used_existing_password_file)
        self.assertTrue(
            self.hasher.verify(PASSWORD, credential_row(self.conn)["password_verifier"])
        )

    # -------------------------------------------------- 新建文件分支回归
    def _assert_no_leftovers(self) -> None:
        remaining = sorted(path.name for path in self.path.parent.iterdir())
        self.assertEqual(remaining, [], msg=f"残留半成品：{remaining}")

    def test_new_file_fsync_failure_removes_file_and_writes_no_db(self) -> None:
        with mock.patch.object(
            initial, "_fsync_parent_directory", side_effect=OSError("boom")
        ):
            with self.assertRaises(AdminInitializationError) as ctx:
                self._ensure()
        message = str(ctx.exception)
        self.assertEqual(message, "管理员初始化失败")
        self.assertNotIn("boom", message)
        self.assertNotIn(str(self.root), message)
        self.assertFalse(self.path.exists())
        self._assert_no_leftovers()
        self.assertIsNone(repository.get_credentials(self.conn))

    def test_insert_failure_keeps_file_for_next_initialization(self) -> None:
        with mock.patch.object(
            repository, "insert_credentials", side_effect=sqlite3.Error("db boom")
        ):
            with self.assertRaises(AdminInitializationError) as ctx:
                self._ensure()
        message = str(ctx.exception)
        self.assertEqual(message, "管理员初始化失败")
        self.assertNotIn("db boom", message)
        self.assertTrue(self.path.is_file())
        content = self.path.read_text(encoding="utf-8").rstrip("\n")
        self.assertIsNone(repository.get_credentials(self.conn))
        # 下次 bootstrap 用同一文件完成初始化（不重新生成密码）。
        result = self._ensure()
        self.assertTrue(result.used_existing_password_file)
        self.assertFalse(result.created_password_file)
        self.assertTrue(
            self.hasher.verify(content, credential_row(self.conn)["password_verifier"])
        )

    def test_fallback_without_hardlink_creates_single_file(self) -> None:
        with mock.patch.object(
            initial.os, "link", side_effect=OSError("no hardlink")
        ):
            initial.write_initial_password_file(self.path, PASSWORD)
        self.assertEqual(
            [path.name for path in self.path.parent.iterdir()],
            [initial.INITIAL_PASSWORD_FILENAME],
        )
        self.assertEqual(
            self.path.read_text(encoding="utf-8").rstrip("\n"), PASSWORD
        )
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o400)

    def _fallback_failure(self, stage: str) -> None:
        """硬链接不可用时回退到 O_EXCL 创建；目标文件发布后任一阶段失败。"""
        real_fdopen = os.fdopen
        real_fsync = os.fsync
        real_chmod = os.chmod
        opened: list[str] = []
        fsync_calls: list[int] = []
        chmod_calls: list[int] = []

        class _Handle:
            def __init__(self, handle) -> None:
                self._handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                self._handle.close()
                return False

            def write(self, data):
                if stage == "write":
                    raise OSError("write boom")
                return self._handle.write(data)

            def flush(self) -> None:
                return self._handle.flush()

            def fileno(self) -> int:
                return self._handle.fileno()

        def fake_fdopen(fd, mode="r", *args, **kwargs):
            handle = real_fdopen(fd, mode, *args, **kwargs)
            opened.append(mode)
            # 第 1 次是临时文件；第 2 次是回退分支中的目标文件。
            if len(opened) == 2:
                return _Handle(handle)
            return handle

        def fake_fsync(fd) -> None:
            fsync_calls.append(fd)
            if stage == "fsync" and len(fsync_calls) == 2:
                raise OSError("fsync boom")
            return real_fsync(fd)

        def fake_chmod(path, mode, *args, **kwargs):
            chmod_calls.append(1)
            if stage == "chmod" and len(chmod_calls) == 2:
                raise OSError("chmod boom")
            return real_chmod(path, mode, *args, **kwargs)

        with mock.patch.object(
            initial.os, "link", side_effect=OSError("no hardlink")
        ), mock.patch.object(
            initial.os, "fdopen", side_effect=fake_fdopen
        ), mock.patch.object(
            initial.os, "fsync", side_effect=fake_fsync
        ), mock.patch.object(
            initial.os, "chmod", side_effect=fake_chmod
        ):
            with self.assertRaises(AdminInitializationError) as ctx:
                self._ensure()
        self.assertEqual([str(x) for x in ctx.exception.args], ["初始密码文件写入失败"])
        self.assertNotIn("boom", str(ctx.exception))

    def test_fallback_write_failure_leaves_no_half_product(self) -> None:
        self._fallback_failure("write")
        self.assertFalse(self.path.exists())
        self._assert_no_leftovers()
        self.assertIsNone(repository.get_credentials(self.conn))

    def test_fallback_fsync_failure_leaves_no_half_product(self) -> None:
        self._fallback_failure("fsync")
        self.assertFalse(self.path.exists())
        self._assert_no_leftovers()
        self.assertIsNone(repository.get_credentials(self.conn))

    def test_fallback_chmod_failure_leaves_no_half_product(self) -> None:
        self._fallback_failure("chmod")
        self.assertFalse(self.path.exists())
        self._assert_no_leftovers()
        self.assertIsNone(repository.get_credentials(self.conn))


class BootstrapAdminInitializationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")

    def test_bootstrap_creates_initial_admin_and_is_idempotent(self) -> None:
        bootstrap_for_tests(self.paths)
        path = self.paths.admin_initial_password_path
        self.assertTrue(path.is_file())
        first = path.read_text(encoding="utf-8")
        bootstrap_for_tests(self.paths)
        self.assertEqual(path.read_text(encoding="utf-8"), first)
        from app import db

        with db.open_db(self.paths.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM admin_credentials").fetchone()[0], 1
            )
            row = credential_row(conn)
            self.assertEqual(row["must_change"], 1)
            self.assertNotIn(first.rstrip("\n"), row["password_verifier"])

    def test_bootstrap_logs_only_the_fixed_file_path(self) -> None:
        with self.assertLogs("app.bootstrap", level="INFO") as captured:
            bootstrap_for_tests(self.paths)
        path = self.paths.admin_initial_password_path
        content = path.read_text(encoding="utf-8").rstrip("\n")
        # 初始密码固定为 admin（首次登录强制改密）。
        self.assertEqual(content, DEFAULT_ADMIN_PASSWORD)
        init_lines = [line for line in captured.output if "管理员初始化完成" in line]
        self.assertEqual(len(init_lines), 1, msg="\n".join(captured.output))
        # 该条日志只含固定文案 + 固定文件路径，绝不带文件内容或 verifier。
        self.assertEqual(
            init_lines[0], f"INFO:app.bootstrap:管理员初始化完成：初始密码文件={path}"
        )
        self.assertNotIn("pbkdf2_sha256", "\n".join(captured.output))

    def test_bootstrap_logs_fixed_path_when_reusing_existing_file(self) -> None:
        bootstrap_for_tests(self.paths)
        path = self.paths.admin_initial_password_path
        content = path.read_text(encoding="utf-8").rstrip("\n")
        self.assertEqual(content, DEFAULT_ADMIN_PASSWORD)
        from app import db

        with db.open_db(self.paths.db_path) as conn:
            conn.execute("DELETE FROM admin_credentials")
        fake_logger = mock.Mock()
        with mock.patch.object(bootstrap, "logger", fake_logger):
            bootstrap_for_tests(self.paths)
        calls = (
            fake_logger.info.call_args_list
            + fake_logger.warning.call_args_list
            + fake_logger.error.call_args_list
        )
        rendered = "\n".join(repr(call) for call in calls)
        self.assertIn(path.as_posix(), rendered.replace("\\", "/"))
        # 初始密码固定为 admin，而固定文件名本身也含 admin：只能断言日志参数
        # 只有“固定文案 + 固定路径”，绝不包含内容/verifier 等其它值。
        path_calls = [
            call
            for call in calls
            if len(call.args) == 2 and str(call.args[1]) == str(path)
        ]
        self.assertEqual(
            path_calls,
            [mock.call("管理员初始化完成：初始密码文件=%s", path)],
        )
        self.assertNotIn("pbkdf2_sha256", rendered)
        self.assertEqual(path.read_text(encoding="utf-8").rstrip("\n"), content)

    def test_bootstrap_purges_expired_admin_sessions(self) -> None:
        bootstrap_for_tests(self.paths)
        from app import db

        with db.open_db(self.paths.db_path) as conn:
            conn.execute(
                """
                INSERT INTO admin_sessions
                    (id, token_hash, created_at, last_seen_at,
                     idle_expires_at, absolute_expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "a" * 32,
                    "b" * 64,
                    "2000-01-01T00:00:00.000000Z",
                    "2000-01-01T00:00:01.000000Z",
                    "2000-01-01T00:00:02.000000Z",
                    "2000-01-01T01:00:00.000000Z",
                ),
            )
        bootstrap_for_tests(self.paths)
        with db.open_db(self.paths.db_path) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0], 0
            )

    def test_bootstrap_maps_admin_failure_to_fixed_safe_error(self) -> None:
        marker = "SECRET-MARKER-INITIAL"
        with mock.patch(
            "app.bootstrap.admin_initial.ensure_initial_admin",
            side_effect=AdminInitializationError(marker),
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap_for_tests(self.paths)
        message = str(ctx.exception)
        self.assertIn("管理员初始化失败", message)
        self.assertNotIn(marker, message)
        self.assertNotIn(str(self.paths.data_dir), message)


if __name__ == "__main__":
    unittest.main()
