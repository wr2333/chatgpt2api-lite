"""快照文件系统边界：目录/文件最小权限、严格 lstat 校验、受控复制与扫描。

边界：

* 所有快照/暂存目录都建在 ``Paths.backup_dir`` 下，名称使用严格的
  ``snapshot-/rollback-<UTC>-<8hex>`` 或本次进程内生成的 ``.new-/.restore-``
  临时名；解析快照时拒绝绝对路径、分隔符与 ``..``；
* 目录 ``0700``、文件 ``0600``（POSIX 上显式 chmod；其他主机退化为默认
  umask，不静默改动他人文件），媒体目标目录 ``0750``；
* 读取/复制前一律 ``lstat``：符号链接、非普通文件、缺失、inode 变化都固定
  ``BackupError``；读取用 ``O_NOFOLLOW``（可用时）并复核 inode；
* 媒体扫描只覆盖 ``media_dir`` 下的真实目录/普通文件，**跳过 ``media/tmp``**
  （导入暂存临时目录），其他非普通对象 fail-closed；
* 错误消息只含固定 code，不含绝对路径、文件名、数据库内容或媒体原文。
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import stat
from pathlib import Path
from typing import Final

from app.backup.models import (
    BackupError,
    DIR_MODE,
    FILE_MODE,
    IMAGES_DIRNAME,
    MAX_MEDIA_ENTRIES,
    MEDIA_DIRNAME,
    format_snapshot_stamp,
    validate_media_path,
)
from app.config import Paths

__all__ = [
    "atomic_place",
    "copy_hashed",
    "copy_plain",
    "copy_verified",
    "create_private_file",
    "DIR_MODE_MEDIA",
    "ensure_backup_dir",
    "ensure_dir",
    "fsync_dir",
    "iter_media_files",
    "iter_regular_files",
    "iter_strict_images",
    "make_parents",
    "make_private_dir",
    "new_snapshot_name",
    "read_regular_file",
    "remove_tree",
    "require_dir",
    "require_regular",
    "resolve_snapshot",
    "sha256_file",
    "write_atomic",
]

MEDIA_TMP_NAME: Final = "tmp"
DIR_MODE_MEDIA: Final = 0o750
CHUNK_BYTES: Final = 1024 * 1024

_READ_FLAGS: Final = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_WRITE_FLAGS: Final = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_MEDIA_NAME_RE: Final = re.compile(r"\A[0-9a-f]{32}\.(?:png|jpg|webp)\Z")


def _lstat_optional(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise BackupError("io_failed") from None


def require_dir(path: Path, code: str = "not_a_directory") -> os.stat_result:
    """必须是真实目录（符号链接与非目录都拒绝）。"""
    info = _lstat_optional(Path(path))
    if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise BackupError(code)
    return info


def require_regular(path: Path, code: str = "not_a_regular_file") -> os.stat_result:
    """必须是真实普通文件（符号链接与非普通文件都拒绝）。"""
    info = _lstat_optional(Path(path))
    if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise BackupError(code)
    return info


def _chmod(path: Path, mode: int) -> None:
    """POSIX 上尽力收紧权限；失败不致命（文件本身已按最小权限创建/继承 umask）。"""
    if os.name != "posix":  # pragma: no cover - 本机 Windows fake-data 单测
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def ensure_backup_dir(paths: Paths) -> Path:
    """确保 ``Paths.backup_dir`` 存在且是真实目录（``0700``）。"""
    root = Path(paths.backup_dir)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise BackupError("backup_dir_invalid") from None
    require_dir(root, "backup_dir_invalid")
    _chmod(root, DIR_MODE)
    return root


def make_private_dir(path: Path) -> Path:
    """新建独占私有目录（已存在即失败，避免复用未知目录）。"""
    target = Path(path)
    try:
        os.mkdir(target, DIR_MODE)
    except OSError:
        raise BackupError("write_failed") from None
    _chmod(target, DIR_MODE)
    return target


def create_private_file(path: Path) -> None:
    """独占创建一个空私有文件（``0600``）；已存在即失败。"""
    target = Path(path)
    try:
        fd = os.open(target, _WRITE_FLAGS, FILE_MODE)
    except OSError:
        raise BackupError("write_failed") from None
    try:
        os.fsync(fd)
    except OSError:
        os.close(fd)
        raise BackupError("write_failed") from None
    os.close(fd)
    _chmod(target, FILE_MODE)


def ensure_dir(path: Path, mode: int = DIR_MODE) -> Path:
    """幂等创建目录并校验是真实目录（拒绝符号链接/非目录）。"""
    target = Path(path)
    try:
        os.mkdir(target, mode)
    except FileExistsError:
        pass
    except OSError:
        raise BackupError("write_failed") from None
    require_dir(target)
    _chmod(target, mode)
    return target


def new_snapshot_name(prefix: str, stamp) -> str:
    """生成严格快照名：``<prefix>-<UTC>-<8hex>``。"""
    if prefix not in ("snapshot", "rollback"):
        raise BackupError("invalid_argument")
    return f"{prefix}-{format_snapshot_stamp(stamp)}-{secrets.token_hex(4)}"


def resolve_snapshot(backup_dir: Path, name: str) -> Path:
    """解析快照目录：名必须在白名单内，且目录必须是真实目录。"""
    from app.backup.models import require_snapshot_name

    require_snapshot_name(name)
    root = Path(backup_dir)
    target = root / name
    if target.parent != root:
        raise BackupError("invalid_snapshot_name")
    info = _lstat_optional(target)
    if info is None:
        raise BackupError("snapshot_missing")
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise BackupError("snapshot_invalid")
    return target


def make_parents(root: Path, relative_posix: str) -> Path:
    """在 ``root`` 下按相对路径创建父目录，返回目标路径。"""
    parts = relative_posix.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise BackupError("invalid_path")
    current = Path(root)
    for part in parts[:-1]:
        current = ensure_dir(current / part)
    return current / parts[-1]


def _open_verified_reader(path: Path, info: os.stat_result) -> int:
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError:
        raise BackupError("not_a_regular_file") from None
    try:
        opened = os.fstat(fd)
    except OSError:
        os.close(fd)
        raise BackupError("read_failed") from None
    if not stat.S_ISREG(opened.st_mode):
        os.close(fd)
        raise BackupError("not_a_regular_file")
    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
        os.close(fd)
        raise BackupError("file_changed")
    return fd


def sha256_file(path: Path) -> tuple[str, int]:
    """返回 ``(sha256_hex, size)``；非普通文件/变化中读取固定错误。"""
    target = Path(path)
    info = require_regular(target)
    fd = _open_verified_reader(target, info)
    digest = hashlib.sha256()
    size = 0
    try:
        while True:
            chunk = os.read(fd, CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        if size != info.st_size:
            raise BackupError("file_changed")
    except OSError:
        raise BackupError("read_failed") from None
    finally:
        os.close(fd)
    return digest.hexdigest(), size


def _copy_stream(source: Path, target: Path) -> tuple[str, int]:
    info = require_regular(source)
    fd_in = _open_verified_reader(source, info)
    try:
        fd_out = os.open(target, _WRITE_FLAGS, FILE_MODE)
    except OSError:
        os.close(fd_in)
        raise BackupError("write_failed") from None
    digest = hashlib.sha256()
    size = 0
    failed = False
    try:
        while True:
            chunk = os.read(fd_in, CHUNK_BYTES)
            if not chunk:
                break
            os.write(fd_out, chunk)
            digest.update(chunk)
            size += len(chunk)
        os.fsync(fd_out)
    except OSError:
        failed = True
        raise BackupError("io_failed") from None
    finally:
        os.close(fd_out)
        os.close(fd_in)
        if failed:
            try:
                os.unlink(target)
            except OSError:
                pass
    if size != info.st_size:
        try:
            os.unlink(target)
        except OSError:
            pass
        raise BackupError("file_changed")
    _chmod(target, FILE_MODE)
    return digest.hexdigest(), size


def copy_hashed(source: Path, target: Path) -> tuple[str, int]:
    """复制普通文件并返回复制的 ``(sha256, size)``。"""
    return _copy_stream(Path(source), Path(target))


def copy_plain(source: Path, target: Path) -> None:
    _copy_stream(Path(source), Path(target))


def copy_verified(
    source: Path, target: Path, *, size: int, sha256: str
) -> tuple[str, int]:
    """复制并校验大小/摘要；不匹配（含复制期间被改）固定 ``snapshot_tampered``。"""
    digest, copied = copy_hashed(source, target)
    if copied != size or digest != sha256:
        try:
            os.unlink(target)
        except OSError:
            pass
        raise BackupError("snapshot_tampered")
    return digest, copied


def read_regular_file(path: Path, *, max_bytes: int) -> bytes:
    """读取普通文件（上限 + lstat/inode 复核）；超限/变化固定错误。"""
    target = Path(path)
    info = require_regular(target)
    if info.st_size > max_bytes:
        raise BackupError("manifest_invalid")
    fd = _open_verified_reader(target, info)
    try:
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, min(CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > max_bytes:
            raise BackupError("manifest_invalid")
        if len(data) != info.st_size:
            raise BackupError("file_changed")
    except OSError:
        raise BackupError("read_failed") from None
    finally:
        os.close(fd)
    return data


def write_atomic(path: Path, data: bytes) -> None:
    """同目录临时文件 + ``fsync`` + ``os.replace`` 原子写入。"""
    target = Path(path)
    temp = target.parent / f".tmp-{secrets.token_hex(8)}"
    try:
        fd = os.open(temp, _WRITE_FLAGS, FILE_MODE)
    except OSError:
        raise BackupError("write_failed") from None
    failed = False
    try:
        os.write(fd, data)
        os.fsync(fd)
    except OSError:
        failed = True
        raise BackupError("write_failed") from None
    finally:
        os.close(fd)
        if failed:
            try:
                os.unlink(temp)
            except OSError:
                pass
    _chmod(temp, FILE_MODE)
    try:
        os.replace(temp, target)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise BackupError("write_failed") from None
    fsync_dir(target.parent)


def atomic_place(source: Path, target: Path) -> None:
    """把已校验的暂存文件原子替换到目标（``.tmp-<16hex>`` + ``os.replace``）。"""
    destination = Path(target)
    temp = destination.parent / f".tmp-{secrets.token_hex(8)}"
    copy_plain(Path(source), temp)
    try:
        os.replace(temp, destination)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise BackupError("write_failed") from None
    fsync_dir(destination.parent)


def fsync_dir(path: Path) -> None:
    """目录 fsync（POSIX）；非 POSIX 主机无等价语义，显式跳过。"""
    if os.name != "posix":  # pragma: no cover - 本机 Windows fake-data 单测
        return
    try:
        fd = os.open(Path(path), os.O_RDONLY)
    except OSError:
        raise BackupError("io_failed") from None
    try:
        os.fsync(fd)
    except OSError:
        raise BackupError("io_failed") from None
    finally:
        os.close(fd)


def remove_tree(path: Path) -> None:
    """删除本次进程创建的严格临时目录（调用方保证名称受控）。"""
    target = Path(path)
    if target.name.startswith((".new-", ".restore-")):
        shutil.rmtree(target, ignore_errors=True)


def iter_regular_files(root: Path) -> tuple[tuple[str, Path, int], ...]:
    """递归列出真实目录下的普通文件；符号链接/其他类型 fail-closed。"""
    base = Path(root)
    require_dir(base, "snapshot_invalid")
    results: list[tuple[str, Path, int]] = []
    stack: list[tuple[Path, str]] = [(base, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            raise BackupError("snapshot_invalid") from None
        for entry in entries:
            name = entry.name
            relative = f"{prefix}{name}"
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                raise BackupError("snapshot_invalid") from None
            if stat.S_ISLNK(info.st_mode):
                raise BackupError("snapshot_invalid")
            if stat.S_ISDIR(info.st_mode):
                stack.append((Path(entry.path), f"{relative}/"))
            elif stat.S_ISREG(info.st_mode):
                results.append((relative, Path(entry.path), int(info.st_size)))
            else:
                raise BackupError("snapshot_invalid")
    results.sort(key=lambda item: item[0])
    return tuple(results)


def iter_media_files(paths: Paths) -> tuple[tuple[str, Path], ...]:
    """列出待备份媒体文件：``("media/<相对>", 绝对路径)``，排除 ``media/tmp``。"""
    root = Path(paths.media_dir)
    info = _lstat_optional(root)
    if info is None:
        return ()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise BackupError("media_layout_invalid")
    results: list[tuple[str, Path]] = []
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            raise BackupError("media_layout_invalid") from None
        for entry in entries:
            name = entry.name
            relative = f"{prefix}{name}"
            try:
                entry_info = entry.stat(follow_symlinks=False)
            except OSError:
                raise BackupError("media_layout_invalid") from None
            if stat.S_ISLNK(entry_info.st_mode):
                raise BackupError("media_layout_invalid")
            if stat.S_ISDIR(entry_info.st_mode):
                if prefix == "" and name == MEDIA_TMP_NAME:
                    continue
                stack.append((Path(entry.path), f"{relative}/"))
            elif stat.S_ISREG(entry_info.st_mode):
                snapshot_relative = f"{MEDIA_DIRNAME}/{relative}"
                validate_media_path(snapshot_relative)
                results.append((snapshot_relative, Path(entry.path)))
            else:
                raise BackupError("media_layout_invalid")
    if len(results) > MAX_MEDIA_ENTRIES:
        raise BackupError("media_too_large")
    results.sort(key=lambda item: item[0])
    return tuple(results)


def iter_strict_images(media_dir: Path) -> tuple[tuple[str, Path], ...]:
    """列出 ``media/images`` 下严格媒体名文件（用于替换后清理多余项）。"""
    directory = Path(media_dir) / IMAGES_DIRNAME
    info = _lstat_optional(directory)
    if info is None:
        return ()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise BackupError("media_layout_invalid")
    try:
        entries = list(os.scandir(directory))
    except OSError:
        raise BackupError("media_layout_invalid") from None
    results: list[tuple[str, Path]] = []
    for entry in entries:
        if _MEDIA_NAME_RE.match(entry.name) is None:
            continue
        try:
            entry_info = entry.stat(follow_symlinks=False)
        except OSError:
            raise BackupError("media_layout_invalid") from None
        if stat.S_ISLNK(entry_info.st_mode) or not stat.S_ISREG(entry_info.st_mode):
            raise BackupError("media_layout_invalid")
        results.append((entry.name, Path(entry.path)))
    results.sort(key=lambda item: item[0])
    return tuple(results)
