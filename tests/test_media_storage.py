"""Phase 5B 文件存储：原子写、失败清理、路径约束与磁盘水位判定。"""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from decimal import Decimal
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

    def test_fsync_failure_cleans_up_and_raises_fixed_error(self) -> None:
        with mock.patch.object(storage.os, "fsync", side_effect=OSError("boom")):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.write_image(
                    self.media_dir, image_id="3" * 32, format="png", data=PNG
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
        self.assertTrue(
            storage.disk_allows(
                100, 1000, min_free_bytes=100, min_free_ratio=Decimal("0.01")
            )
        )
        self.assertFalse(
            storage.disk_allows(
                99, 1000, min_free_bytes=100, min_free_ratio=Decimal("0.01")
            )
        )

    def test_disk_allows_ratio_threshold_is_inclusive(self) -> None:
        self.assertTrue(
            storage.disk_allows(
                100, 1000, min_free_bytes=1, min_free_ratio=Decimal("0.10")
            )
        )
        self.assertFalse(
            storage.disk_allows(
                99, 1000, min_free_bytes=1, min_free_ratio=Decimal("0.10")
            )
        )

    def test_disk_allows_rejects_invalid_arguments(self) -> None:
        for free, total, min_bytes, ratio in (
            (100, 0, 1, Decimal("0.1")),
            (100, 1000, -1, Decimal("0.1")),
            (100, 1000, 1, 0.1),
            (100, 1000, 1, Decimal("NaN")),
            (100, 1000, 1, Decimal("1.5")),
            (-1, 1000, 1, Decimal("0.1")),
            (2000, 1000, 1, Decimal("0.1")),
        ):
            with self.subTest(free=free, total=total, ratio=ratio):
                with self.assertRaises(MediaStorageError):
                    storage.disk_allows(
                        free, total, min_free_bytes=min_bytes, min_free_ratio=ratio  # type: ignore[arg-type]
                    )


def _fake_lstat(target: Path, mode: int):
    """只对 ``target`` 返回假 stat（其余路径委派真实 ``os.lstat``）。"""
    real = os.lstat

    def fake(path, *args, **kwargs):
        try:
            candidate = Path(path)
        except TypeError:
            return real(path, *args, **kwargs)
        if candidate == target:
            return SimpleNamespace(st_mode=mode, st_dev=0, st_ino=0)
        return real(path, *args, **kwargs)

    return mock.patch.object(storage.os, "lstat", fake)


class MediaReadPathSafetyTests(unittest.TestCase):
    """读取路径：lstat 拒绝符号链接/非普通文件，O_NOFOLLOW + inode 一致性。"""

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

    def test_symlinked_target_is_not_found_and_untouched(self) -> None:
        with _fake_lstat(self.target, stat.S_IFLNK | 0o777):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertEqual(self.target.read_bytes(), PNG)

    def test_symlinked_images_dir_is_not_found(self) -> None:
        with _fake_lstat(self.target.parent, stat.S_IFLNK | 0o777):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")

    def test_symlinked_media_root_is_not_found(self) -> None:
        with _fake_lstat(self.media_dir, stat.S_IFLNK | 0o777):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")

    def test_inode_mismatch_after_lstat_is_not_found(self) -> None:
        real_fstat = os.fstat

        def fake_fstat(fd):
            info = real_fstat(fd)
            return SimpleNamespace(
                st_mode=stat.S_IFREG | 0o600,
                st_dev=info.st_dev,
                st_ino=info.st_ino + 1,
            )

        with mock.patch.object(storage.os, "fstat", fake_fstat):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")

    def test_open_failure_is_not_found(self) -> None:
        with mock.patch.object(storage.os, "open", side_effect=OSError("denied")):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertNotIn("denied", str(ctx.exception))

    def test_delete_refuses_symlink_target_without_unlinking(self) -> None:
        with _fake_lstat(self.target, stat.S_IFLNK | 0o777):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.delete_image(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertTrue(self.target.is_file())

    def test_delete_refuses_non_regular_target(self) -> None:
        target = self.media_dir / "images" / f"{'d' * 32}.png"
        target.mkdir()
        self.addCleanup(target.rmdir)
        with self.assertRaises(MediaStorageError) as ctx:
            storage.delete_image(self.media_dir, f"images/{'d' * 32}.png")
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertTrue(target.is_dir())

    def test_delete_with_missing_media_root_returns_false(self) -> None:
        absent = Path(self._tmp.name) / "absent"
        self.assertFalse(storage.delete_image(absent, self.relative))

    def test_delete_with_unsafe_images_dir_is_not_found(self) -> None:
        with _fake_lstat(self.target.parent, stat.S_IFLNK | 0o777):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.delete_image(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertTrue(self.target.is_file())

    @unittest.skipUnless(os.name == "posix", "POSIX 符号链接语义")
    def test_real_symlink_target_is_not_found(self) -> None:
        outside = Path(self._tmp.name) / "outside.bin"
        outside.write_bytes(PNG)
        self.target.unlink()
        self.target.symlink_to(outside)
        with self.assertRaises(MediaStorageError) as ctx:
            storage.verify_read_target(self.media_dir, self.relative)
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertTrue(outside.is_file())


def _strict_name(index: int, ext: str = "png") -> str:
    return f"{index:032x}.{ext}"


class CleanupArtifactsTests(unittest.TestCase):
    """崩溃遗留清理：只删除严格 .tmp-* 与无 DB 记录的严格媒体文件。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.media_dir = Path(self._tmp.name) / "media"
        self.images = self.media_dir / "images"
        self.images.mkdir(parents=True)

    def _touch(self, name: str, *, data: bytes = b"x") -> Path:
        path = self.images / name
        path.write_bytes(data)
        return path

    def test_missing_images_dir_cleans_nothing(self) -> None:
        self.assertEqual(
            storage.cleanup_artifacts(
                Path(self._tmp.name) / "absent", protected_names=frozenset()
            ),
            0,
        )

    def test_removes_strict_temp_and_unrecorded_media_only(self) -> None:
        temp = self._touch(".tmp-0123456789abcdef")
        orphan = self._touch(_strict_name(1))
        orphan_jpg = self._touch(_strict_name(2, "jpg"))
        protected = self._touch(_strict_name(3))
        protected_deleted = self._touch(_strict_name(4, "webp"))
        unknown_names = (
            self._touch("notes.txt"),
            self._touch(".tmp-XYZ"),
            self._touch(".tmp-0123456789abcde"),
            self._touch(f"{'a' * 31}.png"),
            self._touch(f"{'b' * 32}.gif"),
            self._touch(f"{'c' * 32}.png.bak"),
        )
        outside = self.media_dir / "outside.txt"
        outside.write_bytes(b"keep")
        self.images.joinpath("subdir").mkdir()
        removed = storage.cleanup_artifacts(
            self.media_dir,
            protected_names=frozenset(
                {protected.name, protected_deleted.name}
            ),
        )
        self.assertEqual(removed, 3)
        for gone in (temp, orphan, orphan_jpg):
            self.assertFalse(gone.exists())
        for kept in (protected, protected_deleted, *unknown_names, outside):
            self.assertTrue(kept.exists())
        self.assertTrue(self.images.joinpath("subdir").is_dir())

    def test_symlinked_entry_is_never_removed(self) -> None:
        link = self.images / _strict_name(5)
        with mock.patch.object(
            storage.os,
            "scandir",
            return_value=_FakeScandir([_FakeEntry(link, stat.S_IFLNK | 0o777)]),
        ):
            removed = storage.cleanup_artifacts(
                self.media_dir, protected_names=frozenset()
            )
        self.assertEqual(removed, 0)

    def test_images_dir_symlink_is_cleanup_failed(self) -> None:
        with _fake_lstat(self.images, stat.S_IFLNK | 0o777):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.cleanup_artifacts(
                    self.media_dir, protected_names=frozenset()
                )
        self.assertEqual(ctx.exception.code, "cleanup_failed")
        self.assertNotIn(str(self.media_dir), str(ctx.exception))

    def test_media_root_symlink_is_cleanup_failed_without_scan(self) -> None:
        orphan = self._touch(_strict_name(7))
        with _fake_lstat(self.media_dir, stat.S_IFLNK | 0o777):
            with mock.patch.object(storage.os, "scandir") as scandir:
                with self.assertRaises(MediaStorageError) as ctx:
                    storage.cleanup_artifacts(
                        self.media_dir, protected_names=frozenset()
                    )
        self.assertEqual(ctx.exception.code, "cleanup_failed")
        scandir.assert_not_called()
        self.assertTrue(orphan.is_file())
        self.assertNotIn(str(self.media_dir), str(ctx.exception))

    def test_media_root_non_directory_is_cleanup_failed(self) -> None:
        for mode in (stat.S_IFREG | 0o600, stat.S_IFIFO | 0o600):
            with self.subTest(mode=mode):
                with _fake_lstat(self.media_dir, mode):
                    with self.assertRaises(MediaStorageError) as ctx:
                        storage.cleanup_artifacts(
                            self.media_dir, protected_names=frozenset()
                        )
                self.assertEqual(ctx.exception.code, "cleanup_failed")

    def test_media_root_lstat_failure_is_cleanup_failed(self) -> None:
        with mock.patch.object(
            storage.os, "lstat", side_effect=OSError("denied")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.cleanup_artifacts(
                    self.media_dir, protected_names=frozenset()
                )
        self.assertEqual(ctx.exception.code, "cleanup_failed")
        self.assertNotIn("denied", str(ctx.exception))

    def test_missing_media_root_cleans_nothing(self) -> None:
        self.assertEqual(
            storage.cleanup_artifacts(
                Path(self._tmp.name) / "absent", protected_names=frozenset()
            ),
            0,
        )

    def test_unlink_failure_is_fixed_error(self) -> None:
        self._touch(_strict_name(6))
        with mock.patch.object(
            storage.os, "unlink", side_effect=OSError("denied")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.cleanup_artifacts(
                    self.media_dir, protected_names=frozenset()
                )
        self.assertEqual(ctx.exception.code, "cleanup_failed")
        self.assertNotIn("denied", str(ctx.exception))

    def test_scandir_failure_is_fixed_error(self) -> None:
        with mock.patch.object(
            storage.os, "scandir", side_effect=OSError("denied")
        ):
            with self.assertRaises(MediaStorageError) as ctx:
                storage.cleanup_artifacts(
                    self.media_dir, protected_names=frozenset()
                )
        self.assertEqual(ctx.exception.code, "cleanup_failed")

    def test_invalid_media_dir_is_invalid_input(self) -> None:
        with self.assertRaises(MediaStorageError) as ctx:
            storage.cleanup_artifacts(None, protected_names=frozenset())  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "invalid_input")


class _FakeEntry:
    def __init__(self, path: Path, mode: int) -> None:
        self.path = str(path)
        self.name = path.name
        self._info = SimpleNamespace(st_mode=mode)

    def stat(self, *, follow_symlinks: bool = True):
        return self._info


class _FakeScandir:
    def __init__(self, entries) -> None:
        self._entries = entries

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, *exc_info) -> bool:
        return False


if __name__ == "__main__":
    unittest.main()
