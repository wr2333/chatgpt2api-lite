"""备份/恢复维护服务：``create`` / ``verify`` / ``restore``。

Master 已批准的范围与硬边界：

* 快照 = SQLite **一致性副本**（标准库 ``sqlite3`` 的 backup API，不盲目复制
  主文件/WAL）+ 媒体文件（排除 ``media/tmp``）+ 严格 manifest（格式版本、
  当前 schema 版本、创建时间、数据库/媒体文件相对路径、大小、SHA-256）；
* 密钥目录、初始密码文件、环境变量与任何凭据样本目录**绝不**
  进入快照（本模块只遍历 ``db/``、``media/``，不读这些路径）；
* 只支持**当前 schema/当前布局**：清单 schema 版本、快照内
  ``schema_migrations`` 记录都必须与仓库迁移文件精确一致，否则 fail-closed；
  不做跨版本迁移、云/远程备份、定时任务、保留策略或 secrets 备份；
* ``restore`` 只面向维护态（停机）：命令层给出固定前置说明并强制
  ``--confirm``；本模块**不**声称能检测运行中的 app 进程，也不提供在线/
  HTTP 触发的替换方式；
* 恢复顺序固定：先在 backup_dir 内暂存并**再次**校验 manifest/路径/类型/
  大小/SHA-256 → 为当前数据创建 ``rollback-*`` 回滚快照 → 用 SQLite backup
  API 覆盖数据库、原子替换媒体文件 → 复核 schema；任一步失败都尽力用回滚
  快照恢复，失败错误只含固定 code；
* 数据库+媒体是两个独立资源，替换**不是**跨资源崩溃原子；不能声称超过
  实际实现能力。所有错误消息不含数据库内容、媒体原文、凭据或绝对路径。
"""

from __future__ import annotations

import os
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app import db, migrate
from app.backup import layout
from app.backup.models import (
    BackupError,
    DB_DIRNAME,
    DB_FILENAME,
    DB_SNAPSHOT_PATH,
    FileEntry,
    FORMAT_VERSION,
    Manifest,
    MANIFEST_FILENAME,
    MAX_MANIFEST_BYTES,
    MEDIA_DIRNAME,
    format_utc,
    manifest_to_bytes,
    parse_manifest,
)

__all__ = [
    "RestoreResult",
    "SnapshotInfo",
    "create_snapshot",
    "restore_snapshot",
    "verify_snapshot",
]


@dataclass(frozen=True, slots=True)
class SnapshotInfo:
    """快照公开摘要（名称/目录/schema 版本/媒体文件数）。"""

    name: str
    path: Path
    schema_version: int
    media_count: int


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """恢复结果：已恢复的快照 + 覆盖前创建的回滚快照。"""

    snapshot: SnapshotInfo
    rollback: SnapshotInfo


def _current_versions() -> tuple[int, ...]:
    """仓库迁移版本（升序）；缺失/非法一律 ``schema_unavailable``。"""
    try:
        migrations = migrate.discover_migrations()
    except migrate.MigrationError:
        raise BackupError("schema_unavailable") from None
    versions = tuple(m.version for m in migrations)
    if not versions:
        raise BackupError("schema_unavailable")
    return versions


def _read_state(db_path: Path, code: str) -> migrate.MigrationState:
    try:
        conn = db.connect(db_path, read_only=True)
    except (sqlite3.Error, OSError):
        raise BackupError(code) from None
    try:
        return migrate.state(conn, read_only=True)
    except (migrate.MigrationError, sqlite3.Error):
        raise BackupError(code) from None
    finally:
        conn.close()


def _require_current_schema(db_path: Path, code: str) -> int:
    """数据库必须恰好处于仓库当前 schema（无缺失/无额外版本）。"""
    versions = _current_versions()
    state = _read_state(db_path, code)
    if state.applied != versions or state.current_version != versions[-1]:
        raise BackupError(code)
    return versions[-1]


def _copy_database(source: Path, target: Path) -> None:
    """用 SQLite backup API 生成一致性副本（含 WAL 内容，落到非 WAL 文件）。"""
    layout.create_private_file(target)
    source_conn = db.connect(source, read_only=True)
    try:
        target_conn = sqlite3.connect(str(target), isolation_level=None)
        try:
            source_conn.backup(target_conn)
            target_conn.execute("PRAGMA journal_mode=DELETE")
        finally:
            target_conn.close()
    finally:
        source_conn.close()
    parent = target.parent
    try:
        names = {entry.name for entry in os.scandir(parent)}
    except OSError:
        raise BackupError("write_failed") from None
    if names != {DB_FILENAME}:
        raise BackupError("write_failed")


def _read_manifest(snapshot: Path) -> Manifest:
    data = layout.read_regular_file(
        snapshot / MANIFEST_FILENAME, max_bytes=MAX_MANIFEST_BYTES
    )
    return parse_manifest(data)


def _verify_layout(snapshot: Path, manifest: Manifest) -> None:
    """快照顶层/数据库目录必须精确符合固定布局，且无符号链接/多余对象。"""
    layout.require_dir(snapshot, "snapshot_invalid")
    try:
        names = {entry.name for entry in os.scandir(snapshot)}
    except OSError:
        raise BackupError("snapshot_invalid") from None
    if names != {MANIFEST_FILENAME, DB_DIRNAME, MEDIA_DIRNAME}:
        raise BackupError("snapshot_invalid")
    layout.require_dir(snapshot / DB_DIRNAME, "snapshot_invalid")
    layout.require_dir(snapshot / MEDIA_DIRNAME, "snapshot_invalid")
    layout.require_regular(snapshot / DB_SNAPSHOT_PATH, "snapshot_invalid")
    try:
        db_names = {entry.name for entry in os.scandir(snapshot / DB_DIRNAME)}
    except OSError:
        raise BackupError("snapshot_invalid") from None
    if db_names != {DB_FILENAME}:
        raise BackupError("snapshot_invalid")
    if manifest.database.path != DB_SNAPSHOT_PATH:
        raise BackupError("snapshot_invalid")


def _verify_media(snapshot: Path, manifest: Manifest) -> int:
    """媒体树必须与清单**精确**一致（无缺失/无多余/无符号链接）。"""
    found = layout.iter_regular_files(snapshot / MEDIA_DIRNAME)
    expected = [(entry.path, entry.size, entry.sha256) for entry in manifest.media]
    actual_paths = [f"{MEDIA_DIRNAME}/{relative}" for relative, _, _ in found]
    if actual_paths != [entry[0] for entry in expected]:
        raise BackupError("snapshot_tampered")
    for (_, path, size), (_, expected_size, expected_sha) in zip(found, expected):
        if size != expected_size:
            raise BackupError("snapshot_tampered")
        digest, hashed_size = layout.sha256_file(path)
        if hashed_size != expected_size or digest != expected_sha:
            raise BackupError("snapshot_tampered")
    return len(found)


def _verify_database(snapshot: Path, manifest: Manifest) -> int:
    """数据库文件 + 清单 schema 版本 + 快照内迁移记录三者必须一致。"""
    versions = _current_versions()
    if manifest.schema_version != versions[-1]:
        raise BackupError("schema_mismatch")
    info = layout.require_regular(snapshot / DB_SNAPSHOT_PATH, "snapshot_tampered")
    if info.st_size != manifest.database.size:
        raise BackupError("snapshot_tampered")
    digest, size = layout.sha256_file(snapshot / DB_SNAPSHOT_PATH)
    if size != manifest.database.size or digest != manifest.database.sha256:
        raise BackupError("snapshot_tampered")
    _require_current_schema(snapshot / DB_SNAPSHOT_PATH, "schema_mismatch")
    return versions[-1]


def _load_verified(paths, name: str) -> tuple[Path, Manifest, SnapshotInfo]:
    backup_dir = layout.ensure_backup_dir(paths)
    snapshot = layout.resolve_snapshot(backup_dir, name)
    manifest = _read_manifest(snapshot)
    _verify_layout(snapshot, manifest)
    schema_version = _verify_database(snapshot, manifest)
    media_count = _verify_media(snapshot, manifest)
    info = SnapshotInfo(
        name=name,
        path=snapshot,
        schema_version=schema_version,
        media_count=media_count,
    )
    return snapshot, manifest, info


def _create(paths, now: datetime | None, prefix: str) -> SnapshotInfo:
    if prefix not in ("snapshot", "rollback"):
        raise BackupError("invalid_argument")
    moment = now if now is not None else datetime.now(timezone.utc)
    if not isinstance(moment, datetime) or moment.tzinfo is None:
        raise BackupError("invalid_argument")
    moment = moment.astimezone(timezone.utc)

    backup_dir = layout.ensure_backup_dir(paths)
    layout.require_regular(paths.db_path, "database_missing")
    schema_version = _require_current_schema(paths.db_path, "database_schema_mismatch")
    name = layout.new_snapshot_name(prefix, moment)
    temp = backup_dir / f".new-{secrets.token_hex(8)}"
    try:
        layout.make_private_dir(temp)
        db_dir = layout.make_private_dir(temp / DB_DIRNAME)
        target_db = db_dir / DB_FILENAME
        _copy_database(paths.db_path, target_db)
        db_sha, db_size = layout.sha256_file(target_db)
        layout.make_private_dir(temp / MEDIA_DIRNAME)
        entries: list[FileEntry] = []
        for snapshot_relative, source in layout.iter_media_files(paths):
            target = layout.make_parents(temp, snapshot_relative)
            digest, size = layout.copy_hashed(source, target)
            entries.append(FileEntry(path=snapshot_relative, size=size, sha256=digest))
        manifest = Manifest(
            format_version=FORMAT_VERSION,
            schema_version=schema_version,
            created_at=format_utc(moment),
            database=FileEntry(path=DB_SNAPSHOT_PATH, size=db_size, sha256=db_sha),
            media=tuple(entries),
        )
        layout.write_atomic(temp / MANIFEST_FILENAME, manifest_to_bytes(manifest))
        layout.fsync_dir(temp)
        final = backup_dir / name
        if os.path.lexists(final):
            raise BackupError("snapshot_exists")
        try:
            os.rename(temp, final)
        except OSError:
            raise BackupError("write_failed") from None
        layout.fsync_dir(backup_dir)
    except BaseException:
        layout.remove_tree(temp)
        raise
    return SnapshotInfo(
        name=name,
        path=final,
        schema_version=schema_version,
        media_count=len(entries),
    )


def create_snapshot(paths, *, now: datetime | None = None, prefix: str = "snapshot") -> SnapshotInfo:
    """创建快照（数据库一致性副本 + 媒体 + manifest）。"""
    try:
        return _create(paths, now, prefix)
    except BackupError:
        raise
    except (OSError, sqlite3.Error):
        raise BackupError("io_failed") from None


def verify_snapshot(paths, name: str) -> SnapshotInfo:
    """只读校验快照：清单、路径、类型、大小、SHA-256 与 schema。"""
    try:
        _, _, info = _load_verified(paths, name)
        return info
    except BackupError:
        raise
    except (OSError, sqlite3.Error):
        raise BackupError("io_failed") from None


def _require_restore_target(paths) -> None:
    """恢复目标必须是当前维护态布局：数据库为普通文件、媒体目录为真实目录。"""
    layout.require_regular(paths.db_path, "database_missing")
    layout.require_dir(paths.db_dir, "database_missing")
    layout.ensure_dir(paths.media_dir, layout.DIR_MODE_MEDIA)


def _stage(paths, snapshot: Path, manifest: Manifest) -> Path:
    """在 backup_dir 内复制一份并再次校验大小/摘要（校验失败不动现有数据）。"""
    backup_dir = layout.ensure_backup_dir(paths)
    staging = backup_dir / f".restore-{secrets.token_hex(8)}"
    try:
        layout.make_private_dir(staging)
        layout.make_private_dir(staging / DB_DIRNAME)
        layout.make_private_dir(staging / MEDIA_DIRNAME)
        layout.copy_verified(
            snapshot / DB_SNAPSHOT_PATH,
            staging / DB_SNAPSHOT_PATH,
            size=manifest.database.size,
            sha256=manifest.database.sha256,
        )
        for entry in manifest.media:
            target = layout.make_parents(staging, entry.path)
            layout.copy_verified(
                snapshot / entry.path, target, size=entry.size, sha256=entry.sha256
            )
        layout.fsync_dir(staging)
    except BaseException:
        layout.remove_tree(staging)
        raise
    return staging


def _apply_database(staged_db: Path, live_db: Path) -> None:
    """用 SQLite backup API 覆盖现有数据库（读者可见的原子事务）。"""
    source_conn = db.connect(staged_db, read_only=True)
    try:
        target_conn = db.connect(live_db)
        try:
            source_conn.backup(target_conn)
            try:
                target_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                # 检查点失败不改变已提交内容；下次打开会继续用 WAL。
                pass
        finally:
            target_conn.close()
    finally:
        source_conn.close()


def _apply_media(paths, staged_media: Path, manifest: Manifest) -> None:
    """原子替换清单内媒体，并清理 ``media/images`` 多余严格媒体名文件。"""
    keep: set[str] = set()
    for entry in manifest.media:
        parts = entry.path.split("/")
        if not parts or parts[0] != MEDIA_DIRNAME or len(parts) < 2:
            raise BackupError("snapshot_invalid")
        relative_parts = parts[1:]
        current = Path(paths.media_dir)
        for part in relative_parts[:-1]:
            current = layout.ensure_dir(current / part, layout.DIR_MODE_MEDIA)
        target = current / relative_parts[-1]
        source = staged_media.joinpath(*relative_parts)
        layout.atomic_place(source, target)
        if len(relative_parts) == 2 and relative_parts[0] == "images":
            keep.add(relative_parts[1])
    for name, path in layout.iter_strict_images(paths.media_dir):
        if name in keep:
            continue
        try:
            os.unlink(path)
        except FileNotFoundError:
            continue
        except OSError:
            raise BackupError("write_failed") from None
    layout.fsync_dir(paths.media_dir)


def _try_rollback(paths, rollback: SnapshotInfo) -> bool:
    """尽力用回滚快照恢复；任何失败都返回 False（错误信息保持固定）。

    这里连 ``BaseException`` 一起兜住：调用方需要在回滚后给出可判定的
    固定错误码，回滚途中的中断不得把结果变成无状态的半恢复。
    """
    try:
        snapshot, manifest, _ = _load_verified(paths, rollback.name)
        _apply_database(snapshot / DB_SNAPSHOT_PATH, paths.db_path)
        _apply_media(paths, snapshot / MEDIA_DIRNAME, manifest)
        _require_current_schema(paths.db_path, "restore_verify_failed")
        return True
    except BaseException:  # noqa: BLE001 - 回滚是尽力而为的最后一步
        return False


def _restore(paths, name: str, confirm: bool) -> RestoreResult:
    if confirm is not True:
        raise BackupError("confirmation_required")
    snapshot, manifest, info = _load_verified(paths, name)
    _require_restore_target(paths)
    staging = _stage(paths, snapshot, manifest)
    try:
        rollback = create_snapshot(paths, prefix="rollback")
        try:
            _apply_database(staging / DB_SNAPSHOT_PATH, paths.db_path)
            _apply_media(paths, staging / MEDIA_DIRNAME, manifest)
            _require_current_schema(paths.db_path, "restore_verify_failed")
        except BaseException:  # noqa: BLE001 - 含 KeyboardInterrupt/SystemExit
            # 数据库与媒体是两个独立资源，替换不是崩溃原子的：无论原始异常
            # 类型，都先尽力回到覆盖前快照，再用固定 code 报告结果。
            if _try_rollback(paths, rollback):
                raise BackupError("restore_failed_rolled_back") from None
            raise BackupError("restore_failed") from None
    finally:
        layout.remove_tree(staging)
    return RestoreResult(snapshot=info, rollback=rollback)


def restore_snapshot(paths, name: str, *, confirm: bool = False) -> RestoreResult:
    """维护态恢复：必须显式 ``confirm``；覆盖前创建回滚快照。"""
    try:
        return _restore(paths, name, confirm)
    except BackupError:
        raise
    except (OSError, sqlite3.Error):
        raise BackupError("io_failed") from None
