"""本地导入暂存区：``<media_tmp_dir>/imports`` 下的随机不透明文件。

安全约束：

* 文件名是 32 位小写十六进制随机 ID，**不接受**原始文件名/扩展名；
* 文件权限固定 ``0600``，目录权限固定 ``0700``（POSIX）；
* 单文件严格不超过 8 MiB（可调小），超限立即删除半成品；
* **总容量硬上限 32 MiB**（``MAX_STAGING_TOTAL_BYTES``，只允许调小）：
  ``stage`` 前先清理过期普通文件、统计 imports 目录当前普通文件总大小，
  写入过程中也保证“现有 + 本次”不超限，超限安全失败并删除半成品；
* read/remove/cancel/purge 只接受白名单 ID，永不拼接任意路径，永不跟随
  符号链接或目录，不能越出 imports 目录；
* TTL 固定默认 3600 秒（可调小），只清理 imports 目录内的普通文件；
  ``read`` 遇到已过 TTL 的文件先删除再返回固定 ``staged_not_found``；
* 清理时机：**启动（bootstrap）一次 + 每次 ``stage`` 前**；本阶段**没有**
  定时后台任务，不声称已实现定时调度；
* 公共对象与异常消息不显示真实文件路径或文件内容。
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final

from app.imports.models import (
    DEFAULT_LIMITS,
    DEFAULT_STAGING_TTL_SECONDS,
    ERROR_INVALID_OPAQUE_ID,
    ERROR_STAGED_IO,
    ERROR_STAGED_NOT_FOUND,
    ERROR_STAGING_FULL,
    ERROR_STAGING_PATH_INVALID,
    ERROR_TOO_LARGE,
    MAX_STAGING_TOTAL_BYTES,
    MAX_STAGING_TTL_SECONDS,
    ImportFailure,
    ImportLimits,
)

__all__ = [
    "IMPORTS_DIRNAME",
    "LocalImportStaging",
    "MAX_STAGING_TOTAL_BYTES",
    "STAGED_FILE_MODE",
    "StagedImport",
]

IMPORTS_DIRNAME: Final = "imports"
STAGED_FILE_MODE: Final = 0o600
STAGED_DIR_MODE: Final = 0o700
_OPAQUE_ID_RE: Final = re.compile(r"^[0-9a-f]{32}$")
_CHUNK_BYTES: Final = 64 * 1024
_O_NOFOLLOW: Final = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY: Final = getattr(os, "O_BINARY", 0)
# 必须原样传播、不被改写成固定安全错误的中断类异常。
_PASSTHROUGH_EXCEPTIONS: Final = (KeyboardInterrupt, SystemExit, asyncio.CancelledError)


@dataclass(frozen=True, slots=True)
class StagedImport:
    """公开句柄：只有不透明 ID、大小与创建时间，没有真实路径。"""

    opaque_id: str
    size: int
    created_at: float

    def __post_init__(self) -> None:
        if not isinstance(self.opaque_id, str) or not _OPAQUE_ID_RE.fullmatch(
            self.opaque_id
        ):
            raise ValueError("opaque_id 必须是 32 位小写十六进制")
        if type(self.size) is not int or self.size < 0:
            raise ValueError("size 必须是非负整数")
        if type(self.created_at) not in (int, float):
            raise ValueError("created_at 必须是数值")

    def __repr__(self) -> str:
        return (
            f"StagedImport(opaque_id={self.opaque_id!r}, size={self.size}, "
            f"created_at={self.created_at!r})"
        )


def _silent_unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


class LocalImportStaging:
    """受限本地暂存区；路径只保存在私有的 ``_root``，不在公共 repr/错误中。"""

    __slots__ = ("_limits", "_max_total_bytes", "_root", "_ttl_seconds")

    def __init__(
        self,
        media_tmp_dir: str | os.PathLike[str],
        *,
        limits: ImportLimits = DEFAULT_LIMITS,
        ttl_seconds: int = DEFAULT_STAGING_TTL_SECONDS,
        max_total_bytes: int = MAX_STAGING_TOTAL_BYTES,
    ) -> None:
        if not isinstance(limits, ImportLimits):
            raise ValueError("limits 必须是 ImportLimits")
        if (
            type(ttl_seconds) is not int
            or not 1 <= ttl_seconds <= MAX_STAGING_TTL_SECONDS
        ):
            raise ValueError(f"ttl_seconds 必须是 1..{MAX_STAGING_TTL_SECONDS} 的整数")
        if (
            type(max_total_bytes) is not int
            or not 1 <= max_total_bytes <= MAX_STAGING_TOTAL_BYTES
        ):
            raise ValueError(
                f"max_total_bytes 必须是 1..{MAX_STAGING_TOTAL_BYTES} 的整数"
            )
        if not isinstance(media_tmp_dir, (str, os.PathLike)):
            raise ValueError("media_tmp_dir 必须是路径")
        self._limits = limits
        self._ttl_seconds = ttl_seconds
        self._max_total_bytes = max_total_bytes
        self._root = Path(media_tmp_dir) / IMPORTS_DIRNAME
        try:
            self._root.mkdir(parents=True, exist_ok=True, mode=STAGED_DIR_MODE)
            info = os.lstat(self._root)
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        if not stat.S_ISDIR(info.st_mode):
            raise ImportFailure(ERROR_STAGING_PATH_INVALID)
        if os.name == "posix":
            try:
                os.chmod(self._root, STAGED_DIR_MODE)
            except OSError:
                raise ImportFailure(ERROR_STAGED_IO) from None

    def __repr__(self) -> str:
        return (
            f"LocalImportStaging(ttl_seconds={self._ttl_seconds}, "
            f"max_bytes={self._limits.max_bytes}, "
            f"max_total_bytes={self._max_total_bytes})"
        )

    @property
    def ttl_seconds(self) -> int:
        return self._ttl_seconds

    @property
    def max_total_bytes(self) -> int:
        return self._max_total_bytes

    def _target(self, staged: StagedImport | str) -> tuple[str, Path]:
        opaque_id = staged.opaque_id if isinstance(staged, StagedImport) else staged
        if not isinstance(opaque_id, str) or _OPAQUE_ID_RE.fullmatch(opaque_id) is None:
            raise ImportFailure(ERROR_INVALID_OPAQUE_ID)
        path = self._root / opaque_id
        if path.parent != self._root:
            raise ImportFailure(ERROR_INVALID_OPAQUE_ID)
        return opaque_id, path

    def _stat_regular(self, path: Path) -> os.stat_result | None:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        if not stat.S_ISREG(info.st_mode):
            # symlink / 目录等一律不跟随。
            raise ImportFailure(ERROR_STAGING_PATH_INVALID)
        return info

    def stage(self, data: bytes | bytearray | memoryview | BinaryIO) -> StagedImport:
        """写入一份暂存副本；bytes 或 BinaryIO，严格受限。

        写入前先清理过期普通文件并统计目录当前普通文件总字节数；单文件上限
        与目录总容量上限（“现有 + 本次”）在写入过程中持续校验，超限即安全
        失败并删除半成品。任何异常都会删除半成品：``KeyboardInterrupt`` /
        ``SystemExit`` / ``asyncio.CancelledError`` 清理后**原样传播**，其余
        异常映射为固定安全错误（不泄露读端/底层异常文本）。
        """
        if isinstance(data, (bytes, bytearray, memoryview)):
            raw = bytes(data)
            if len(raw) > self._limits.max_bytes:
                raise ImportFailure(ERROR_TOO_LARGE)
            if len(raw) > self._max_total_bytes:
                raise ImportFailure(ERROR_STAGING_FULL)
            reader: BinaryIO | None = None
        else:
            raw = b""
            reader = data  # type: ignore[assignment]
            if not callable(getattr(reader, "read", None)):
                raise ImportFailure(ERROR_STAGED_IO)

        # 清理时机：启动一次 + 每次暂存前（本阶段无定时后台任务）。
        self.purge()
        current_total = self._regular_file_bytes()
        if reader is None and current_total + len(raw) > self._max_total_bytes:
            raise ImportFailure(ERROR_STAGING_FULL)

        opaque_id = secrets.token_hex(16)
        path = self._root / opaque_id
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY
        fd: int | None = None
        written = 0
        try:
            fd = os.open(path, flags, STAGED_FILE_MODE)
            with os.fdopen(fd, "wb") as handle:
                fd = None
                if reader is None:
                    handle.write(raw)
                    written = len(raw)
                else:
                    while True:
                        chunk = reader.read(_CHUNK_BYTES)
                        if not isinstance(chunk, (bytes, bytearray, memoryview)):
                            raise ImportFailure(ERROR_STAGED_IO)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > self._limits.max_bytes:
                            raise ImportFailure(ERROR_TOO_LARGE)
                        if current_total + written > self._max_total_bytes:
                            raise ImportFailure(ERROR_STAGING_FULL)
                        handle.write(chunk)
                handle.flush()
            if os.name == "posix":
                os.chmod(path, STAGED_FILE_MODE)
            return StagedImport(
                opaque_id=opaque_id, size=written, created_at=time.time()
            )
        except ImportFailure:
            _silent_unlink(path)
            raise
        except _PASSTHROUGH_EXCEPTIONS:
            # 取消/中断：先删除半成品，再原样传播（不改写异常）。
            _silent_unlink(path)
            raise
        except OSError:
            _silent_unlink(path)
            raise ImportFailure(ERROR_STAGED_IO) from None
        except BaseException:
            # 读取端/其他异常同样只返回固定安全错误，不包含原始异常文本。
            _silent_unlink(path)
            raise ImportFailure(ERROR_STAGED_IO) from None
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _regular_file_bytes(self) -> int:
        """统计 imports 目录内普通文件总字节数；跳过符号链接/目录/未知名。

        只扫描 imports 目录本身，不递归、不跟随链接；统计失败安全报错。
        """
        total = 0
        try:
            entries = list(os.scandir(self._root))
        except FileNotFoundError:
            return 0
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                total += entry.stat(follow_symlinks=False).st_size
            except FileNotFoundError:
                continue
            except OSError:
                raise ImportFailure(ERROR_STAGED_IO) from None
        return total

    def exists(self, staged: StagedImport | str) -> bool:
        _, path = self._target(staged)
        try:
            info = os.lstat(path)
        except OSError:
            return False
        return stat.S_ISREG(info.st_mode)

    def read(self, staged: StagedImport | str) -> bytes:
        """按白名单 ID 读取；不跟随符号链接，不越界。

        已过 TTL 的文件先删除（尽力），再返回固定 ``staged_not_found``；
        删除本身失败则只返回固定 ``staged_io_error``。
        """
        _, path = self._target(staged)
        info = self._stat_regular(path)
        if info is None:
            raise ImportFailure(ERROR_STAGED_NOT_FOUND)
        if info.st_mtime <= time.time() - self._ttl_seconds:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError:
                raise ImportFailure(ERROR_STAGED_IO) from None
            raise ImportFailure(ERROR_STAGED_NOT_FOUND)
        if info.st_size > self._limits.max_bytes:
            raise ImportFailure(ERROR_TOO_LARGE)
        flags = os.O_RDONLY | _O_NOFOLLOW | _O_BINARY
        try:
            fd = os.open(path, flags)
        except FileNotFoundError:
            raise ImportFailure(ERROR_STAGED_NOT_FOUND) from None
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        try:
            with os.fdopen(fd, "rb") as handle:
                payload = handle.read(self._limits.max_bytes + 1)
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        if len(payload) > self._limits.max_bytes:
            raise ImportFailure(ERROR_TOO_LARGE)
        return payload

    def remove(self, staged: StagedImport | str) -> bool:
        """删除普通文件；不存在/非普通文件返回 False（不跟随目录）。"""
        _, path = self._target(staged)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        if not stat.S_ISREG(info.st_mode):
            return False
        try:
            os.unlink(path)
        except FileNotFoundError:
            return False
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        return True

    def cancel(self, staged: StagedImport | str) -> bool:
        """取消语义与 remove 相同（无残留）；失败同样安全报错。"""
        return self.remove(staged)

    def purge(self, now: float | None = None) -> int:
        """清理 imports 目录内超过 TTL 的普通文件；返回删除数量。

        调用时机固定为：bootstrap 启动一次 + 每次 ``stage`` 前。本阶段没有
        定时后台任务，不能声称已实现定期调度。
        """
        current = time.time() if now is None else now
        if type(current) not in (int, float):
            raise ValueError("now 必须是数值")
        cutoff = current - self._ttl_seconds
        removed = 0
        try:
            entries = list(os.scandir(self._root))
        except OSError:
            raise ImportFailure(ERROR_STAGED_IO) from None
        for entry in entries:
            if _OPAQUE_ID_RE.fullmatch(entry.name) is None:
                continue
            try:
                if entry.is_symlink():
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
                if info.st_mtime > cutoff:
                    continue
                os.unlink(entry.path)
                removed += 1
            except FileNotFoundError:
                continue
            except OSError:
                raise ImportFailure(ERROR_STAGED_IO) from None
        return removed
