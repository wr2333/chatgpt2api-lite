"""Phase 5B 文件存储：原子写、失败清理、路径约束与磁盘水位判定。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.media import storage
from app.media.models import MediaStorageError

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8


class MediaStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.media_dir = Path(self._tmp.name) / "media"

    def _files(self) -> list[Path]:
        root = self.media_dir / "images"
        if not root.is_dir():
            return []
        return sorted(p for p in root.iterdir() if p.is_file())

    def test_write_creates_image_file_and_returns_relative_path(self) -> None:
        image_id = "1" * 32
        relative = storage.write_image(
            self.media_dir, image_id=image_id, format="png", data=PNG
        )
        self.assertEqual(relative, f"images/{image_id}.png")
        target = self.media_dir / relative
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), PNG)
        if os.name == "posix":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(
                (self.media_dir / "images").stat().st_mode & 0o777, 0o750
            )

    def test_invalid_id_or_format_writes_nothing(self) -> None:
        for image_id, fmt in (
            ("../escape", "png"),
            ("1" * 32, "gif"),
            ("1" * 32, "PNG"),
        ):
            with self.subTest(image_id=image_id, fmt=fmt):
                with self.assertRaises(MediaStorageError):
                    storage.write_image(
                        self.media_dir, image_id=image_id, format=fmt, data=PNG
                    )
        self.assertEqual(self._files(), [])

    def test_replace_failure_cleans_up_and_raises_fixed_error(self) -> None:
        with mock.patch.object(
            storage.os, "replace",
            side_effect=OSError("no space"),
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.write_image(
                    self.media_dir, image_id="2" * 32, format="png", data=PNG
                )
        self.assertEqual(ctx.exception.code, "write_failed")
        self.assertEqual(self._files(), [])

    def test_open_failure_raises_fixed_error_without_temp_file(self) -> None:
        with mock.patch.object(storage.os, "open", side_effect=OSError("denied")):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.write_image(
                    self.media_dir, image_id="4" * 32, format="png", data=PNG
                )
        self.assertEqual(ctx.exception.code, "write_failed")
        self.assertEqual(self._files(), [])

    def test_write_image_does_not_fsync(self) -> None:
        with mock.patch.object(storage.os, "fsync") as fsync:
            storage.write_image(
                self.media_dir, image_id="3" * 32, format="png", data=PNG
            )
        fsync.assert_not_called()
        self.assertEqual(
            [p.name for p in self._files()], [f"{'3' * 32}.png"]
        )

    def test_delete_missing_returns_false_and_existing_true(self) -> None:
        image_id = "5" * 32
        relative = storage.write_image(
            self.media_dir, image_id=image_id, format="png", data=PNG
        )
        self.assertTrue(storage.delete_image(self.media_dir, relative))
        self.assertFalse(storage.delete_image(self.media_dir, relative))
        self.assertEqual(self._files(), [])

    def test_delete_rejects_unsafe_relative_paths(self) -> None:
        for value in (
            "../x.png",
            "/etc/passwd",
            "images/../../etc/passwd",
            "images/" + "6" * 32 + ".gif",
            "images/" + "6" * 32 + ".png\n",
            None,
        ):
            with self.subTest(value=value):
                with self.assertRaises(MediaStorageError):
                    storage.delete_image(self.media_dir, value)

    def test_resolve_rejects_paths_outside_images_dir(self) -> None:
        good = f"images/{'7' * 32}.png"
        resolved = storage.resolve_image_path(self.media_dir, good)
        self.assertEqual(resolved.parent, self.media_dir / "images")
        for value in (
            f"images/../{'7' * 32}.png",
            f"{'7' * 32}.png",
            f"other/{'7' * 32}.png",
            f"images/{'7' * 32}.png/extra",
        ):
            with self.subTest(value=value):
                with self.assertRaises(MediaStorageError):
                    storage.resolve_image_path(self.media_dir, value)

    @unittest.skipUnless(os.name == "posix", "POSIX 符号链接语义")
    def test_symlink_media_root_is_rejected(self) -> None:
        real = Path(self._tmp.name) / "real"
        real.mkdir()
        link = Path(self._tmp.name) / "link"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(MediaStorageError):
            storage.prepare_root(link)

    def test_thumbnail_uses_unique_temp_and_writes_full_payload(self) -> None:
        payload = b"thumbnail-payload" * 1000
        seen: list[str] = []
        real_replace = storage.os.replace

        def inspect_replace(source, target):
            seen.append(Path(source).name)
            return real_replace(source, target)

        with mock.patch.object(storage.secrets, "token_hex", side_effect=("a" * 16, "b" * 16)):
            with mock.patch.object(storage.os, "replace", side_effect=inspect_replace):
                with mock.patch.object(storage.os, "fsync", wraps=storage.os.fsync) as fsync:
                    target = storage.write_thumbnail(self.media_dir, "9" * 32, payload)
                    storage.write_thumbnail(self.media_dir, "8" * 32, payload)
        self.assertEqual(fsync.call_count, 2)
        self.assertFalse(hasattr(storage.os, "write_partial"))
        self.assertEqual(target.read_bytes(), payload)
        self.assertEqual(seen, [".tmp-" + "a" * 16, ".tmp-" + "b" * 16])
        self.assertNotEqual(*seen)

    def test_disk_usage_snapshot_returns_ints(self) -> None:
        usage = SimpleNamespace(free=123, total=456, used=333)
        with mock.patch.object(storage.shutil, "disk_usage", return_value=usage):
            self.assertEqual(storage.disk_usage_snapshot(self.media_dir), (123, 456))

    def test_disk_usage_failure_is_fixed_error(self) -> None:
        with mock.patch.object(
            storage.shutil, "disk_usage", side_effect=OSError("stat failed")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.disk_usage_snapshot(self.media_dir)
        self.assertEqual(ctx.exception.code, "disk_usage_failed")

    def test_disk_usage_implausible_values_are_fixed_error(self) -> None:
        for usage in (
            SimpleNamespace(free=-1, total=100),
            SimpleNamespace(free=0, total=0),
            SimpleNamespace(free=200, total=100),
        ):
            with self.subTest(usage=usage):
                with mock.patch.object(
                    storage.shutil, "disk_usage", return_value=usage
                ):
                    with self.assertRaises(MediaStorageError) as ctx:
                        storage.disk_usage_snapshot(self.media_dir)
                self.assertEqual(ctx.exception.code, "disk_usage_failed")

    def test_disk_allows_byte_threshold_is_inclusive(self) -> None:
        self.assertTrue(storage.disk_allows(100, 1000, min_free_bytes=100))
        self.assertFalse(storage.disk_allows(99, 1000, min_free_bytes=100))

    def test_disk_allows_rejects_invalid_arguments(self) -> None:
        for free, total, min_bytes in (
            (100, 0, 1),
            (100, 1000, -1),
            (100, 1000, True),
            (100, 1000, "1"),
            (-1, 1000, 1),
            (2000, 1000, 1),
        ):
            with self.subTest(free=free, total=total, min_bytes=min_bytes):
                with self.assertRaises(MediaStorageError):
                    storage.disk_allows(free, total, min_free_bytes=min_bytes)  # type: ignore[arg-type]

    def test_disk_allows_no_longer_accepts_ratio(self) -> None:
        with self.assertRaises(TypeError):
            storage.disk_allows(  # type: ignore[call-arg]
                100, 1000, min_free_bytes=1, min_free_ratio=0.1
            )


class MediaReadPathSafetyTests(unittest.TestCase):
    """读取路径：只校验固定相对路径与文件存在。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.media_dir = Path(self._tmp.name) / "media"
        self.image_id = "a" * 32
        self.relative = storage.write_image(
            self.media_dir, image_id=self.image_id, format="png", data=PNG
        )
        self.target = self.media_dir / self.relative

    def test_regular_file_is_returned(self) -> None:
        resolved = storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(resolved, self.target)
        self.assertEqual(resolved.read_bytes(), PNG)

    @unittest.skipUnless(os.name == "posix", "POSIX 符号链接语义")
    def test_read_rejects_symlink_target(self) -> None:
        outside = Path(self._tmp.name) / "outside.png"
        outside.write_bytes(PNG)
        self.target.unlink()
        self.target.symlink_to(outside)
        with self.assertRaises(MediaStorageError) as ctx:
            storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")

    def test_descriptor_open_reads_verified_regular_file(self) -> None:
        fd = storage.open_read_target(self.media_dir, self.relative)
        try:
            self.assertEqual(os.read(fd, len(PNG)), PNG)
        finally:
            os.close(fd)

    def test_missing_or_non_regular_target_is_not_found(self) -> None:
        image_id = "b" * 32
        relative = f"images/{image_id}.png"
        with self.assertRaises(MediaStorageError) as ctx:
            storage.verify_read_target(self.media_dir, relative)
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertNotIn(str(self.media_dir), str(ctx.exception))
        self.assertNotIn(image_id, str(ctx.exception))
        directory_target = self.media_dir / "images" / f"{'c' * 32}.png"
        directory_target.mkdir()
        self.addCleanup(directory_target.rmdir)
        with self.assertRaises(MediaStorageError) as ctx:
            storage.verify_read_target(
                self.media_dir, f"images/{'c' * 32}.png"
            )
        self.assertEqual(ctx.exception.code, "not_found")

    def test_unsafe_relative_path_is_rejected_without_path_leak(self) -> None:
        for value in ("../etc/passwd", "images/x.png", None, 123):
            with self.subTest(value=value):
                with self.assertRaises(MediaStorageError) as ctx:
                    storage.verify_read_target(self.media_dir, value)
                self.assertNotIn(str(self.media_dir), str(ctx.exception))

    def test_delete_non_regular_target_is_fixed_error(self) -> None:
        target = self.media_dir / "images" / f"{'d' * 32}.png"
        target.mkdir()
        self.addCleanup(target.rmdir)
        with self.assertRaises(MediaStorageError) as ctx:
            storage.delete_image(self.media_dir, f"images/{'d' * 32}.png")
        self.assertEqual(ctx.exception.code, "delete_failed")
        self.assertTrue(target.is_dir())

    def test_delete_with_missing_media_root_returns_false(self) -> None:
        absent = Path(self._tmp.name) / "absent"
        self.assertFalse(storage.delete_image(absent, self.relative))


if __name__ == "__main__":
    unittest.main()
