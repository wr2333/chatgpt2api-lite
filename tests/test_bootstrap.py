from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app import bootstrap, db
from app.config import Paths
from app.imports.models import ImportFailure
from app.media import repository, storage
from app.media.models import MediaStorageError
from app.security import aead as aead_module
from app.security import keys as key_files
from tests.support import HAS_CRYPTOGRAPHY, bootstrap_for_tests

MAIN_SOURCE = Path(__file__).resolve().parent.parent / "app" / "main.py"


class BootstrapKeyValidationTests(unittest.TestCase):
    """ensure 之后必须按生产规则校验既有/新建密钥，失败即阻止启动。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")

    def _write_existing_key(self, name: str, data: bytes, mode: int = 0o400) -> Path:
        self.paths.secrets_dir.mkdir(parents=True, exist_ok=True)
        path = self.paths.secrets_dir / name
        path.write_bytes(data)
        os.chmod(path, mode)
        return path

    def test_new_keys_are_created_and_validated(self) -> None:
        # 本机缺 cryptography：此用例只验证目录/密钥/迁移；AES 后端探测被显式 patch。
        result = bootstrap_for_tests(self.paths)
        self.assertEqual(set(result.created_keys), {"field_encryption", "media_signing"})
        for name in (key_files.FIELD_ENCRYPTION_KEY, key_files.MEDIA_SIGNING_KEY):
            path = self.paths.secrets_dir / name
            self.assertEqual(len(path.read_bytes()), key_files.KEY_LENGTH)
        self.assertEqual(result.current_version, 12)

    def test_existing_short_field_key_blocks_startup(self) -> None:
        self._write_existing_key(key_files.FIELD_ENCRYPTION_KEY, b"\x01" * 16)
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap_for_tests(self.paths)
        # fail-fast 发生在打开数据库之前
        self.assertFalse(self.paths.db_path.exists())

    def test_existing_short_media_key_blocks_startup(self) -> None:
        self._write_existing_key(key_files.MEDIA_SIGNING_KEY, b"\x02" * 31)
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap_for_tests(self.paths)
        self.assertFalse(self.paths.db_path.exists())

    def test_existing_long_key_blocks_startup(self) -> None:
        self._write_existing_key(key_files.FIELD_ENCRYPTION_KEY, b"\x03" * 33)
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap_for_tests(self.paths)
        self.assertFalse(self.paths.db_path.exists())

    @unittest.skipIf(os.name == "posix", "仅非 POSIX 主机的默认严格性")
    def test_non_posix_default_is_rejected(self) -> None:
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.bootstrap(self.paths)
        self.assertFalse(self.paths.db_path.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX 权限语义")
    def test_existing_loose_permissions_block_startup(self) -> None:
        for mode in (0o644, 0o440, 0o600):
            with self.subTest(mode=oct(mode)):
                self._write_existing_key(key_files.FIELD_ENCRYPTION_KEY, b"\x04" * 32, mode)
                with self.assertRaises(bootstrap.BootstrapError):
                    bootstrap.bootstrap(self.paths)
                # 以当前进程 UID 为 app 运行 UID 时，0400 才能通过
                os.chmod(self.paths.secrets_dir / key_files.FIELD_ENCRYPTION_KEY, 0o400)
                bootstrap_for_tests(self.paths)

    def test_missing_aead_backend_blocks_startup_before_db(self) -> None:
        # 密钥校验已通过后，AES 后端不可用必须阻止打开数据库。
        with mock.patch(
            "app.bootstrap.field_crypto.require_aead_backend",
            side_effect=aead_module.AEADError("backend missing"),
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap.bootstrap(
                    self.paths, allow_non_posix=os.name != "posix"
                )
        self.assertIn("加密后端", str(ctx.exception))
        self.assertNotIn("backend missing", str(ctx.exception))
        self.assertFalse(self.paths.db_path.exists())

    def test_backend_probe_detects_missing_dependency(self) -> None:
        with mock.patch.object(aead_module, "AESGCM", None):
            self.assertFalse(aead_module.has_aead_backend())
            with self.assertRaises(aead_module.AEADError):
                aead_module.require_aead_backend()

    def test_backend_probe_detects_broken_backend(self) -> None:
        broken = mock.Mock()
        broken.side_effect = RuntimeError("backend broken")
        with mock.patch.object(aead_module, "AESGCM", broken):
            self.assertFalse(aead_module.has_aead_backend())

    @unittest.skipUnless(
        HAS_CRYPTOGRAPHY, "本机未安装 cryptography（禁止联网安装）"
    )
    def test_real_aead_backend_allows_bootstrap(self) -> None:
        result = bootstrap_for_tests(self.paths, check_crypto_backend=True)
        self.assertEqual(result.current_version, 12)

    def test_error_message_never_contains_key_material(self) -> None:
        marker = b"SECRET-MARKER-0123456789abcdef"
        self._write_existing_key(key_files.FIELD_ENCRYPTION_KEY, marker)
        with self.assertRaises(bootstrap.BootstrapError) as ctx:
            bootstrap_for_tests(self.paths)
        message = str(ctx.exception)
        self.assertNotIn(marker.decode(), message)
        self.assertNotIn(marker.hex(), message)

    def test_production_entrypoint_never_relaxes_permission_rule(self) -> None:
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("allow_non_posix", source)
        self.assertIn("bootstrap(resolved.paths)", source)


class BootstrapStagingPurgeTests(unittest.TestCase):
    """启动时清理一次过期导入暂存；失败 fail-fast。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")

    def _stale_file(self) -> Path:
        imports = self.paths.media_tmp_dir / "imports"
        imports.mkdir(parents=True, exist_ok=True)
        stale = imports / ("a" * 32)
        stale.write_bytes(b"fake-stale")
        stamp = time.time() - 7200
        os.utime(stale, (stamp, stamp))
        return stale

    def test_expired_staging_file_removed_at_startup(self) -> None:
        stale = self._stale_file()
        bootstrap_for_tests(self.paths)
        self.assertFalse(stale.exists())

    def test_purge_failure_blocks_startup(self) -> None:
        stale = self._stale_file()
        failure = ImportFailure("staged_io_error")
        with mock.patch(
            "app.bootstrap.LocalImportStaging.purge", side_effect=failure
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap_for_tests(self.paths)
        self.assertIn("导入暂存清理失败", str(ctx.exception))
        self.assertNotIn("staged_io_error", str(ctx.exception))
        self.assertTrue(stale.exists())


class BootstrapMediaPurgeTests(unittest.TestCase):
    """Phase 5B：迁移后 fail-closed 解析运行参数并清理一次过期媒体。"""

    EXPIRED = "1" * 32
    PERMANENT = "2" * 32
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")
        bootstrap_for_tests(self.paths)

    def _seed(
        self, image_id: str, *, expires_at: str | None, write_file: bool = True
    ) -> str:
        if write_file:
            storage.write_image(
                self.paths.media_dir, image_id=image_id, format="png", data=self.PNG
            )
        relative = f"images/{image_id}.png"
        conn = db.connect(self.paths.db_path)
        try:
            repository.insert_image(
                conn,
                image_id=image_id,
                account_id=None,
                format="png",
                size_bytes=len(self.PNG),
                sha256="a" * 64,
                path=relative,
                created_at="2020-01-01T00:00:00.000000Z",
                expires_at=expires_at,
            )
        finally:
            conn.close()
        return relative

    def _deleted_at(self, image_id: str):
        conn = db.connect(self.paths.db_path)
        try:
            row = conn.execute(
                "SELECT deleted_at FROM images WHERE id = ?", (image_id,)
            ).fetchone()
            return None if row is None else row[0]
        finally:
            conn.close()

    def test_startup_purges_only_expired_media(self) -> None:
        expired = self._seed(
            self.EXPIRED, expires_at="2020-02-01T00:00:00.000000Z"
        )
        permanent = self._seed(self.PERMANENT, expires_at=None)
        bootstrap_for_tests(self.paths)
        self.assertIsNotNone(self._deleted_at(self.EXPIRED))
        self.assertFalse((self.paths.media_dir / expired).exists())
        self.assertIsNone(self._deleted_at(self.PERMANENT))
        self.assertTrue((self.paths.media_dir / permanent).is_file())

    def test_startup_failclosed_on_invalid_saved_runtime_setting(self) -> None:
        conn = db.connect(self.paths.db_path)
        try:
            conn.execute(
                "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                ("media.retention_days", "0", "2026-01-01T00:00:00.000000Z"),
            )
        finally:
            conn.close()
        with self.assertRaises(bootstrap.BootstrapError) as ctx:
            bootstrap_for_tests(self.paths)
        message = str(ctx.exception)
        self.assertIn("运行参数解析失败", message)
        self.assertNotIn("retention", message)

    def test_startup_media_purge_failure_blocks_startup(self) -> None:
        self._seed(self.EXPIRED, expires_at="2020-02-01T00:00:00.000000Z")
        failure = MediaStorageError("disk_low")
        with mock.patch(
            "app.bootstrap.purge_expired_images", side_effect=failure
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap_for_tests(self.paths)
        self.assertIn("媒体清理失败", str(ctx.exception))
        self.assertNotIn("disk_low", str(ctx.exception))

    def test_startup_cleans_tmp_and_orphans_but_keeps_recorded(self) -> None:
        permanent = self._seed(self.PERMANENT, expires_at=None)
        images = self.paths.media_dir / "images"
        temp = images / ".tmp-0123456789abcdef"
        temp.write_bytes(b"leftover")
        orphan = images / ("9" * 32 + ".png")
        orphan.write_bytes(self.PNG)
        unknown = images / "notes.txt"
        unknown.write_bytes(b"keep")

        bootstrap_for_tests(self.paths)

        self.assertFalse(temp.exists())
        self.assertFalse(orphan.exists())
        self.assertTrue(unknown.is_file())
        self.assertTrue((self.paths.media_dir / permanent).is_file())
        self.assertIsNone(self._deleted_at(self.PERMANENT))

    def test_startup_orphan_cleanup_failure_blocks_startup(self) -> None:
        images = self.paths.media_dir / "images"
        images.mkdir(parents=True, exist_ok=True)
        temp = images / ".tmp-fedcba9876543210"
        temp.write_bytes(b"leftover")
        with mock.patch(
            "app.bootstrap.cleanup_orphan_images",
            side_effect=MediaStorageError("cleanup_failed"),
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap_for_tests(self.paths)
        message = str(ctx.exception)
        self.assertIn("媒体清理失败", message)
        self.assertNotIn("cleanup_failed", message)
        self.assertNotIn(str(images), message)
        self.assertTrue(temp.exists())

    def _token_hashes(self) -> list[str]:
        conn = db.connect(self.paths.db_path)
        try:
            rows = conn.execute(
                "SELECT token_hash FROM image_download_tokens ORDER BY token_hash"
            ).fetchall()
            return [row[0] for row in rows]
        finally:
            conn.close()

    def _seed_token(
        self,
        *,
        token_id: str,
        token_hash: str,
        created_at: str = "2020-01-01T00:00:00.000000Z",
        expires_at: str = "2030-01-01T00:00:00.000000Z",
        consumed_at: str | None = None,
    ) -> None:
        conn = db.connect(self.paths.db_path)
        try:
            conn.execute(
                "INSERT INTO image_download_tokens (id, image_id, token_hash,"
                " purpose, created_at, expires_at, consumed_at)"
                " VALUES (?, ?, ?, 'download', ?, ?, ?)",
                (
                    token_id,
                    self.PERMANENT,
                    token_hash,
                    created_at,
                    expires_at,
                    consumed_at,
                ),
            )
        finally:
            conn.close()

    def test_startup_purges_expired_and_consumed_download_tokens(self) -> None:
        self._seed(self.PERMANENT, expires_at=None)
        self._seed_token(token_id="5" * 32, token_hash="b" * 64)
        self._seed_token(
            token_id="6" * 32,
            token_hash="c" * 64,
            consumed_at="2020-01-01T00:01:00.000000Z",
        )
        self._seed_token(
            token_id="7" * 32,
            token_hash="d" * 64,
            expires_at="2020-01-01T00:05:00.000000Z",
        )
        bootstrap_for_tests(self.paths)
        self.assertEqual(self._token_hashes(), ["b" * 64])

    def test_startup_token_purge_failure_blocks_startup(self) -> None:
        with mock.patch(
            "app.bootstrap.purge_download_tokens",
            side_effect=MediaStorageError("db_failed"),
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap_for_tests(self.paths)
        message = str(ctx.exception)
        self.assertIn("下载令牌清理失败", message)
        self.assertNotIn("db_failed", message)
        self.assertNotIn("token", message.lower())

    def test_startup_media_db_failure_blocks_startup(self) -> None:
        import sqlite3

        with mock.patch(
            "app.bootstrap.cleanup_orphan_images",
            side_effect=sqlite3.OperationalError(
                "SELECT path FROM images WHERE path='/data/media/images/x.png'"
            ),
        ):
            with self.assertRaises(bootstrap.BootstrapError) as ctx:
                bootstrap_for_tests(self.paths)
        message = str(ctx.exception)
        self.assertIn("媒体清理失败", message)
        self.assertNotIn("SELECT", message)
        self.assertNotIn("/data/media", message)


if __name__ == "__main__":
    unittest.main()
