"""本地暂存：随机 ID、0600、生命周期、TTL、越界/符号链接防护、无真实路径。"""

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
    DEFAULT_STAGING_TTL_SECONDS,
    MAX_STAGING_TOTAL_BYTES,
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

    def test_default_ttl_and_imports_directory(self) -> None:
        self.assertEqual(
            self.staging.ttl_seconds, DEFAULT_STAGING_TTL_SECONDS
        )
        self.assertEqual(DEFAULT_STAGING_TTL_SECONDS, 3600)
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


class StagingCapacityTests(unittest.TestCase):
    """imports 暂存目录总容量（硬上限 32 MiB，只允许调小）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.staging = LocalImportStaging(
            self.tmp,
            limits=ImportLimits(max_bytes=8),
            max_total_bytes=16,
        )

    def test_default_total_cap_is_32_mib(self) -> None:
        self.assertEqual(MAX_STAGING_TOTAL_BYTES, 32 * 1024 * 1024)
        default = LocalImportStaging(self.tmp)
        self.assertEqual(default.max_total_bytes, MAX_STAGING_TOTAL_BYTES)
        self.assertIn(str(MAX_STAGING_TOTAL_BYTES), repr(default))

    def test_total_capacity_rejected_and_no_partial_left(self) -> None:
        first = self.staging.stage(b"12345678")
        self.staging.stage(b"12345678")
        with self.assertRaises(ImportFailure) as ctx:
            self.staging.stage(b"12345678")
        self.assertEqual(ctx.exception.code, "staging_full")
        self.assertEqual(len(_files(self.tmp / "imports")), 2)
        self.assertEqual(self.staging.read(first), b"12345678")

    def test_stream_total_capacity_rejected_and_partial_removed(self) -> None:
        staging = LocalImportStaging(
            self.tmp,
            limits=ImportLimits(max_bytes=16),
            max_total_bytes=16,
        )
        staging.stage(b"12345678")
        with self.assertRaises(ImportFailure) as ctx:
            staging.stage(io.BytesIO(b"123456789"))
        self.assertEqual(ctx.exception.code, "staging_full")
        self.assertEqual(len(_files(self.tmp / "imports")), 1)

    def test_expired_files_purged_before_stage_frees_capacity(self) -> None:
        old = self.staging.stage(b"12345678")
        self.staging.stage(b"12345678")
        stamp = time.time() - self.staging.ttl_seconds - 10
        os.utime(self.tmp / "imports" / old.opaque_id, (stamp, stamp))
        fresh = self.staging.stage(b"12345678")
        self.assertFalse(self.staging.exists(old))
        self.assertTrue(self.staging.exists(fresh))
        self.assertEqual(len(_files(self.tmp / "imports")), 2)

    def test_total_cap_cannot_be_raised(self) -> None:
        for value in (0, MAX_STAGING_TOTAL_BYTES + 1, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    LocalImportStaging(self.tmp, max_total_bytes=value)  # type: ignore[arg-type]

    def test_read_after_ttl_deletes_and_reports_not_found(self) -> None:
        staged = self.staging.stage(b"12345678")
        stamp = time.time() - self.staging.ttl_seconds - 10
        os.utime(self.tmp / "imports" / staged.opaque_id, (stamp, stamp))
        with self.assertRaises(ImportFailure) as ctx:
            self.staging.read(staged)
        self.assertEqual(ctx.exception.code, "staged_not_found")
        self.assertEqual(_files(self.tmp / "imports"), [])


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

    def test_ttl_purge_only_old_files(self) -> None:
        old = self.staging.stage(b"old")
        fresh = self.staging.stage(b"fresh")
        imports = self.tmp / "imports"
        old_time = time.time() - self.staging.ttl_seconds - 10
        os.utime(imports / old.opaque_id, (old_time, old_time))

        removed = self.staging.purge()
        self.assertEqual(removed, 1)
        self.assertFalse(self.staging.exists(old))
        self.assertTrue(self.staging.exists(fresh))

    def test_purge_ignores_unknown_names_and_never_follows_links(self) -> None:
        imports = self.tmp / "imports"
        keep = imports / "not-an-opaque-id"
        keep.write_bytes(b"keep")
        old_time = time.time() - self.staging.ttl_seconds - 10
        os.utime(keep, (old_time, old_time))

        removed = self.staging.purge()
        self.assertEqual(removed, 0)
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

    def test_purge_accepts_explicit_now(self) -> None:
        staged = self.staging.stage(b"fake")
        imports = self.tmp / "imports"
        base = 10_000.0
        os.utime(imports / staged.opaque_id, (base, base))
        self.assertEqual(self.staging.purge(now=base + 10), 0)
        self.assertEqual(self.staging.purge(now=base + 3601), 1)
        self.assertFalse(self.staging.exists(staged))

    def test_invalid_ttl_rejected(self) -> None:
        for value in (0, 3601, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    LocalImportStaging(self.tmp, ttl_seconds=value)


if __name__ == "__main__":
    unittest.main()
