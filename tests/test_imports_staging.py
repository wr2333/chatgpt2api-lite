"""本地暂存：随机 ID、0600、生命周期、越界/符号链接防护、无真实路径。"""

from __future__ import annotations

import asyncio
import io
import os
import re
import stat
import tempfile
import time
import unittest
from pathlib import Path

from app.imports import (
    ImportFailure,
    ImportLimits,
    LocalImportStaging,
)

OPAQUE_RE = re.compile(r"^[0-9a-f]{32}$")


def _files(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir())


class StagingLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.staging = LocalImportStaging(self.tmp)

    def test_imports_directory_is_created(self) -> None:
        self.assertTrue((self.tmp / "imports").is_dir())

    def test_stage_bytes_read_remove(self) -> None:
        payload = b'{"fake": true}'
        staged = self.staging.stage(payload)
        self.assertRegex(staged.opaque_id, OPAQUE_RE)
        self.assertEqual(staged.size, len(payload))
        self.assertTrue(self.staging.exists(staged))
        self.assertEqual(self.staging.read(staged), payload)
        self.assertTrue(self.staging.remove(staged))
        self.assertFalse(self.staging.exists(staged))
        self.assertFalse(self.staging.remove(staged))
        with self.assertRaises(ImportFailure) as ctx:
            self.staging.read(staged)
        self.assertEqual(ctx.exception.code, "staged_not_found")

    def test_stage_binary_stream_and_cancel(self) -> None:
        staged = self.staging.stage(io.BytesIO(b"streamed-fake-token"))
        self.assertEqual(self.staging.read(staged.opaque_id), b"streamed-fake-token")
        self.assertTrue(self.staging.cancel(staged))
        self.assertEqual(_files(self.tmp / "imports"), [])

    def test_empty_file_is_allowed(self) -> None:
        staged = self.staging.stage(b"")
        self.assertEqual(staged.size, 0)
        self.assertEqual(self.staging.read(staged), b"")

    @unittest.skipUnless(os.name == "posix", "POSIX 权限位断言")
    def test_file_and_directory_permissions(self) -> None:
        staged = self.staging.stage(b"fake")
        path = self.tmp / "imports" / staged.opaque_id
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(
            stat.S_IMODE((self.tmp / "imports").stat().st_mode), 0o700
        )

    def test_public_objects_do_not_expose_real_path(self) -> None:
        staged = self.staging.stage(b"fake")
        self.assertNotIn(str(self.tmp), repr(self.staging))
        self.assertNotIn(str(self.tmp), repr(staged))
        self.assertNotIn("imports", repr(staged))
        self.assertNotIn(str(self.tmp), str(self.staging))
        self.assertNotIn(str(self.tmp), repr(self.staging.stage(b"fake-2")))


class StagingLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.staging = LocalImportStaging(
            self.tmp, limits=ImportLimits(max_bytes=8)
        )

    def test_exact_limit_allowed(self) -> None:
        staged = self.staging.stage(b"12345678")
        self.assertEqual(staged.size, 8)

    def test_oversize_bytes_rejected_and_cleaned(self) -> None:
        with self.assertRaises(ImportFailure) as ctx:
            self.staging.stage(b"123456789")
        self.assertEqual(ctx.exception.code, "too_large")
        self.assertEqual(_files(self.tmp / "imports"), [])

    def test_oversize_stream_rejected_and_cleaned(self) -> None:
        with self.assertRaises(ImportFailure) as ctx:
            self.staging.stage(io.BytesIO(b"123456789"))
        self.assertEqual(ctx.exception.code, "too_large")
        self.assertEqual(_files(self.tmp / "imports"), [])

    def test_failing_stream_is_cleaned_without_leaking_text(self) -> None:
        class Boom:
            def read(self, _size: int) -> bytes:
                raise RuntimeError("SENSITIVE-READER-ERROR")

        with self.assertRaises(ImportFailure) as ctx:
            self.staging.stage(Boom())  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "staged_io_error")
        self.assertNotIn("SENSITIVE", str(ctx.exception))
        self.assertNotIn("SENSITIVE", repr(ctx.exception))
        self.assertEqual(_files(self.tmp / "imports"), [])

    def test_stream_returning_text_is_rejected(self) -> None:
        class TextReader:
            def read(self, _size: int) -> str:
                return "fake text"

        with self.assertRaises(ImportFailure) as ctx:
            self.staging.stage(TextReader())  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "staged_io_error")
        self.assertEqual(_files(self.tmp / "imports"), [])


class StagingSimplifiedTests(unittest.TestCase):
    """简化后：无总容量上限，读取不按 TTL 过期。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.staging = LocalImportStaging(
            self.tmp, limits=ImportLimits(max_bytes=8)
        )

    def test_stage_has_no_total_capacity_limit(self) -> None:
        staged = [self.staging.stage(b"12345678") for _ in range(4)]
        self.assertEqual(len(_files(self.tmp / "imports")), 4)
        for item in staged:
            self.assertEqual(self.staging.read(item), b"12345678")

    def test_stream_has_no_total_capacity_limit(self) -> None:
        self.staging.stage(io.BytesIO(b"12345678"))
        staged = self.staging.stage(io.BytesIO(b"12345678"))
        self.assertEqual(len(_files(self.tmp / "imports")), 2)
        self.assertEqual(self.staging.read(staged), b"12345678")

    def test_read_does_not_expire_by_file_age(self) -> None:
        staged = self.staging.stage(b"12345678")
        stamp = time.time() - 30 * 24 * 3600
        os.utime(self.tmp / "imports" / staged.opaque_id, (stamp, stamp))
        self.assertEqual(self.staging.read(staged), b"12345678")
        self.assertTrue(self.staging.exists(staged))


class StagingInterruptTests(unittest.TestCase):
    """中断/取消：先删半成品，再原样传播异常。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.staging = LocalImportStaging(self.tmp)

    def test_keyboard_interrupt_cleans_up_and_propagates(self) -> None:
        class Interrupting:
            def read(self, _size: int) -> bytes:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.staging.stage(Interrupting())  # type: ignore[arg-type]
        self.assertEqual(_files(self.tmp / "imports"), [])

    def test_system_exit_cleans_up_and_propagates(self) -> None:
        class Exiting:
            def read(self, _size: int) -> bytes:
                raise SystemExit(3)

        with self.assertRaises(SystemExit):
            self.staging.stage(Exiting())  # type: ignore[arg-type]
        self.assertEqual(_files(self.tmp / "imports"), [])

    def test_cancelled_error_cleans_up_and_propagates(self) -> None:
        class Cancelling:
            def read(self, _size: int) -> bytes:
                raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            self.staging.stage(Cancelling())  # type: ignore[arg-type]
        self.assertEqual(_files(self.tmp / "imports"), [])

    def test_generic_exception_is_mapped_without_leaking_text(self) -> None:
        class Boom:
            def read(self, _size: int) -> bytes:
                raise ValueError("SENSITIVE-PLAIN-VALUE")

        with self.assertRaises(ImportFailure) as ctx:
            self.staging.stage(Boom())  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "staged_io_error")
        self.assertNotIn("SENSITIVE", str(ctx.exception))
        self.assertEqual(_files(self.tmp / "imports"), [])


class StagingSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.staging = LocalImportStaging(self.tmp)

    def test_invalid_and_traversal_ids_rejected(self) -> None:
        for value in (
            "../outside",
            "..",
            "a" * 31,
            "A" * 32,
            "a" * 32 + "/x",
            "",
            123,
        ):
            with self.subTest(value=value):
                with self.assertRaises(ImportFailure) as ctx:
                    self.staging.read(value)  # type: ignore[arg-type]
                self.assertEqual(ctx.exception.code, "invalid_opaque_id")

    def test_unknown_id_is_not_found(self) -> None:
        with self.assertRaises(ImportFailure) as ctx:
            self.staging.read("0" * 32)
        self.assertEqual(ctx.exception.code, "staged_not_found")
        self.assertFalse(self.staging.remove("0" * 32))

    def test_directory_with_valid_name_is_not_followed(self) -> None:
        fake_id = "a" * 32
        os.mkdir(self.tmp / "imports" / fake_id)
        with self.assertRaises(ImportFailure) as ctx:
            self.staging.read(fake_id)
        self.assertEqual(ctx.exception.code, "staging_path_invalid")
        self.assertFalse(self.staging.remove(fake_id))
        self.assertTrue((self.tmp / "imports" / fake_id).is_dir())

    def test_purge_removes_all_staged_files(self) -> None:
        first = self.staging.stage(b"old")
        second = self.staging.stage(b"fresh")
        imports = self.tmp / "imports"
        old_time = time.time() - 30 * 24 * 3600
        os.utime(imports / first.opaque_id, (old_time, old_time))

        removed = self.staging.purge()
        self.assertEqual(removed, 2)
        self.assertFalse(self.staging.exists(first))
        self.assertFalse(self.staging.exists(second))
        self.assertEqual(_files(imports), [])

    def test_purge_ignores_unknown_names_and_never_follows_links(self) -> None:
        imports = self.tmp / "imports"
        keep = imports / "not-an-opaque-id"
        keep.write_bytes(b"keep")
        self.staging.stage(b"staged")

        removed = self.staging.purge()
        self.assertEqual(removed, 1)
        self.assertEqual(keep.read_bytes(), b"keep")

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "symlink"), "POSIX symlink 断言"
    )
    def test_symlink_outside_is_not_read_or_removed(self) -> None:
        outside = self.tmp / "outside.txt"
        outside.write_bytes(b"SENSITIVE-OUTSIDE")
        fake_id = "b" * 32
        os.symlink(outside, self.tmp / "imports" / fake_id)

        with self.assertRaises(ImportFailure) as ctx:
            self.staging.read(fake_id)
        self.assertEqual(ctx.exception.code, "staging_path_invalid")
        self.assertEqual(self.staging.purge(), 0)
        self.assertTrue((self.tmp / "imports" / fake_id).is_symlink())
        self.assertEqual(outside.read_bytes(), b"SENSITIVE-OUTSIDE")


if __name__ == "__main__":
    unittest.main()
