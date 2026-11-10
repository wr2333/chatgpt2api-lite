from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from app.security import keys as key_files


class PermissionRuleTests(unittest.TestCase):
    """§9 单一规则的纯函数测试（与操作系统无关）：只接受 0400 + 属主 app UID。"""

    def test_owner_read_only_with_matching_uid(self) -> None:
        self.assertTrue(key_files.permission_allowed(0o400, 10001, 10001, uid=10001, gid=10001))

    def test_owner_read_only_with_other_uid(self) -> None:
        self.assertFalse(key_files.permission_allowed(0o400, 0, 10001, uid=10001, gid=10001))

    def test_group_read_only_is_rejected(self) -> None:
        # 0440 组读模式已不再接受（即使组 ID 匹配）
        self.assertFalse(key_files.permission_allowed(0o440, 0, 10001, uid=10001, gid=10001))
        self.assertFalse(key_files.permission_allowed(0o440, 10001, 10001, uid=10001, gid=10001))

    def test_rejects_loose_modes(self) -> None:
        for perm in (0o440, 0o644, 0o664, 0o640, 0o444, 0o600, 0o460, 0o404, 0o040, 0o000, 0o4000 | 0o400):
            self.assertFalse(
                key_files.permission_allowed(perm, 10001, 10001, uid=10001, gid=10001),
                msg=f"perm {perm:04o} 不应被接受",
            )


class KeyFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.secrets = Path(self._tmp.name) / "secrets"
        self.secrets.mkdir()

    def test_ensure_creates_two_32_byte_keys(self) -> None:
        paths = key_files.ensure_keys(self.secrets)
        self.assertEqual(
            set(paths),
            {"field_encryption", "media_signing"},
        )
        for path in paths.values():
            self.assertTrue(path.is_file())
            self.assertEqual(len(path.read_bytes()), key_files.KEY_LENGTH)
            self.assertEqual(
                {p.name for p in self.secrets.iterdir()},
                {key_files.FIELD_ENCRYPTION_KEY, key_files.MEDIA_SIGNING_KEY},
            )

    def test_ensure_is_idempotent_and_never_overwrites(self) -> None:
        paths = key_files.ensure_keys(self.secrets)
        before = {name: p.read_bytes() for name, p in paths.items()}

        self.assertFalse(key_files.ensure_key(paths["field_encryption"]))
        self.assertFalse(key_files.ensure_key(paths["media_signing"]))

        after = {name: p.read_bytes() for name, p in paths.items()}
        self.assertEqual(before, after)

    def test_keys_differ(self) -> None:
        paths = key_files.ensure_keys(self.secrets)
        self.assertNotEqual(
            paths["field_encryption"].read_bytes(), paths["media_signing"].read_bytes()
        )

    def test_load_requires_explicit_allow_on_non_posix(self) -> None:
        paths = key_files.ensure_keys(self.secrets)
        key_path = paths["field_encryption"]
        if os.name == "posix":
            self.skipTest("仅用于非 POSIX 主机的严格性检查")
        with self.assertRaises(key_files.KeyPermissionError):
            key_files.load_key(key_path)
        self.assertEqual(len(key_files.load_key(key_path, allow_non_posix=True)), 32)

    def test_load_rejects_wrong_length(self) -> None:
        path = self.secrets / key_files.FIELD_ENCRYPTION_KEY
        path.write_bytes(b"\x00" * 16)
        with self.assertRaises(key_files.KeyLengthError):
            key_files.load_key(path, allow_non_posix=True)

    def test_load_missing_file(self) -> None:
        with self.assertRaises(key_files.KeyMissingError):
            key_files.load_key(self.secrets / "nope.key", allow_non_posix=True)

    def test_inspect_reports_status_without_raising(self) -> None:
        paths = key_files.ensure_keys(self.secrets)
        report = key_files.inspect_key(paths["field_encryption"])
        self.assertTrue(report.exists)
        self.assertTrue(report.length_ok)
        self.assertEqual(report.permission_ok, os.name == "posix")

        missing = key_files.inspect_key(self.secrets / "missing.key")
        self.assertFalse(missing.exists)
        self.assertFalse(missing.ok)

    @unittest.skipUnless(os.name == "posix", "POSIX 权限语义")
    def test_posix_permission_enforced(self) -> None:
        path = self.secrets / key_files.MEDIA_SIGNING_KEY
        key_files.ensure_key(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
        self.assertEqual(len(key_files.load_key(path)), 32)

        os.chmod(path, 0o644)
        with self.assertRaises(key_files.KeyPermissionError):
            key_files.load_key(path)

        # 0440 组读模式不再接受（即使属组与运行组一致）
        os.chmod(path, 0o440)
        with self.assertRaises(key_files.KeyPermissionError):
            key_files.load_key(path)

        os.chmod(path, 0o400)
        self.assertEqual(len(key_files.load_key(path)), 32)

    @unittest.skipUnless(os.name == "posix", "POSIX 权限语义")
    def test_generated_file_mode_and_owner(self) -> None:
        paths = key_files.ensure_keys(self.secrets)
        for path in paths.values():
            st = path.stat()
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o400)
            self.assertEqual(st.st_uid, os.geteuid())
            self.assertFalse(st.st_mode & (stat.S_IRWXG | stat.S_IRWXO))


if __name__ == "__main__":
    unittest.main()
