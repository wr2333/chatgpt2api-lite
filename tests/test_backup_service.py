"""备份/恢复服务：创建、校验、篡改检测、恢复确认、回滚与失败保护。

全部使用临时目录内的 fake 数据（无网络、无凭据、不读取仓库 ``accountFile/``）。
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import db, migrate
from app.backup import layout, service
from app.backup.models import (
    BackupError,
    DB_SNAPSHOT_PATH,
    Manifest,
    manifest_to_bytes,
    parse_manifest,
)
from app.config import Paths

PNG_A = "a" * 32 + ".png"
PNG_B = "b" * 32 + ".png"


class BackupServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.under(Path(self._tmp.name) / "data")
        for directory in self.paths.required_dirs():
            directory.mkdir(parents=True, exist_ok=True)
        conn = db.connect(self.paths.db_path)
        try:
            migrate.run_migrations(conn)
        finally:
            conn.close()
        self._set_marker("v1")
        self._write_media(PNG_A, b"PNG-A")

    # -- helpers ---------------------------------------------------------
    def _set_marker(self, value: str) -> None:
        conn = db.connect(self.paths.db_path)
        try:
            conn.execute(
                "INSERT INTO settings (key, value_json) VALUES ('marker', ?)"
                " ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (json.dumps(value),),
            )
        finally:
            conn.close()

    def _marker(self, db_path: Path | None = None) -> str:
        conn = db.connect(db_path or self.paths.db_path, read_only=True)
        try:
            row = conn.execute(
                "SELECT value_json FROM settings WHERE key='marker'"
            ).fetchone()
        finally:
            conn.close()
        return None if row is None else json.loads(row[0])

    def _write_media(self, name: str, data: bytes) -> Path:
        directory = self.paths.media_dir / "images"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_bytes(data)
        return path

    def _media_bytes(self, name: str) -> bytes:
        return (self.paths.media_dir / "images" / name).read_bytes()

    def _files(self, snapshot: Path) -> set[str]:
        return {
            path.relative_to(snapshot).as_posix()
            for path in snapshot.rglob("*")
            if path.is_file()
        }

    def _symlink(self, target: Path, link: Path, *, directory: bool = False) -> None:
        try:
            os.symlink(target, link, target_is_directory=directory)
        except (OSError, NotImplementedError):  # pragma: no cover - 权限受限主机
            self.skipTest("当前主机不支持创建符号链接")

    def _rewrite_manifest(self, snapshot: Path, payload: dict) -> None:
        (snapshot / "manifest.json").write_bytes(
            json.dumps(payload, sort_keys=True).encode("utf-8")
        )

    def _manifest_payload(self, snapshot: Path) -> dict:
        return json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))

    def _refresh_database_entry(self, snapshot: Path) -> None:
        payload = self._manifest_payload(snapshot)
        digest, size = layout.sha256_file(snapshot / DB_SNAPSHOT_PATH)
        payload["database"]["size"] = size
        payload["database"]["sha256"] = digest
        self._rewrite_manifest(snapshot, payload)

    def _assert_code(self, code: str, func, *args, **kwargs) -> None:
        with self.assertRaises(BackupError) as ctx:
            func(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    # -- create / verify -------------------------------------------------
    def test_create_snapshot_layout_and_manifest(self) -> None:
        info = service.create_snapshot(self.paths)
        self.assertEqual(info.path.parent, self.paths.backup_dir)
        self.assertEqual(info.media_count, 1)
        self.assertEqual(info.schema_version, migrate.latest_version())
        self.assertEqual(
            self._files(info.path),
            {"manifest.json", DB_SNAPSHOT_PATH, f"media/images/{PNG_A}"},
        )
        manifest = parse_manifest((info.path / "manifest.json").read_bytes())
        self.assertEqual(manifest.media_count, 1)
        self.assertEqual(manifest.media[0].path, f"media/images/{PNG_A}")
        digest, size = layout.sha256_file(info.path / DB_SNAPSHOT_PATH)
        self.assertEqual(manifest.database.sha256, digest)
        self.assertEqual(manifest.database.size, size)
        self.assertEqual(service.verify_snapshot(self.paths, info.name).name, info.name)

    def test_snapshot_database_has_no_wal_side_files(self) -> None:
        info = service.create_snapshot(self.paths)
        names = {path.name for path in (info.path / "db").iterdir()}
        self.assertEqual(names, {"app.sqlite3"})

    def test_create_excludes_media_tmp_and_secrets(self) -> None:
        secret = b"top-secret-value"
        (self.paths.media_tmp_dir / "staged.bin").write_bytes(b"tmp-media")
        self.paths.secrets_dir.joinpath("field-encryption.key").write_bytes(secret)
        self.paths.admin_initial_password_path.write_bytes(secret)
        self.paths.config_dir.joinpath("app.env").write_bytes(secret)
        self.paths.data_dir.joinpath(".env").write_bytes(secret)
        info = service.create_snapshot(self.paths)
        files = self._files(info.path)
        self.assertEqual(
            files, {"manifest.json", DB_SNAPSHOT_PATH, f"media/images/{PNG_A}"}
        )
        for relative in files:
            self.assertNotIn(secret, (info.path / relative).read_bytes())
        self.assertEqual(service.verify_snapshot(self.paths, info.name).media_count, 1)

    def test_create_without_media_dir_is_valid(self) -> None:
        import shutil

        shutil.rmtree(self.paths.media_dir)
        info = service.create_snapshot(self.paths)
        self.assertEqual(info.media_count, 0)
        self.assertTrue((info.path / "media").is_dir())
        self.assertEqual(service.verify_snapshot(self.paths, info.name).media_count, 0)

    def test_create_requires_current_schema(self) -> None:
        conn = db.connect(self.paths.db_path)
        try:
            conn.execute(
                "DELETE FROM schema_migrations WHERE version=?",
                (migrate.latest_version(),),
            )
        finally:
            conn.close()
        self._assert_code(
            "database_schema_mismatch", service.create_snapshot, self.paths
        )

    def test_create_requires_existing_database(self) -> None:
        self.paths.db_path.unlink()
        self._assert_code("database_missing", service.create_snapshot, self.paths)

    def test_snapshot_files_use_minimal_permissions(self) -> None:
        info = service.create_snapshot(self.paths)
        if os.name != "posix":  # pragma: no cover - Windows 无 POSIX 权限位
            self.skipTest("POSIX 权限位仅在该平台可验证")
        self.assertEqual(stat.S_IMODE(info.path.stat().st_mode), 0o700)
        for path in info.path.rglob("*"):
            if path.is_file():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            else:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_verify_detects_media_tampering(self) -> None:
        info = service.create_snapshot(self.paths)
        target = info.path / "media" / "images" / PNG_A
        target.write_bytes(b"PNG-CHANGED")
        self._assert_code(
            "snapshot_tampered", service.verify_snapshot, self.paths, info.name
        )

    def test_verify_detects_database_tampering(self) -> None:
        info = service.create_snapshot(self.paths)
        target = info.path / DB_SNAPSHOT_PATH
        target.write_bytes(target.read_bytes() + b"\x00")
        self._assert_code(
            "snapshot_tampered", service.verify_snapshot, self.paths, info.name
        )

    def test_verify_detects_extra_and_missing_media(self) -> None:
        info = service.create_snapshot(self.paths)
        extra = info.path / "media" / "images" / PNG_B
        extra.write_bytes(b"EXTRA")
        self._assert_code(
            "snapshot_tampered", service.verify_snapshot, self.paths, info.name
        )
        extra.unlink()
        (info.path / "media" / "images" / PNG_A).unlink()
        self._assert_code(
            "snapshot_tampered", service.verify_snapshot, self.paths, info.name
        )

    def test_verify_detects_unknown_manifest_field(self) -> None:
        info = service.create_snapshot(self.paths)
        payload = self._manifest_payload(info.path)
        payload["unexpected"] = "x"
        self._rewrite_manifest(info.path, payload)
        self._assert_code(
            "manifest_invalid", service.verify_snapshot, self.paths, info.name
        )

    def test_verify_detects_schema_mismatch(self) -> None:
        info = service.create_snapshot(self.paths)
        payload = self._manifest_payload(info.path)
        payload["schema_version"] = payload["schema_version"] - 1
        self._rewrite_manifest(info.path, payload)
        self._assert_code(
            "schema_mismatch", service.verify_snapshot, self.paths, info.name
        )

    def test_verify_detects_database_schema_drift(self) -> None:
        info = service.create_snapshot(self.paths)
        conn = db.connect(info.path / DB_SNAPSHOT_PATH)
        try:
            conn.execute(
                "DELETE FROM schema_migrations WHERE version=?",
                (migrate.latest_version(),),
            )
        finally:
            conn.close()
        self._refresh_database_entry(info.path)
        self._assert_code(
            "schema_mismatch", service.verify_snapshot, self.paths, info.name
        )

    def test_verify_rejects_traversal_and_absolute_names(self) -> None:
        info = service.create_snapshot(self.paths)
        for name in (
            f"../{info.path.name}",
            str(info.path),
            f"{info.path.name}/../{info.path.name}",
        ):
            with self.subTest(name=name):
                self._assert_code(
                    "invalid_snapshot_name", service.verify_snapshot, self.paths, name
                )

    def test_verify_reports_missing_snapshot_for_well_formed_name(self) -> None:
        self._assert_code(
            "snapshot_missing",
            service.verify_snapshot,
            self.paths,
            "snapshot-20260101T000000Z-0123abcd",
        )

    def test_verify_rejects_symlinked_snapshot_directory(self) -> None:
        info = service.create_snapshot(self.paths)
        link = self.paths.backup_dir / "snapshot-20260101T000000Z-0123abcd"
        self._symlink(info.path, link, directory=True)
        self._assert_code(
            "snapshot_invalid", service.verify_snapshot, self.paths, link.name
        )

    def test_create_rejects_symlinked_media_file(self) -> None:
        target = self.paths.media_dir / "images" / PNG_B
        self._symlink(self.paths.media_dir / "images" / PNG_A, target)
        self._assert_code(
            "media_layout_invalid", service.create_snapshot, self.paths
        )

    def test_create_rejects_symlinked_media_root(self) -> None:
        real = Path(self._tmp.name) / "media-real"
        self.paths.media_dir.rename(real)
        self._symlink(real, self.paths.media_dir, directory=True)
        self._assert_code(
            "media_layout_invalid", service.create_snapshot, self.paths
        )

    def test_symlink_mode_is_rejected_without_os_symlink_support(self) -> None:
        """用合成 stat 覆盖符号链接分支（本机无创建链接权限时仍然可测）。"""

        class _Entry:
            def __init__(self, name: str, path: Path, mode: int) -> None:
                self.name = name
                self.path = str(path)
                self._mode = mode

            def stat(self, follow_symlinks: bool = False) -> os.stat_result:
                return os.stat_result((self._mode, 0, 0, 1, 0, 0, 0, 0, 0, 0))

        images = self.paths.media_dir / "images"
        real_scandir = os.scandir

        def fake_scandir(directory):
            if Path(directory) == images:
                return iter([_Entry(PNG_A, images / PNG_A, stat.S_IFLNK | 0o777)])
            return real_scandir(directory)

        with mock.patch.object(layout.os, "scandir", fake_scandir):
            self._assert_code(
                "media_layout_invalid", service.create_snapshot, self.paths
            )

    def test_snapshot_directory_symlink_mode_rejected_synthetically(self) -> None:
        info = service.create_snapshot(self.paths)
        real_lstat = os.lstat

        def fake_lstat(path):
            if Path(path) == info.path:
                return os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            return real_lstat(path)

        with mock.patch.object(layout.os, "lstat", fake_lstat):
            self._assert_code(
                "snapshot_invalid",
                service.verify_snapshot,
                self.paths,
                info.name,
            )

    # -- restore ---------------------------------------------------------
    def test_restore_requires_confirmation(self) -> None:
        info = service.create_snapshot(self.paths)
        self._assert_code(
            "confirmation_required",
            service.restore_snapshot,
            self.paths,
            info.name,
        )
        self.assertEqual(self._marker(), "v1")

    def test_restore_roundtrip_creates_rollback_snapshot(self) -> None:
        info = service.create_snapshot(self.paths)
        self._set_marker("v2")
        self._write_media(PNG_A, b"PNG-A-CHANGED")
        self._write_media(PNG_B, b"PNG-B-EXTRA")
        result = service.restore_snapshot(self.paths, info.name, confirm=True)
        self.assertEqual(result.snapshot.name, info.name)
        self.assertEqual(self._marker(), "v1")
        self.assertEqual(self._media_bytes(PNG_A), b"PNG-A")
        self.assertFalse(
            (self.paths.media_dir / "images" / PNG_B).exists(),
            "恢复后不应保留快照之外的严格媒体文件",
        )
        rollback = service.verify_snapshot(self.paths, result.rollback.name)
        self.assertEqual(rollback.path.parent, self.paths.backup_dir)
        self.assertEqual(
            self._marker(result.rollback.path / DB_SNAPSHOT_PATH), "v2"
        )
        self.assertEqual(
            (result.rollback.path / "media" / "images" / PNG_A).read_bytes(),
            b"PNG-A-CHANGED",
        )
        self.assertEqual(
            (result.rollback.path / "media" / "images" / PNG_B).read_bytes(),
            b"PNG-B-EXTRA",
        )

    def test_restore_verification_failure_leaves_data_untouched(self) -> None:
        info = service.create_snapshot(self.paths)
        self._set_marker("v2")
        self._write_media(PNG_A, b"PNG-A-LIVE")
        (info.path / "media" / "images" / PNG_A).write_bytes(b"PNG-A-TAMPERED")
        self._assert_code(
            "snapshot_tampered",
            service.restore_snapshot,
            self.paths,
            info.name,
            confirm=True,
        )
        self.assertEqual(self._marker(), "v2")
        self.assertEqual(self._media_bytes(PNG_A), b"PNG-A-LIVE")
        names = {path.name for path in self.paths.backup_dir.iterdir()}
        self.assertEqual(names, {info.name})

    def test_restore_midway_failure_rolls_back(self) -> None:
        info = service.create_snapshot(self.paths)
        self._set_marker("v2")
        self._write_media(PNG_A, b"PNG-A-LIVE")
        self._write_media(PNG_B, b"PNG-B-LIVE")
        original = layout.atomic_place
        calls = {"count": 0}

        def flaky(source: Path, target: Path) -> None:
            calls["count"] += 1
            if calls["count"] == 1:
                raise BackupError("write_failed")
            original(source, target)

        with mock.patch.object(layout, "atomic_place", flaky):
            self._assert_code(
                "restore_failed_rolled_back",
                service.restore_snapshot,
                self.paths,
                info.name,
                confirm=True,
            )
        self.assertGreater(calls["count"], 0)
        self.assertEqual(self._marker(), "v2")
        self.assertEqual(self._media_bytes(PNG_A), b"PNG-A-LIVE")
        self.assertEqual(self._media_bytes(PNG_B), b"PNG-B-LIVE")
        # 本次恢复的暂存目录必须清理，回滚快照必须保留。
        leftovers = [
            path.name
            for path in self.paths.backup_dir.iterdir()
            if path.name.startswith(".restore-")
        ]
        self.assertEqual(leftovers, [])
        rollbacks = [
            path.name
            for path in self.paths.backup_dir.iterdir()
            if path.name.startswith("rollback-")
        ]
        self.assertEqual(len(rollbacks), 1)
        service.verify_snapshot(self.paths, rollbacks[0])

    def test_restore_keyboard_interrupt_in_media_rolls_back(self) -> None:
        """媒体阶段被中断（BaseException）也必须先回滚到覆盖前快照。"""
        info = service.create_snapshot(self.paths)
        self._set_marker("v2")
        self._write_media(PNG_A, b"PNG-A-LIVE")
        self._write_media(PNG_B, b"PNG-B-LIVE")
        original = service._apply_media
        original_rollback = service._try_rollback
        calls = {"media": 0, "rollback": 0}

        def interrupted(paths, staged_media, manifest) -> None:
            calls["media"] += 1
            if calls["media"] == 1:
                raise KeyboardInterrupt
            original(paths, staged_media, manifest)

        def spy_rollback(paths, rollback) -> bool:
            calls["rollback"] += 1
            return original_rollback(paths, rollback)

        with mock.patch.object(service, "_apply_media", interrupted), \
                mock.patch.object(service, "_try_rollback", spy_rollback):
            self._assert_code(
                "restore_failed_rolled_back",
                service.restore_snapshot,
                self.paths,
                info.name,
                confirm=True,
            )
        self.assertEqual(calls["rollback"], 1)
        self.assertEqual(calls["media"], 2)
        self.assertEqual(self._marker(), "v2")
        self.assertEqual(self._media_bytes(PNG_A), b"PNG-A-LIVE")
        self.assertEqual(self._media_bytes(PNG_B), b"PNG-B-LIVE")

    def test_restore_keyboard_interrupt_in_database_rolls_back(self) -> None:
        """数据库阶段被中断（BaseException）也必须先回滚，且错误码固定。"""
        info = service.create_snapshot(self.paths)
        self._set_marker("v2")
        self._write_media(PNG_A, b"PNG-A-LIVE")
        original = service._apply_database
        original_rollback = service._try_rollback
        calls = {"database": 0, "rollback": 0}

        def interrupted(staged_db: Path, live_db: Path) -> None:
            calls["database"] += 1
            if calls["database"] == 1:
                raise KeyboardInterrupt
            original(staged_db, live_db)

        def spy_rollback(paths, rollback) -> bool:
            calls["rollback"] += 1
            return original_rollback(paths, rollback)

        with mock.patch.object(service, "_apply_database", interrupted), \
                mock.patch.object(service, "_try_rollback", spy_rollback):
            self._assert_code(
                "restore_failed_rolled_back",
                service.restore_snapshot,
                self.paths,
                info.name,
                confirm=True,
            )
        self.assertEqual(calls["rollback"], 1)
        self.assertEqual(calls["database"], 2)
        self.assertEqual(self._marker(), "v2")
        self.assertEqual(self._media_bytes(PNG_A), b"PNG-A-LIVE")

    def test_restore_requires_existing_target_database(self) -> None:
        info = service.create_snapshot(self.paths)
        self.paths.db_path.unlink()
        self._assert_code(
            "database_missing",
            service.restore_snapshot,
            self.paths,
            info.name,
            confirm=True,
        )

    def test_restore_rejects_symlinked_target_database(self) -> None:
        info = service.create_snapshot(self.paths)
        real = self.paths.db_dir / "real.sqlite3"
        self.paths.db_path.rename(real)
        self._symlink(real, self.paths.db_path)
        self._assert_code(
            "database_missing",
            service.restore_snapshot,
            self.paths,
            info.name,
            confirm=True,
        )

    def test_snapshot_never_contains_credentials(self) -> None:
        """清单只有固定字段，绝无 secret/token/环境变量概念。"""
        info = service.create_snapshot(self.paths)
        raw = (info.path / "manifest.json").read_bytes().decode("utf-8")
        payload = json.loads(raw)
        self.assertEqual(
            set(payload),
            {
                "format",
                "format_version",
                "schema_version",
                "created_at",
                "database",
                "media",
            },
        )
        for forbidden in ("secret", "token", "password", "accountFile", ".env"):
            self.assertNotIn(forbidden, raw)

    def test_manifest_roundtrip_helper_is_consistent(self) -> None:
        info = service.create_snapshot(self.paths)
        manifest = parse_manifest((info.path / "manifest.json").read_bytes())
        self.assertIsInstance(manifest, Manifest)
        self.assertEqual(manifest_to_bytes(manifest), (info.path / "manifest.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
