"""Phase 5B 媒体服务：存储/软删除/清理/水位/签名 URL（fake-only，无真实 adapter）。

测试直接构造 PNG/JPEG/WebP 字节并调用 service，不属生产假图运行时输出；
不访问网络、真实凭据目录或真实上游。
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app import db, migrate
from app.config import Paths
from app.images import signing
from app.media import repository, storage
from app.media.admin import ImageState
from app.media.downloads import (
    DOWNLOAD_TOKEN_LABEL,
    DownloadTokenService,
    download_content_url,
)
from app.media.models import MediaStorageError, StoredImage, format_utc
from app.media.service import MediaService
from app.runtime_settings.models import RuntimeSettingsError

GiB = 1024**3
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
WEBP = b"RIFF" + b"\x10\x00\x00\x00" + b"WEBP" + b"\x00" * 16
KEY = b"\x01" * 32
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class FakeDigestCipher:
    """测试用假密码器：确定性摘要；不保存任何明文。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.value_override: str | None = None

    def sealed_digest(self, value: str, label: str) -> str:
        self.calls.append((label, value))
        if self.value_override is not None:
            return self.value_override
        return hashlib.sha256((label + "\x00" + value).encode("utf-8")).hexdigest()


def _iso(moment: datetime) -> str:
    return format_utc(moment)


class MediaServiceTestBase(unittest.TestCase):
    result_max_bytes = 1024

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")
        self.paths.db_dir.mkdir(parents=True, exist_ok=True)
        self.conn = db.connect(self.paths.db_path)
        self.addCleanup(self.conn.close)
        migrate.run_migrations(self.conn)
        patcher = mock.patch(
            "app.media.storage.shutil.disk_usage",
            return_value=SimpleNamespace(free=50 * GiB, total=100 * GiB, used=50 * GiB),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def service(self, **overrides: object) -> MediaService:
        kwargs: dict[str, object] = {
            "media_dir": self.paths.media_dir,
            "result_max_bytes": self.result_max_bytes,
            "base_url": "https://api.example.test",
            "signing_key": KEY,
        }
        kwargs.update(overrides)
        return MediaService(self.conn, **kwargs)  # type: ignore[arg-type]

    def image_files(self) -> list[Path]:
        root = self.paths.media_dir / "images"
        return sorted(p for p in root.iterdir() if p.is_file()) if root.is_dir() else []

    def seed(
        self,
        image_id: str,
        *,
        fmt: str = "png",
        data: bytes = PNG,
        created_at: datetime = NOW - timedelta(days=10),
        expires_at: datetime | None = NOW + timedelta(days=20),
        deleted_at: str | None = None,
        account_id: str | None = None,
        write_file: bool = True,
    ) -> StoredImage:
        relative = f"images/{image_id}.text".replace(".text", "." + {"png": "png", "jpeg": "jpg", "webp": "webp"}[fmt])
        if write_file:
            storage.write_image(
                self.paths.media_dir, image_id=image_id, format=fmt, data=data
            )
        repository.insert_image(
            self.conn,
            image_id=image_id,
            account_id=account_id,
            format=fmt,
            size_bytes=len(data),
            sha256="a" * 64,
            path=relative,
            created_at=_iso(created_at),
            expires_at=None if expires_at is None else _iso(expires_at),
        )
        if deleted_at is not None:
            self.conn.execute(
                "UPDATE images SET deleted_at = ? WHERE id = ?", (deleted_at, image_id)
            )
        return repository.get_image(self.conn, image_id)  # type: ignore[return-value]

    def set_setting(self, key: str, value_json: str) -> None:
        self.conn.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
            (key, value_json, _iso(NOW)),
        )


class StoreResultTests(MediaServiceTestBase):
    def test_store_writes_file_and_row_with_retention_default(self) -> None:
        image = self.service().store_result(PNG, now=NOW)
        self.assertIsInstance(image, StoredImage)
        self.assertEqual(image.format, "png")
        self.assertEqual(image.bytes, len(PNG))
        self.assertEqual(image.account_id, None)
        self.assertEqual(image.created_at, "2026-01-01T00:00:00.000000Z")
        self.assertEqual(image.expires_at, "2026-01-31T00:00:00.000000Z")
        self.assertEqual(image.path, f"images/{image.id}.png")
        target = self.paths.media_dir / image.path
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), PNG)
        stored = repository.get_image(self.conn, image.id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.sha256, image.sha256)
        self.assertEqual(stored.bytes, len(PNG))
        if os.name == "posix":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_store_accepts_all_three_magic_formats(self) -> None:
        service = self.service()
        for data, fmt, ext in (
            (JPEG, "jpeg", "jpg"),
            (WEBP, "webp", "webp"),
            (PNG, "png", "png"),
        ):
            with self.subTest(fmt=fmt):
                image = service.store_result(data, format=fmt, now=NOW)
                self.assertEqual(image.format, fmt)
                self.assertTrue(image.path.endswith(f".{ext}"))

    def test_declared_format_must_match_magic(self) -> None:
        with self.assertRaises(MediaStorageError) as ctx:
            self.service().store_result(JPEG, format="png", now=NOW)
        self.assertEqual(ctx.exception.code, "invalid_format")
        self.assertEqual(self.image_files(), [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0)

    def test_unknown_payload_is_rejected_without_writes(self) -> None:
        with self.assertRaises(MediaStorageError) as ctx:
            self.service().store_result(b"GIF89a-not-supported", now=NOW)
        self.assertEqual(ctx.exception.code, "invalid_format")
        self.assertEqual(self.image_files(), [])

    def test_result_size_limit_is_enforced(self) -> None:
        service = self.service(result_max_bytes=len(PNG))
        with self.assertRaises(MediaStorageError) as ctx:
            service.store_result(PNG + b"x", now=NOW)
        self.assertEqual(ctx.exception.code, "too_large")
        self.assertEqual(self.image_files(), [])

    def test_account_id_must_be_local_hex_and_fk_is_applied(self) -> None:
        account_id = "2" * 32
        with self.assertRaises(MediaStorageError):
            self.service().store_result(PNG, account_id="not-a-local-id", now=NOW)
        self.assertEqual(self.image_files(), [])
        self.conn.execute(
            "INSERT INTO accounts (id, source_type, status) VALUES (?, 'cpa', 'active')",
            (account_id,),
        )
        image = self.service().store_result(PNG, account_id=account_id, now=NOW)
        self.assertEqual(image.account_id, account_id)
        self.conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        stored = repository.get_image(self.conn, image.id)
        self.assertIsNotNone(stored)
        self.assertIsNone(stored.account_id)

    def test_db_failure_removes_written_file(self) -> None:
        with mock.patch.object(
            repository, "insert_image", side_effect=sqlite3.OperationalError("disk I/O")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().store_result(PNG, now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        self.assertEqual(self.image_files(), [])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0
        )

    def test_runtime_retention_days_is_applied(self) -> None:
        self.set_setting("media.retention_days", "7")
        image = self.service().store_result(PNG, now=NOW)
        self.assertEqual(image.expires_at, "2026-01-08T00:00:00.000000Z")

    def test_invalid_saved_runtime_setting_fails_closed(self) -> None:
        self.set_setting("media.retention_days", "0")
        with self.assertRaises(RuntimeSettingsError):
            self.service().store_result(PNG, now=NOW)
        self.assertEqual(self.image_files(), [])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0
        )

    def test_store_runs_cleanup_before_disk_check(self) -> None:
        expired = self.seed("3" * 32, created_at=NOW - timedelta(days=40),
                            expires_at=NOW - timedelta(days=1))
        permanent = self.seed("4" * 32, expires_at=None)
        future = self.seed("5" * 32, expires_at=NOW + timedelta(days=5))
        self.service().store_result(PNG, now=NOW)
        self.assertIsNotNone(repository.get_image(self.conn, expired.id))
        self.assertIsNotNone(
            self.conn.execute(
                "SELECT deleted_at FROM images WHERE id = ?", (expired.id,)
            ).fetchone()[0]
        )
        self.assertFalse((self.paths.media_dir / expired.path).exists())
        for image in (permanent, future):
            self.assertTrue((self.paths.media_dir / image.path).is_file())
            self.assertIsNone(repository.get_image(self.conn, image.id).deleted_at)


class PurgeAndDeleteTests(MediaServiceTestBase):
    def test_purge_only_soft_deletes_expired_active_images(self) -> None:
        expired = self.seed(
            "1" * 32,
            created_at=NOW - timedelta(days=40),
            expires_at=NOW - timedelta(days=1),
        )
        permanent = self.seed("2" * 32, expires_at=None)
        future = self.seed("3" * 32, expires_at=NOW + timedelta(days=5))
        already_deleted = self.seed(
            "4" * 32,
            created_at=NOW - timedelta(days=40),
            expires_at=NOW - timedelta(days=2),
            deleted_at="2026-01-01T00:00:00.000000Z",
            write_file=False,
        )
        self.assertEqual(self.service().purge_expired(now=NOW), 1)
        self.assertFalse((self.paths.media_dir / expired.path).exists())
        self.assertIsNotNone(repository.get_image(self.conn, expired.id).deleted_at)
        for image in (permanent, future):
            self.assertTrue((self.paths.media_dir / image.path).is_file())
            self.assertIsNone(repository.get_image(self.conn, image.id).deleted_at)
        # 已软删除行不会被二次处理
        self.assertEqual(self.service().purge_expired(now=NOW), 0)

    def test_purge_soft_deletes_even_when_file_is_missing(self) -> None:
        expired = self.seed(
            "5" * 32,
            created_at=NOW - timedelta(days=40),
            expires_at=NOW - timedelta(days=1),
            write_file=False,
        )
        self.assertEqual(self.service().purge_expired(now=NOW), 1)
        stored = repository.get_image(self.conn, expired.id)
        self.assertIsNotNone(stored.deleted_at)

    def test_delete_result_removes_file_then_soft_deletes(self) -> None:
        image = self.seed("6" * 32)
        service = self.service()
        self.assertTrue(service.delete_result(image.id, now=NOW))
        self.assertFalse((self.paths.media_dir / image.path).exists())
        stored = repository.get_image(self.conn, image.id)
        self.assertEqual(stored.deleted_at, "2026-01-01T00:00:00.000000Z")
        self.assertFalse(service.delete_result(image.id, now=NOW))

    def test_delete_result_tolerates_missing_file(self) -> None:
        image = self.seed("7" * 32, write_file=False)
        self.assertTrue(self.service().delete_result(image.id, now=NOW))
        self.assertIsNotNone(repository.get_image(self.conn, image.id).deleted_at)

    def test_delete_unknown_or_invalid_id(self) -> None:
        service = self.service()
        self.assertFalse(service.delete_result("8" * 32, now=NOW))
        with self.assertRaises(MediaStorageError):
            service.delete_result("../bad", now=NOW)


class DiskAdmissionTests(MediaServiceTestBase):
    def test_disk_low_rejects_and_never_deletes_protected_images(self) -> None:
        permanent = self.seed("1" * 32, expires_at=None)
        future = self.seed("2" * 32, expires_at=NOW + timedelta(days=5))
        self.set_setting("media.min_free_bytes", str(1024**4))
        with mock.patch(
            "app.media.storage.shutil.disk_usage",
            return_value=SimpleNamespace(free=2 * GiB, total=100 * GiB, used=98 * GiB),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().store_result(PNG, now=NOW)
        self.assertEqual(ctx.exception.code, "disk_low")
        for image in (permanent, future):
            self.assertTrue((self.paths.media_dir / image.path).is_file())
            stored = repository.get_image(self.conn, image.id)
            self.assertIsNotNone(stored)
            self.assertIsNone(stored.deleted_at)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM images").fetchone()[0], 2
        )

    def test_ratio_boundary_is_strictly_less_than(self) -> None:
        # 默认阈值：1 GiB 或 10%。free = 10% 整 → 允许；少 1 字节 → 拒绝。
        with mock.patch(
            "app.media.storage.shutil.disk_usage",
            return_value=SimpleNamespace(free=10 * GiB, total=100 * GiB, used=90 * GiB),
        ):
            self.service().store_result(PNG, now=NOW)
        with mock.patch(
            "app.media.storage.shutil.disk_usage",
            return_value=SimpleNamespace(
                free=10 * GiB - 1, total=100 * GiB, used=90 * GiB
            ),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().store_result(PNG, now=NOW)
        self.assertEqual(ctx.exception.code, "disk_low")

    def test_disk_usage_error_is_fixed_and_writes_nothing(self) -> None:
        with mock.patch(
            "app.media.storage.shutil.disk_usage", side_effect=OSError("stat failed")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().store_result(PNG, now=NOW)
        self.assertEqual(ctx.exception.code, "disk_usage_failed")
        self.assertEqual(self.image_files(), [])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0
        )


class SignedUrlTests(MediaServiceTestBase):
    def test_default_ttl_and_base_url_come_from_settings_not_host(self) -> None:
        image_id = "9" * 32
        url = self.service().build_signed_url(image_id, now=NOW)
        self.assertTrue(
            url.startswith(f"https://api.example.test/media/images/{image_id}?exp=")
        )
        self.assertIn("&sig=", url)
        relative = url[len("https://api.example.test"):]
        self.assertEqual(signing.verify_media_path(KEY, relative, now=int(NOW.timestamp())), image_id)
        _, exp, _ = signing.parse_media_path(relative)
        self.assertEqual(exp - int(NOW.timestamp()), 600)

    def test_runtime_ttl_is_used(self) -> None:
        self.set_setting("media.url_ttl_seconds", "60")
        url = self.service().build_signed_url("a" * 32, now=NOW)
        relative = url[len("https://api.example.test"):]
        _, exp, _ = signing.parse_media_path(relative)
        self.assertEqual(exp - int(NOW.timestamp()), 60)

    def test_explicit_ttl_must_not_exceed_3600(self) -> None:
        service = self.service()
        url = service.build_signed_url("b" * 32, now=NOW, ttl_seconds=3600)
        relative = url[len("https://api.example.test"):]
        _, exp, _ = signing.parse_media_path(relative)
        self.assertEqual(exp - int(NOW.timestamp()), 3600)
        for ttl in (0, -1, 3601, True, "60"):
            with self.subTest(ttl=ttl):
                with self.assertRaises(MediaStorageError):
                    service.build_signed_url("b" * 32, now=NOW, ttl_seconds=ttl)  # type: ignore[arg-type]

    def test_invalid_id_or_base_url_is_fixed_error(self) -> None:
        with self.assertRaises(MediaStorageError):
            self.service().build_signed_url("../x", now=NOW)
        with self.assertRaises(MediaStorageError):
            self.service(base_url="http://insecure.test").build_signed_url(
                "c" * 32, now=NOW
            )


class OpenActiveImageTests(MediaServiceTestBase):
    def test_active_image_returns_record_and_safe_path(self) -> None:
        image = self.seed("1" * 32, expires_at=NOW + timedelta(days=1))
        record, target = self.service().open_active_image(image.id, now=NOW)
        self.assertEqual(record.id, image.id)
        self.assertEqual(record.mime_type, "image/png")
        self.assertEqual(target, self.paths.media_dir / image.path)
        self.assertTrue(target.is_file())

    def test_permanent_image_is_always_active(self) -> None:
        image = self.seed("2" * 32, expires_at=None)
        record, _ = self.service().open_active_image(image.id, now=NOW)
        self.assertEqual(record.id, image.id)

    def test_expired_deleted_or_missing_is_not_found(self) -> None:
        service = self.service()
        expired = self.seed(
            "3" * 32,
            created_at=NOW - timedelta(days=40),
            expires_at=NOW - timedelta(days=1),
        )
        deleted = self.seed(
            "4" * 32, deleted_at="2026-01-01T00:00:00.000000Z"
        )
        missing_file = self.seed("5" * 32, write_file=False)
        for image_id in (expired.id, deleted.id, missing_file.id, "6" * 32):
            with self.subTest(image_id=image_id):
                with self.assertRaises(MediaStorageError) as ctx:
                    service.open_active_image(image_id, now=NOW)
                self.assertEqual(ctx.exception.code, "not_found")

    def test_format_extension_mismatch_is_rejected_by_schema(self) -> None:
        """路径 CHECK 与 id/format 逐字节绑定：扩展名失配的行写不进库。"""
        image_id = "7" * 32
        with self.assertRaises(sqlite3.IntegrityError):
            repository.insert_image(
                self.conn,
                image_id=image_id,
                account_id=None,
                format="jpeg",  # 与 .png 扩展名不一致
                size_bytes=len(PNG),
                sha256="a" * 64,
                path=f"images/{image_id}.png",
                created_at=_iso(NOW),
                expires_at=_iso(NOW + timedelta(days=1)),
            )

    def test_format_extension_mismatch_is_not_found(self) -> None:
        """服务层防御：即使拿到扩展名失配的记录也固定 not_found。"""
        image_id = "7" * 32
        mismatched = StoredImage(
            id=image_id,
            account_id=None,
            format="png",
            bytes=len(PNG),
            sha256="a" * 64,
            path=f"images/{image_id}.jpg",
            created_at=_iso(NOW - timedelta(days=1)),
            expires_at=_iso(NOW + timedelta(days=1)),
            deleted_at=None,
        )
        with mock.patch(
            "app.media.service.repository.get_active_image",
            return_value=mismatched,
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().open_active_image(image_id, now=NOW)
        self.assertEqual(ctx.exception.code, "not_found")

    def test_non_regular_file_is_not_found(self) -> None:
        image = self.seed("8" * 32)
        target = self.paths.media_dir / image.path
        target.unlink()
        target.mkdir()
        with self.assertRaises(MediaStorageError) as ctx:
            self.service().open_active_image(image.id, now=NOW)
        self.assertEqual(ctx.exception.code, "not_found")


class ClockRollbackTests(MediaServiceTestBase):
    """系统时钟回拨：软删除时间不早于 created_at，且不泄露裸 SQLite 异常。"""

    EARLY = NOW - timedelta(days=365)

    def test_delete_result_clamps_deleted_at_to_created_at(self) -> None:
        image = self.seed("c" * 32, created_at=NOW, expires_at=NOW + timedelta(days=5))
        self.assertTrue(self.service().delete_result(image.id, now=self.EARLY))
        stored = repository.get_image(self.conn, image.id)
        self.assertIsNotNone(stored.deleted_at)
        self.assertGreaterEqual(stored.deleted_at, stored.created_at)  # type: ignore[arg-type]
        self.assertEqual(stored.deleted_at, stored.created_at)

    def test_purge_with_rolled_back_clock_is_safe_noop(self) -> None:
        expired = self.seed(
            "d" * 32,
            created_at=NOW - timedelta(days=40),
            expires_at=NOW - timedelta(days=1),
        )
        self.assertEqual(self.service().purge_expired(now=self.EARLY), 0)
        stored = repository.get_image(self.conn, expired.id)
        self.assertIsNone(stored.deleted_at)
        self.assertTrue((self.paths.media_dir / expired.path).is_file())


class DeletePurgeDbErrorTests(MediaServiceTestBase):
    """delete_result/purge 的 SQLite 异常固定 ``db_failed``，不泄露 SQL/路径/记录。"""

    LEAK = "SELECT path FROM images WHERE path='/data/media/images/deadbeef.png'"

    def _assert_fixed_db_failed(self, ctx) -> None:
        exc = ctx.exception
        self.assertEqual(exc.code, "db_failed")
        message = str(exc)
        self.assertEqual(message, "db_failed")
        for leaked in ("SELECT", "images", "/data/media", "deadbeef", "FROM"):
            self.assertNotIn(leaked, message)
            self.assertNotIn(leaked, repr(exc))

    def test_delete_result_get_image_failure(self) -> None:
        image = self.seed("e" * 32)
        with mock.patch.object(
            repository, "get_image", side_effect=sqlite3.OperationalError(self.LEAK)
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().delete_result(image.id, now=NOW)
        self._assert_fixed_db_failed(ctx)
        self.assertTrue((self.paths.media_dir / image.path).is_file())

    def test_delete_result_mark_deleted_failure(self) -> None:
        image = self.seed("f" * 32)
        with mock.patch.object(
            repository,
            "mark_deleted",
            side_effect=sqlite3.DatabaseError(self.LEAK),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().delete_result(image.id, now=NOW)
        self._assert_fixed_db_failed(ctx)
        stored = repository.get_image(self.conn, image.id)
        self.assertIsNone(stored.deleted_at)

    def test_purge_list_expired_failure(self) -> None:
        with mock.patch.object(
            repository,
            "list_expired",
            side_effect=sqlite3.OperationalError(self.LEAK),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().purge_expired(now=NOW)
        self._assert_fixed_db_failed(ctx)

    def test_purge_mark_deleted_failure(self) -> None:
        self.seed(
            "1" * 31 + "a",
            created_at=NOW - timedelta(days=40),
            expires_at=NOW - timedelta(days=1),
        )
        with mock.patch.object(
            repository,
            "mark_deleted",
            side_effect=sqlite3.OperationalError(self.LEAK),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().purge_expired(now=NOW)
        self._assert_fixed_db_failed(ctx)


class OrphanCleanupTests(MediaServiceTestBase):
    """崩溃遗留：只清 ``.tmp-*`` 与无 DB 记录的严格媒体文件。"""

    def _images(self) -> Path:
        return self.paths.media_dir / "images"

    def _touch(self, name: str, *, data: bytes = PNG) -> Path:
        path = self._images() / name
        path.write_bytes(data)
        return path

    def test_store_removes_tmp_and_orphans_and_keeps_recorded(self) -> None:
        active = self.seed("1" * 32, expires_at=NOW + timedelta(days=5))
        permanent = self.seed("2" * 32, expires_at=None)
        soft_deleted = self.seed(
            "3" * 32,
            expires_at=NOW + timedelta(days=5),
            deleted_at=_iso(NOW - timedelta(days=1)),
        )
        temp = self._touch(".tmp-0123456789abcdef", data=b"leftover")
        orphan = self._touch(f"{'e' * 32}.png")
        unknown = [
            self._touch("notes.txt", data=b"keep"),
            self._touch(".tmp-nope", data=b"keep"),
            self._touch(f"{'a' * 31}.png"),
            self._touch(f"{'b' * 32}.gif"),
        ]
        outside = self.paths.media_dir / "outside.txt"
        outside.write_bytes(b"keep")

        self.service().store_result(PNG, now=NOW)

        self.assertFalse(temp.exists())
        self.assertFalse(orphan.exists())
        for kept in unknown:
            self.assertTrue(kept.exists())
        self.assertTrue(outside.is_file())
        for image in (active, permanent, soft_deleted):
            self.assertTrue((self.paths.media_dir / image.path).is_file())
        # 受保护行不变：永久/未到期/软删除记录仍在库内
        self.assertIsNone(repository.get_image(self.conn, active.id).deleted_at)
        self.assertIsNone(repository.get_image(self.conn, permanent.id).deleted_at)
        self.assertIsNotNone(
            repository.get_image(self.conn, soft_deleted.id).deleted_at
        )

    def test_cleanup_runs_after_purge_and_before_disk_check(self) -> None:
        expired = self.seed(
            "4" * 32,
            created_at=NOW - timedelta(days=40),
            expires_at=NOW - timedelta(days=1),
        )
        temp = self._touch(".tmp-aaaaaaaaaaaaaaaa", data=b"leftover")
        self.set_setting("media.min_free_bytes", str(1024**4))
        with mock.patch(
            "app.media.storage.shutil.disk_usage",
            return_value=SimpleNamespace(free=2 * GiB, total=100 * GiB, used=98 * GiB),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().store_result(PNG, now=NOW)
        self.assertEqual(ctx.exception.code, "disk_low")
        self.assertFalse(temp.exists())
        self.assertFalse((self.paths.media_dir / expired.path).exists())
        self.assertIsNotNone(repository.get_image(self.conn, expired.id).deleted_at)

    def test_cleanup_db_failure_is_fixed(self) -> None:
        with mock.patch.object(
            repository,
            "list_image_paths",
            side_effect=sqlite3.OperationalError(
                "SELECT path FROM images WHERE path='/data/media/images/x.png'"
            ),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().store_result(PNG, now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        self.assertEqual(str(ctx.exception), "db_failed")
        self.assertEqual(self.image_files(), [])

    def test_cleanup_file_failure_is_fixed(self) -> None:
        with mock.patch.object(
            storage,
            "cleanup_artifacts",
            side_effect=MediaStorageError("cleanup_failed"),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().store_result(PNG, now=NOW)
        self.assertEqual(ctx.exception.code, "cleanup_failed")
        self.assertEqual(self.image_files(), [])

    def test_cleanup_with_unsafe_media_root_is_fixed_error(self) -> None:
        with mock.patch.object(
            storage.os, "lstat", side_effect=OSError("denied")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().cleanup_orphans()
        self.assertEqual(ctx.exception.code, "cleanup_failed")
        self.assertNotIn(str(self.paths.media_dir), str(ctx.exception))

    def test_cleanup_does_not_scan_outside_images_dir(self) -> None:
        # media 根下的严格形态文件名不在 images/ 内，必须保留。
        outside_strict = self.paths.media_dir / f"{'f' * 32}.png"
        self.paths.media_dir.mkdir(parents=True, exist_ok=True)
        outside_strict.write_bytes(PNG)
        self.service().cleanup_orphans()
        self.assertTrue(outside_strict.is_file())


class OpenActiveImageSafetyTests(MediaServiceTestBase):
    """读取路径不安全/缺失与数据库异常均固定错误，不泄露路径。"""

    def test_unsafe_storage_path_maps_to_not_found(self) -> None:
        image = self.seed("5" * 32, expires_at=NOW + timedelta(days=1))
        for code in ("cleanup_failed", "delete_failed", "invalid_input"):
            with self.subTest(code=code):
                with mock.patch.object(
                    storage,
                    "verify_read_target",
                    side_effect=MediaStorageError(code),
                ):
                    with self.assertRaises(MediaStorageError) as ctx:
                        self.service().open_active_image(image.id, now=NOW)
                self.assertEqual(ctx.exception.code, "not_found")
                self.assertNotIn(str(self.paths.media_dir), str(ctx.exception))

    def test_db_failure_maps_to_fixed_code(self) -> None:
        with mock.patch.object(
            repository,
            "get_active_image",
            side_effect=sqlite3.OperationalError("boom /data/media/images/x.png"),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().open_active_image("6" * 32, now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        self.assertEqual(str(ctx.exception), "db_failed")


class DownloadTokenServiceTests(MediaServiceTestBase):
    """一次性下载令牌：只存摘要、绑定、300 秒、单次消费与固定错误。"""

    def setUp(self) -> None:
        super().setUp()
        self.cipher = FakeDigestCipher()
        self.image = self.seed("a" * 32, expires_at=NOW + timedelta(days=1))

    def tokens(self) -> DownloadTokenService:
        return DownloadTokenService(self.conn, self.cipher)

    def token_rows(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT id, image_id, token_hash, purpose, created_at, expires_at,"
            " consumed_at FROM image_download_tokens ORDER BY id"
        ).fetchall()

    def test_issue_stores_only_digest_with_300s_expiry(self) -> None:
        raw = self.tokens().issue(self.image.id, now=NOW)
        self.assertRegex(raw, r"\A[A-Za-z0-9_-]{32,128}\Z")
        rows = self.token_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row[1], self.image.id)
        self.assertEqual(row[3], "download")
        self.assertEqual(row[4], "2026-01-01T00:00:00.000000Z")
        self.assertEqual(row[5], "2026-01-01T00:05:00.000000Z")
        self.assertIsNone(row[6])
        self.assertNotEqual(row[2], raw)
        self.assertEqual(row[2], self.cipher.sealed_digest(raw, DOWNLOAD_TOKEN_LABEL))
        self.assertNotIn(raw, str(row))
        self.assertNotIn("a" * 32, repr(self.tokens()))

    def test_issue_rejects_missing_expired_deleted_or_invalid(self) -> None:
        expired = self.seed(
            "b" * 32,
            created_at=NOW - timedelta(days=10),
            expires_at=NOW - timedelta(days=1),
        )
        deleted = self.seed(
            "c" * 32, deleted_at="2026-01-05T00:00:00.000000Z"
        )
        for image_id, expected in (
            ("d" * 32, "not_found"),
            (expired.id, "not_found"),
            (deleted.id, "not_found"),
            ("NOT-HEX", "invalid_input"),
        ):
            with self.subTest(image_id=image_id):
                with self.assertRaises(MediaStorageError) as ctx:
                    self.tokens().issue(image_id, now=NOW)
                self.assertEqual(ctx.exception.code, expected)
        self.assertEqual(self.token_rows(), [])

    def test_consume_is_single_use_and_bound_to_image(self) -> None:
        service = self.tokens()
        raw = service.issue(self.image.id, now=NOW)
        other = self.seed("e" * 32, expires_at=NOW + timedelta(days=1))
        self.assertFalse(service.consume(raw, other.id, now=NOW))
        self.assertTrue(service.consume(raw, self.image.id, now=NOW))
        self.assertFalse(service.consume(raw, self.image.id, now=NOW))
        row = self.token_rows()[0]
        self.assertIsNotNone(row[6])

    def test_consume_rejects_expired_bad_or_malformed(self) -> None:
        service = self.tokens()
        raw = service.issue(self.image.id, now=NOW)
        self.assertFalse(
            service.consume(raw, self.image.id, now=NOW + timedelta(seconds=301))
        )
        self.assertFalse(service.consume("short", self.image.id, now=NOW))
        self.assertFalse(service.consume(raw, "NOT-HEX", now=NOW))
        self.assertFalse(service.consume(None, self.image.id, now=NOW))

    def test_consume_clamps_clock_rollback(self) -> None:
        raw = self.tokens().issue(self.image.id, now=NOW)
        self.assertTrue(
            self.tokens().consume(
                raw, self.image.id, now=NOW - timedelta(days=1)
            )
        )
        row = self.token_rows()[0]
        self.assertGreaterEqual(row[6], row[4])

    def test_purge_removes_consumed_and_expired_only(self) -> None:
        service = self.tokens()
        first = service.issue(self.image.id, now=NOW)
        service.issue(self.image.id, now=NOW)
        service.issue(self.image.id, now=NOW)
        self.assertTrue(service.consume(first, self.image.id, now=NOW))
        remaining_before = len(self.token_rows())
        purged = service.purge(now=NOW + timedelta(seconds=1))
        self.assertEqual(purged, remaining_before - 2)
        self.assertEqual(len(self.token_rows()), 2)
        purged_all = service.purge(now=NOW + timedelta(seconds=400))
        self.assertEqual(purged_all, 2)
        self.assertEqual(self.token_rows(), [])

    def test_collision_retry_is_fixed(self) -> None:
        with mock.patch.object(
            repository,
            "insert_download_token",
            side_effect=sqlite3.IntegrityError("UNIQUE token_hash"),
        ) as patched:
            with self.assertRaises(MediaStorageError) as ctx:
                self.tokens().issue(self.image.id, now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        self.assertEqual(patched.call_count, 3)
        self.assertNotIn("UNIQUE", str(ctx.exception))

    def test_sqlite_errors_are_fixed_codes(self) -> None:
        raw = self.tokens().issue(self.image.id, now=NOW)
        with mock.patch.object(
            repository, "consume_download_token", side_effect=sqlite3.OperationalError("x")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.tokens().consume(raw, self.image.id, now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        with mock.patch.object(
            repository, "purge_download_tokens", side_effect=sqlite3.OperationalError("x")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.tokens().purge(now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        with mock.patch.object(
            repository, "get_active_image", side_effect=sqlite3.OperationalError("x")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.tokens().issue("f" * 32, now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")

    def test_invalid_cipher_output_is_rejected(self) -> None:
        self.cipher.value_override = "zz"
        with self.assertRaises(MediaStorageError) as ctx:
            self.tokens().issue(self.image.id, now=NOW)
        self.assertEqual(ctx.exception.code, "invalid_input")
        self.assertEqual(self.token_rows(), [])
        self.assertFalse(self.tokens().consume("a" * 43, self.image.id, now=NOW))

    def test_content_url_has_single_download_query(self) -> None:
        raw = self.tokens().issue(self.image.id, now=NOW)
        url = download_content_url(self.image.id, raw)
        self.assertEqual(
            url, f"/admin/images/{self.image.id}/content?download={raw}"
        )
        for bad in ("a b", "a+b", "a/b", "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(MediaStorageError):
                    download_content_url(self.image.id, bad)


class AdminImageListingTests(MediaServiceTestBase):
    """管理面列表：默认 active、状态/格式筛选、固定 25/页、仅安全字段。"""

    def setUp(self) -> None:
        super().setUp()
        self.active = self.seed(
            "a" * 32, fmt="png", expires_at=NOW + timedelta(days=10)
        )
        self.permanent = self.seed("b" * 32, fmt="jpeg", data=JPEG, expires_at=None)
        self.expired = self.seed(
            "c" * 32,
            fmt="webp",
            data=WEBP,
            created_at=NOW - timedelta(days=10),
            expires_at=NOW - timedelta(days=1),
        )
        self.deleted = self.seed(
            "d" * 32, deleted_at="2026-01-05T00:00:00.000000Z"
        )

    def test_default_lists_only_active_and_exposes_safe_fields(self) -> None:
        page = self.service().list_images(now=NOW)
        self.assertEqual(
            {item.id for item in page.items}, {self.active.id, self.permanent.id}
        )
        self.assertEqual(page.page_size, 25)
        self.assertEqual(page.total, 2)
        for item in page.items:
            self.assertIs(item.state, ImageState.ACTIVE)
            self.assertEqual(
                set(item.__slots__),
                {
                    "id",
                    "format",
                    "bytes",
                    "created_at",
                    "expires_at",
                    "deleted_at",
                    "state",
                    "tags",
                },
            )
            self.assertNotIn(item.id, repr(item))

    def test_state_filters_select_exactly_one_bucket(self) -> None:
        service = self.service()
        expired = service.list_images(state="expired", now=NOW)
        self.assertEqual([item.id for item in expired.items], [self.expired.id])
        deleted = service.list_images(state="deleted", now=NOW)
        self.assertEqual([item.id for item in deleted.items], [self.deleted.id])
        deleted_item = deleted.items[0]
        self.assertIs(deleted_item.state, ImageState.DELETED)
        active = service.list_images(state=ImageState.ACTIVE, now=NOW)
        self.assertEqual(len(active.items), 2)
        for bad in ("", "all", "ACTIVE", "active "):
            with self.subTest(state=bad):
                with self.assertRaises(MediaStorageError) as ctx:
                    service.list_images(state=bad, now=NOW)
                self.assertEqual(ctx.exception.code, "invalid_input")

    def test_format_filter_and_invalid_format(self) -> None:
        service = self.service()
        page = service.list_images(format="jpeg", now=NOW)
        self.assertEqual([item.id for item in page.items], [self.permanent.id])
        self.assertEqual(
            [item.id for item in service.list_images(format="png", now=NOW).items],
            [self.active.id],
        )
        with self.assertRaises(MediaStorageError) as ctx:
            service.list_images(format="gif", now=NOW)
        self.assertEqual(ctx.exception.code, "invalid_format")

    def test_invalid_or_out_of_range_page_is_fixed(self) -> None:
        service = self.service()
        for page in (0, -1, "1", True, 1.5):
            with self.subTest(page=page):
                with self.assertRaises(MediaStorageError) as ctx:
                    service.list_images(page=page, now=NOW)  # type: ignore[arg-type]
                self.assertEqual(ctx.exception.code, "invalid_input")
        with self.assertRaises(MediaStorageError):
            service.list_images(page=2, now=NOW)

    def test_pagination_uses_fixed_page_size(self) -> None:
        for index in range(30):
            image_id = f"{0x1000 + index:032x}"
            self.seed(image_id, expires_at=NOW + timedelta(days=10))
        service = self.service()
        first = service.list_images(page=1, now=NOW)
        second = service.list_images(page=2, now=NOW)
        self.assertEqual(first.total, 32)
        self.assertEqual(first.total_pages, 2)
        self.assertEqual(len(first.items), 25)
        self.assertEqual(len(second.items), 7)
        self.assertTrue(first.has_next)
        self.assertFalse(first.has_previous)
        self.assertTrue(second.has_previous)
        self.assertFalse(second.has_next)

    def test_summary_is_safe_and_missing_is_none(self) -> None:
        service = self.service()
        item = service.image_summary(self.active.id, now=NOW)
        self.assertEqual(item.masked_id, "aaaaaa...aaaaaa")
        self.assertIsNone(service.image_summary("f" * 32, now=NOW))
        self.assertIs(
            service.image_summary(self.deleted.id, now=NOW).state,
            ImageState.DELETED,
        )
        with self.assertRaises(MediaStorageError) as ctx:
            service.image_summary("nope", now=NOW)
        self.assertEqual(ctx.exception.code, "invalid_input")


class BatchDeleteTests(MediaServiceTestBase):
    """批量软删除：全部预校验、固定上限/唯一、单事务标记、失败回滚。"""

    def setUp(self) -> None:
        super().setUp()
        self.first = self.seed("a" * 32, expires_at=NOW + timedelta(days=1))
        self.second = self.seed(
            "b" * 32, fmt="jpeg", data=JPEG, expires_at=None
        )
        self.deleted = self.seed(
            "c" * 32, deleted_at="2026-01-05T00:00:00.000000Z"
        )

    def file(self, image: StoredImage) -> Path:
        return self.paths.media_dir / image.path

    def deleted_at(self, image_id: str) -> str | None:
        record = repository.get_image(self.conn, image_id)
        return None if record is None else record.deleted_at

    def test_batch_removes_files_then_marks_in_one_transaction(self) -> None:
        ids = (self.first.id, self.second.id)
        self.assertEqual(self.service().batch_delete_results(ids, now=NOW), 2)
        for image in (self.first, self.second):
            self.assertFalse(self.file(image).exists())
            self.assertEqual(
                self.deleted_at(image.id), "2026-01-01T00:00:00.000000Z"
            )

    def test_missing_id_aborts_before_any_file_or_mark(self) -> None:
        with self.assertRaises(MediaStorageError) as ctx:
            self.service().batch_delete_results(
                (self.first.id, "f" * 32), now=NOW
            )
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertTrue(self.file(self.first).exists())
        self.assertIsNone(self.deleted_at(self.first.id))

    def test_already_deleted_id_aborts(self) -> None:
        with self.assertRaises(MediaStorageError) as ctx:
            self.service().batch_delete_results(
                (self.first.id, self.deleted.id), now=NOW
            )
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertTrue(self.file(self.first).exists())
        self.assertIsNone(self.deleted_at(self.first.id))

    def test_invalid_selection_is_fixed_and_writes_nothing(self) -> None:
        cases = (
            (),
            (self.first.id, self.first.id),
            (self.first.id, "bad"),
            (self.first.id, self.first.id.upper()),
            tuple(f"{index:032x}" for index in range(101)),
        )
        for ids in cases:
            with self.subTest(count=len(ids)):
                with self.assertRaises(MediaStorageError) as ctx:
                    self.service().batch_delete_results(ids, now=NOW)
                self.assertEqual(ctx.exception.code, "invalid_input")
        self.assertTrue(self.file(self.first).exists())
        self.assertIsNone(self.deleted_at(self.first.id))

    def test_file_failure_fails_closed_without_marks(self) -> None:
        with mock.patch.object(
            storage,
            "delete_image",
            side_effect=MediaStorageError("delete_failed"),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().batch_delete_results(
                    (self.first.id, self.second.id), now=NOW
                )
        self.assertEqual(ctx.exception.code, "delete_failed")
        self.assertIsNone(self.deleted_at(self.first.id))
        self.assertIsNone(self.deleted_at(self.second.id))

    def test_sqlite_failures_are_fixed(self) -> None:
        with mock.patch.object(
            repository, "get_images", side_effect=sqlite3.OperationalError("x")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().batch_delete_results((self.first.id,), now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        with mock.patch.object(
            repository,
            "mark_deleted",
            side_effect=sqlite3.OperationalError("x"),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                self.service().batch_delete_results((self.first.id,), now=NOW)
        self.assertEqual(ctx.exception.code, "db_failed")
        self.assertIsNone(self.deleted_at(self.first.id))

    def test_image_summaries_prevalidate_without_deleting(self) -> None:
        service = self.service()
        items = service.image_summaries([self.first.id, self.second.id], now=NOW)
        self.assertEqual([item.id for item in items], [self.first.id, self.second.id])
        for ids, expected in (
            ((self.first.id, "f" * 32), "not_found"),
            ((self.deleted.id,), "not_found"),
            ((), "invalid_input"),
            ((self.first.id, self.first.id), "invalid_input"),
        ):
            with self.subTest(ids=ids):
                with self.assertRaises(MediaStorageError) as ctx:
                    service.image_summaries(ids, now=NOW)
                self.assertEqual(ctx.exception.code, expected)


class AdminSoftDeleteTests(MediaServiceTestBase):
    """管理员显式删除：永久/已过期图片也可软删除（文件立即删除）。"""

    def test_explicit_delete_removes_permanent_and_expired_images(self) -> None:
        permanent = self.seed("a" * 32, expires_at=None)
        expired = self.seed(
            "b" * 32,
            created_at=NOW - timedelta(days=10),
            expires_at=NOW - timedelta(days=1),
        )
        service = self.service()
        self.assertTrue(service.delete_result(permanent.id, now=NOW))
        self.assertTrue(service.delete_result(expired.id, now=NOW))
        for image in (permanent, expired):
            self.assertFalse((self.paths.media_dir / image.path).exists())
            record = repository.get_image(self.conn, image.id)
            self.assertIsNotNone(record.deleted_at)
        self.assertFalse(service.delete_result(permanent.id, now=NOW))
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0], 0
        )


if __name__ == "__main__":
    unittest.main()
