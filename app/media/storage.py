"""媒体文件安全存储（Phase 5B）：媒体根、原子写、删除与磁盘水位。

边界：

* 媒体根固定为 ``Settings.paths.media_dir``，图片落在其下的 ``images/`` 子目录；
  根与子目录只在缺失时创建（``0750``），从不递归 chmod 既有目录树；
* 写入使用同目录临时文件（``0600``）+ 内容 ``fsync`` + ``os.replace`` + 目录
  ``fsync``；任何异常都清理临时文件与已替换目标，绝不留下半成品；
* 磁盘准入只读 ``shutil.disk_usage`` 的 free/total，不删除任何文件；
  **未过期与永久图永不因水位或清理被删**（本模块根本不判断保留期）；
* 删除只接受 ``images/<32hex>.<ext>`` 严格形态，缺失文件视为已删除；
* 媒体根、``images/`` 子目录与目标文件一律用 ``lstat`` 校验：符号链接、
  非目录/非普通文件一律拒绝（读取路径在交付前做 ``lstat`` +
  ``O_NOFOLLOW`` + inode 一致性检查，不跟随符号链接）；该检查只覆盖本次
  打开/校验的窗口，框架随后按路径重开（``FileResponse``）的窗口**不能**由
  当前实现消除；
* 崩溃遗留清理只删除 ``images/`` 内的严格 ``.tmp-<16hex>`` 临时文件与
  ``<32hex>.<png|jpg|webp>`` 且**没有任何数据库记录**的孤儿文件，其他形态
  （含符号链接、目录、未知文件名）一律不碰，绝不递归扫描 ``images/`` 之外；
* 错误只抛 :class:`~app.media.models.MediaStorageError`（固定 code），
  消息不含真实路径、文件名、图片内容或摘要。
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
from decimal import Decimal
from pathlib import Path
from typing import Collection, Final

from app.media.models import (
    CLEANUP_FAILED,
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
    "cleanup_artifacts",
    "delete_image",
    "disk_allows",
    "disk_usage_snapshot",
    "image_dir",
    "prepare_root",
    "resolve_image_path",
    "verify_read_target",
    "write_image",
]

DIR_MODE: Final = 0o750
FILE_MODE: Final = 0o600
THUMBNAIL_DIRNAME: Final = "thumbnails"

# 读取用途的打开标志：POSIX 上尽量不跟随符号链接（Windows 无此标志，
# 由前置 lstat 与 inode 一致性校验兜底）。
_BINARY_FLAG: Final = getattr(os, "O_BINARY", 0)
_READ_FLAGS: Final = (
    os.O_RDONLY
    | _BINARY_FLAG
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_CLOEXEC", 0)
)

# 崩溃遗留：只认原子写留下的严格临时名与严格媒体名。
_TEMP_NAME_RE: Final = re.compile(r"\A\.tmp-[0-9a-f]{16}\Z")
_MEDIA_NAME_RE: Final = re.compile(r"\A[0-9a-f]{32}\.(?:png|jpg|webp)\Z")


def _lstat(path: Path, code: str) -> os.stat_result:
    try:
        return os.lstat(path)
    except OSError:
        raise media_error(code) from None


def _lstat_optional(path: Path, code: str) -> os.stat_result | None:
    """缺失返回 ``None``；其他 lstat 失败固定 code。"""
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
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
            # 权限收紧失败不致命（entrypoint 已负责），不静默改动其他属性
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


def _fsync_dir(directory: Path) -> None:
    """目录 fsync（POSIX）；非 POSIX 主机没有等价语义，显式跳过。"""
    if os.name != "posix":  # pragma: no cover - 本机 Windows fake-data 单测
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        raise media_error(WRITE_FAILED) from None
    try:
        os.fsync(fd)
    except OSError:
        raise media_error(WRITE_FAILED) from None
    finally:
        os.close(fd)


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
            os.fsync(handle.fileno())
        os.replace(temp, target)
        replaced = True
        _fsync_dir(directory)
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


def verify_read_target(
    media_dir: str | os.PathLike[str], relative: object
) -> Path:
    """读取用途的安全绝对路径：lstat 拒绝符号链接/非普通文件，并校验 inode。

    媒体根、``images/`` 子目录与目标文件都必须是非符号链接的真实对象；
    随后用 ``O_NOFOLLOW``（可用时）打开并比对 ``lstat`` 的 inode。这是
    **交付前**的检查（lstat/O_NOFOLLOW/inode 一致性）：本函数返回路径后，
    框架仍会按路径重新打开（当前用 ``FileResponse``），该重开窗口内的替换
    **不能**由当前实现消除。任何不安全/缺失路径都抛固定 ``not_found``，
    消息不含真实路径。
    """
    target = resolve_image_path(media_dir, relative)
    _lstat_dir(target.parent.parent, NOT_FOUND)
    _lstat_dir(target.parent, NOT_FOUND)
    info = _lstat(target, NOT_FOUND)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise media_error(NOT_FOUND)
    try:
        fd = os.open(target, _READ_FLAGS)
    except OSError:
        raise media_error(NOT_FOUND) from None
    try:
        opened = os.fstat(fd)
    except OSError:
        raise media_error(NOT_FOUND) from None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if not stat.S_ISREG(opened.st_mode):
        raise media_error(NOT_FOUND)
    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
        raise media_error(NOT_FOUND)
    return target


def delete_image(media_dir: str | os.PathLike[str], relative: object) -> bool:
    """删除图片文件；缺失视为已删除（返回 False），其他失败固定错误。

    目标或所属目录是符号链接/非普通文件时**不删除**并抛固定 ``not_found``
    （不跟随链接、不泄露真实路径）。
    """
    target = resolve_image_path(media_dir, relative)
    root_info = _lstat_optional(target.parent.parent, DELETE_FAILED)
    if root_info is None:
        return False
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise media_error(NOT_FOUND)
    dir_info = _lstat_optional(target.parent, DELETE_FAILED)
    if dir_info is None:
        return False
    if stat.S_ISLNK(dir_info.st_mode) or not stat.S_ISDIR(dir_info.st_mode):
        raise media_error(NOT_FOUND)
    info = _lstat_optional(target, DELETE_FAILED)
    if info is None:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise media_error(NOT_FOUND)
    try:
        os.unlink(target)
    except FileNotFoundError:
        return False
    except OSError:
        raise media_error(DELETE_FAILED) from None
    return True


def cleanup_artifacts(
    media_dir: str | os.PathLike[str],
    *,
    protected_names: Collection[str],
) -> int:
    """清理崩溃遗留：严格 ``.tmp-*`` 临时文件 + 无 DB 记录的严格媒体文件。

    * 扫描前先 ``lstat`` 媒体根本身：缺失视为无遗留（返回 0），符号链接/
      非目录/不可访问一律固定 ``cleanup_failed``，**不跟随**进入扫描；
    * 只扫描 ``<media_dir>/images/`` 这一层，绝不递归、绝不触碰其他路径；
    * ``protected_names`` 为数据库里已登记的 ``images/`` 文件名，命中即跳过
      （永久/未到期/已软删除的记录同样受保护）；
    * 只要 ``lstat`` 不是普通文件（符号链接/目录/设备）就一律不碰；
    * 其他形态的文件名（含 ``.tmp-`` 之外的隐藏文件）不识别、不删除；
    * 目录缺失视为无遗留（返回 0）；任何扫描/删除失败都抛固定
      ``cleanup_failed``，不泄露路径或文件名。
    """
    try:
        root = Path(media_dir)
    except TypeError:
        raise media_error(INVALID_INPUT) from None
    # 先验证媒体根本身：根不安全/不可访问时固定 cleanup_failed，绝不跟随扫描。
    root_info = _lstat_optional(root, CLEANUP_FAILED)
    if root_info is None:
        return 0
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise media_error(CLEANUP_FAILED)
    directory = root / IMAGE_DIRNAME
    entry_info = _lstat_optional(directory, CLEANUP_FAILED)
    if entry_info is None:
        return 0
    if stat.S_ISLNK(entry_info.st_mode) or not stat.S_ISDIR(entry_info.st_mode):
        raise media_error(CLEANUP_FAILED)
    try:
        with os.scandir(directory) as scan:
            entries = list(scan)
    except OSError:
        raise media_error(CLEANUP_FAILED) from None
    removed = 0
    for entry in entries:
        name = entry.name
        is_temp = _TEMP_NAME_RE.fullmatch(name) is not None
        is_media = _MEDIA_NAME_RE.fullmatch(name) is not None
        if not (is_temp or is_media):
            continue
        if is_media and name in protected_names:
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            raise media_error(CLEANUP_FAILED) from None
        if not stat.S_ISREG(info.st_mode):
            continue
        try:
            os.unlink(entry.path)
        except FileNotFoundError:
            continue
        except OSError:
            raise media_error(CLEANUP_FAILED) from None
        removed += 1
    return removed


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
    min_free_ratio: Decimal,
) -> bool:
    """水位判定：free 低于字节阈值**或**低于比例阈值即拒绝新写入。"""
    if type(free) is not int or type(total) is not int or total <= 0:
        raise media_error(DISK_USAGE_FAILED)
    if free < 0 or free > total:
        raise media_error(DISK_USAGE_FAILED)
    if type(min_free_bytes) is not int or min_free_bytes < 0:
        raise media_error(INVALID_INPUT)
    if not isinstance(min_free_ratio, Decimal) or isinstance(min_free_ratio, bool):
        raise media_error(INVALID_INPUT)
    if not min_free_ratio.is_finite() or not (Decimal(0) <= min_free_ratio <= Decimal(1)):
        raise media_error(INVALID_INPUT)
    if free < min_free_bytes:
        return False
    return not (Decimal(free) / Decimal(total) < min_free_ratio)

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
    tmp = target.with_name(target.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _BINARY_FLAG, FILE_MODE)
        try:
            os.write(fd, bytes(data))
            os.fsync(fd)
        finally:
            os.close(fd)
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
