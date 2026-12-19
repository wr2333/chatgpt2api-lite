"""媒体文件安全存储（Phase 5B）：媒体根、原子写、删除与磁盘水位。

边界：

* 媒体根固定为 ``Settings.paths.media_dir``，图片落在其下的 ``images/`` 子目录；
  根与子目录只在缺失时创建（``0750``），从不递归 chmod 既有目录树；
* 写入使用同目录临时文件（``0600``）+ ``os.replace`` 原子替换；失败清理
  临时文件与已替换目标，绝不留下半成品；
* 磁盘准入只读 ``shutil.disk_usage`` 的 free/total，不删除任何文件；
* 删除只接受 ``images/<32hex>.<ext>`` 严格形态，缺失文件视为已删除；
* 不跟随/检测符号链接，不做崩溃遗留扫描；
* 错误只抛 :class:`~app.media.models.MediaStorageError`（固定 code），
  消息不含真实路径、文件名、图片内容或摘要。
"""

from __future__ import annotations

import os
import secrets
import shutil
import stat
from pathlib import Path
from typing import Final

from app.media.models import (
    DELETE_FAILED,
    DISK_USAGE_FAILED,
    IMAGE_DIRNAME,
    INVALID_INPUT,
    NOT_FOUND,
    WRITE_FAILED,
    MediaStorageError,
    media_error,
    parse_relative_path,
    relative_path,
)

__all__ = [
    "DIR_MODE",
    "THUMBNAIL_DIRNAME",
    "delete_thumbnail",
    "thumbnail_dir",
    "thumbnail_path",
    "write_thumbnail",
    "FILE_MODE",
    "delete_image",
    "disk_allows",
    "disk_usage_snapshot",
    "image_dir",
    "open_read_target",
    "prepare_root",
    "resolve_image_path",
    "verify_read_target",
    "write_image",
]

DIR_MODE: Final = 0o750
FILE_MODE: Final = 0o600
THUMBNAIL_DIRNAME: Final = "thumbnails"

_BINARY_FLAG: Final = getattr(os, "O_BINARY", 0)


def _lstat(path: Path, code: str) -> os.stat_result:
    try:
        return os.lstat(path)
    except OSError:
        raise media_error(code) from None


def _lstat_dir(path: Path, code: str) -> os.stat_result:
    """必须是真实目录（符号链接与非目录都拒绝）。"""
    info = _lstat(path, code)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise media_error(code)
    return info


def prepare_root(media_dir: str | os.PathLike[str]) -> Path:
    """安全创建媒体根并返回它（失败固定 ``write_failed``）。"""
    try:
        root = Path(media_dir)
    except TypeError:
        raise media_error(INVALID_INPUT) from None
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise media_error(WRITE_FAILED) from None
    _lstat_dir(root, WRITE_FAILED)
    if os.name == "posix":
        try:
            os.chmod(root, DIR_MODE)
        except OSError:
            # 权限收紧失败不致命（权限初始化已负责），不静默改动其他属性
            pass
    return root


def image_dir(media_dir: str | os.PathLike[str]) -> Path:
    root = prepare_root(media_dir)
    directory = root / IMAGE_DIRNAME
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise media_error(WRITE_FAILED) from None
    _lstat_dir(directory, WRITE_FAILED)
    if os.name == "posix":
        try:
            os.chmod(directory, DIR_MODE)
        except OSError:
            pass
    return directory


def resolve_image_path(
    media_dir: str | os.PathLike[str], relative: object
) -> Path:
    """把严格相对路径解析为绝对路径；任何非固定形态都拒绝。"""
    parse_relative_path(relative)
    try:
        root = Path(media_dir)
    except TypeError:
        raise media_error(INVALID_INPUT) from None
    target = root / str(relative)
    if target.parent != root / IMAGE_DIRNAME:
        raise media_error(INVALID_INPUT)
    if target.name in {"", ".", ".."}:
        raise media_error(INVALID_INPUT)
    return target


def write_image(
    media_dir: str | os.PathLike[str],
    *,
    image_id: str,
    format: str,
    data: bytes,
) -> str:
    """原子写入图片，返回严格相对路径；失败清理半成品（固定错误）。"""
    relative = relative_path(image_id, format)
    directory = image_dir(media_dir)
    target = directory / Path(relative).name
    temp_name = f".tmp-{secrets.token_hex(8)}"
    temp = directory / temp_name
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY_FLAG, FILE_MODE)
    except OSError:
        raise media_error(WRITE_FAILED) from None
    replaced = False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.replace(temp, target)
        replaced = True
    except MediaStorageError:
        _discard(temp, target if replaced else None)
        raise
    except OSError:
        _discard(temp, target if replaced else None)
        raise media_error(WRITE_FAILED) from None
    return relative


def _discard(temp: Path, target: Path | None) -> None:
    for candidate in (temp, target):
        if candidate is None:
            continue
        try:
            candidate.unlink()
        except OSError:
            pass


def open_read_target(
    media_dir: str | os.PathLike[str], relative: object
) -> int:
    """以经过 lstat/fstat 校验的只读描述符打开媒体文件。"""
    target = resolve_image_path(media_dir, relative)
    try:
        root = Path(media_dir)
        _lstat_dir(root, NOT_FOUND)
        _lstat_dir(root / IMAGE_DIRNAME, NOT_FOUND)
        info = os.lstat(target)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise media_error(NOT_FOUND)
        flags = os.O_RDONLY | _BINARY_FLAG | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags)
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            os.close(fd)
            raise media_error(NOT_FOUND)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            os.close(fd)
            raise media_error(NOT_FOUND)
        return fd
    except MediaStorageError:
        raise
    except OSError:
        raise media_error(NOT_FOUND) from None


def verify_read_target(
    media_dir: str | os.PathLike[str], relative: object
) -> Path:
    """读取用途的绝对路径；拒绝链接/非普通文件并校验打开描述符。"""
    target = resolve_image_path(media_dir, relative)
    fd = open_read_target(media_dir, relative)
    os.close(fd)
    return target


def delete_image(media_dir: str | os.PathLike[str], relative: object) -> bool:
    """删除图片文件；缺失视为已删除，其他失败固定错误。"""
    target = resolve_image_path(media_dir, relative)
    try:
        os.unlink(target)
    except FileNotFoundError:
        return False
    except OSError:
        raise media_error(DELETE_FAILED) from None
    return True


def disk_usage_snapshot(media_dir: str | os.PathLike[str]) -> tuple[int, int]:
    """返回 ``(free, total)``；异常固定 ``disk_usage_failed``（不删任何文件）。"""
    try:
        usage = shutil.disk_usage(str(media_dir))
    except (OSError, ValueError):
        raise media_error(DISK_USAGE_FAILED) from None
    free = int(usage.free)
    total = int(usage.total)
    if free < 0 or total <= 0 or free > total:
        raise media_error(DISK_USAGE_FAILED)
    return free, total


def disk_allows(
    free: int,
    total: int,
    *,
    min_free_bytes: int,
) -> bool:
    """free 低于字节阈值即拒绝新写入。"""
    if type(free) is not int or type(total) is not int or total <= 0:
        raise media_error(DISK_USAGE_FAILED)
    if free < 0 or free > total:
        raise media_error(DISK_USAGE_FAILED)
    if type(min_free_bytes) is not int or min_free_bytes < 0:
        raise media_error(INVALID_INPUT)
    return free >= min_free_bytes


def thumbnail_dir(media_dir: str | os.PathLike[str]) -> Path:
    """``<media>/thumbnails``：安全创建并返回真实目录。"""
    root = prepare_root(media_dir)
    directory = root / THUMBNAIL_DIRNAME
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise media_error(WRITE_FAILED) from None
    _lstat_dir(directory, WRITE_FAILED)
    return directory


def thumbnail_path(media_dir: str | os.PathLike[str], image_id: str) -> Path:
    from app.media.models import require_image_id

    clean_id = require_image_id(image_id)
    return thumbnail_dir(media_dir) / f"{clean_id}.png"


def write_thumbnail(
    media_dir: str | os.PathLike[str], image_id: str, data: bytes
) -> Path:
    """原子写入缩略图（0600）；失败固定 ``write_failed``。"""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise media_error(WRITE_FAILED)
    target = thumbnail_path(media_dir, image_id)
    tmp = target.with_name(f".tmp-{secrets.token_hex(8)}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY_FLAG, FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise media_error(WRITE_FAILED) from None
    return target


def delete_thumbnail(media_dir: str | os.PathLike[str], image_id: str) -> None:
    try:
        thumbnail_path(media_dir, image_id).unlink()
    except FileNotFoundError:
        return
    except (OSError, Exception):
        return
