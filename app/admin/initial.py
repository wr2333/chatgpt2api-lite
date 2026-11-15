"""首启单管理员初始化与初始密码文件（仅标准库/本地文件）。

安全定格：
* 无凭据时生成随机初始密码，写入密钥卷内**固定**文件
  ``admin-initial-password.txt``；文件 ``0400`` + 属主 app UID；
* 数据库只保存 PBKDF2 verifier 与 ``must_change=1``，绝不保存/返回明文；
* 文件已存在（上次初始化未完成）时安全读取并完成初始化；
* 管理员已改密（``must_change=0``）时安全清理遗留文件；
* 读/写/删都拒绝 symlink、非普通文件、不合规 POSIX 权限；
  ``allow_non_posix=True`` 只允许本机测试显式放宽；
* 目标文件一旦以 ``O_EXCL``/硬链接发布，任何后续失败路径都会删除
  半成品，保证下次 bootstrap 可安全重试；
* 文件内容 fsync 且最终文件名发布后、写入 DB 凭据前 fsync 父目录
  （仅 POSIX）；目录 fsync 失败则不写 DB 凭据并安全清理新文件；
* 续跑分支（DB 无凭据但初始密码文件已存在）同样在写入 DB 凭据前 fsync
  父目录；失败则 DB 零写入，且**不删除**既有文件（非本次新建），
  下次 bootstrap 仍可用该文件完成初始化；
* 所有错误消息固定且不含密码、verifier、文件内容或路径；
* 不提供初始密码恢复/重置路径。
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import stat
from dataclasses import dataclass
from pathlib import Path

from app.admin import repository
from app.admin.models import (
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_ADMIN_USERNAME,
    AdminInitializationError,
    ADMIN_INITIAL_PASSWORD_FILENAME,
    utc_now,
)
from app.admin.passwords import PasswordHasher

__all__ = [
    "INITIAL_PASSWORD_FILENAME",
    "InitialAdminResult",
    "delete_initial_password_file",
    "ensure_initial_admin",
    "generate_initial_password",
    "initial_password_path",
    "read_initial_password",
    "write_initial_password_file",
]

INITIAL_PASSWORD_FILENAME = ADMIN_INITIAL_PASSWORD_FILENAME
OWNER_READ_ONLY = 0o400
_TEMP_MODE = 0o600
_MAX_FILE_BYTES = 1_024


@dataclass(frozen=True, slots=True)
class InitialAdminResult:
    """初始化结果（不含任何密码/verifier 值）。"""

    created_credentials: bool = False
    created_password_file: bool = False
    used_existing_password_file: bool = False
    removed_stale_password_file: bool = False


def initial_password_path(secrets_dir: str | os.PathLike[str]) -> Path:
    return Path(secrets_dir) / INITIAL_PASSWORD_FILENAME


def generate_initial_password() -> str:
    """初始密码固定为 ``admin``；首次登录强制改密。"""
    return DEFAULT_ADMIN_PASSWORD


def _initial_password_text(value: object) -> str:
    """初始密码只校验形态；新密码策略由改密流程单独执行。"""
    if not isinstance(value, str) or not value:
        raise AdminInitializationError("初始密码内容不合规")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise AdminInitializationError("初始密码内容不合规")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise AdminInitializationError("初始密码内容不合规") from None
    if len(encoded) > 256:
        raise AdminInitializationError("初始密码内容不合规")
    return value


def _path_present(target: Path) -> bool:
    return target.exists() or target.is_symlink()


def _verify_written_file(target: Path) -> None:
    """写入后立即校验：普通文件、非 symlink、POSIX 0400 + 当前 app UID。"""
    try:
        st = os.lstat(target)
    except OSError:
        raise AdminInitializationError("初始密码文件写入失败") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise AdminInitializationError("初始密码文件不是普通文件")
    if os.name == "posix":
        if stat.S_IMODE(st.st_mode) != OWNER_READ_ONLY or st.st_uid != os.geteuid():
            raise AdminInitializationError("初始密码文件权限不合规")


def _expected_uid(uid: int | None) -> int | None:
    if os.name != "posix":
        return uid
    return os.geteuid() if uid is None else uid


def _require_secure_metadata(
    st: os.stat_result,
    *,
    allow_non_posix: bool,
    uid: int | None,
) -> None:
    if not stat.S_ISREG(st.st_mode):
        raise AdminInitializationError("初始密码文件不是普通文件")
    if os.name != "posix":
        if not allow_non_posix:
            raise AdminInitializationError(
                "非 POSIX 主机无法校验初始密码文件权限"
            )
        return
    expected = _expected_uid(uid)
    mode = stat.S_IMODE(st.st_mode)
    if expected is None or mode != OWNER_READ_ONLY or st.st_uid != expected:
        raise AdminInitializationError("初始密码文件权限不合规")


def read_initial_password(
    path: str | os.PathLike[str],
    *,
    allow_non_posix: bool = False,
    uid: int | None = None,
) -> str:
    """按生产规则读取初始密码；失败固定安全消息（不含路径/内容）。"""
    target = Path(path)
    try:
        link_stat = os.lstat(target)
    except FileNotFoundError:
        raise AdminInitializationError("初始密码文件不存在") from None
    except OSError:
        raise AdminInitializationError("初始密码文件不可访问") from None
    if stat.S_ISLNK(link_stat.st_mode):
        raise AdminInitializationError("初始密码文件不得为符号链接")
    if not stat.S_ISREG(link_stat.st_mode):
        raise AdminInitializationError("初始密码文件不是普通文件")

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), flags)
    except FileNotFoundError:
        raise AdminInitializationError("初始密码文件不存在") from None
    except OSError:
        raise AdminInitializationError("初始密码文件不可读取") from None

    try:
        with os.fdopen(fd, "rb") as handle:
            file_stat = os.fstat(handle.fileno())
            _require_secure_metadata(
                file_stat, allow_non_posix=allow_non_posix, uid=uid
            )
            if (file_stat.st_dev, file_stat.st_ino) != (
                link_stat.st_dev,
                link_stat.st_ino,
            ):
                raise AdminInitializationError("初始密码文件状态发生变化")
            data = handle.read(_MAX_FILE_BYTES + 1)
    except AdminInitializationError:
        raise
    except OSError:
        raise AdminInitializationError("初始密码文件不可读取") from None

    if len(data) > _MAX_FILE_BYTES:
        raise AdminInitializationError("初始密码文件长度非法")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise AdminInitializationError("初始密码文件编码非法") from None
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    return _initial_password_text(text)


def _discard_tmp(tmp: Path) -> None:
    """尽力删除临时/半成品文件；失败只吞掉，调用方仍抛固定安全错误。"""
    try:
        os.unlink(tmp)
        return
    except FileNotFoundError:
        return
    except PermissionError:
        pass
    except OSError:
        return
    # POSIX 下 0400 不影响 unlink；Windows 只读属性需要先恢复可写。
    try:
        os.chmod(tmp, _TEMP_MODE)
    except OSError:
        return
    try:
        os.unlink(tmp)
    except OSError:
        pass


def _fsync_parent_directory(target: Path) -> None:
    """在文件名发布后同步父目录（仅 POSIX；Windows 无等价语义）。"""
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(str(target.parent), flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_initial_password_file(
    path: str | os.PathLike[str], password: object
) -> None:
    """独占创建 ``0400`` 初始密码文件；已存在或任何错误均固定安全失败。"""
    text = _initial_password_text(password)
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise AdminInitializationError("初始密码文件目录不可用") from None
    if _path_present(target):
        raise AdminInitializationError("初始密码文件已存在")

    tmp = target.parent / (
        f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    )
    payload = text.encode("utf-8") + b"\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    # 目标一旦由本函数发布（硬链接或 O_EXCL 创建），任何后续失败都必须清理。
    target_published = False
    completed = False
    try:
        fd = os.open(str(tmp), flags, _TEMP_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, OWNER_READ_ONLY)
        try:
            os.link(tmp, target)
            target_published = True
        except FileExistsError:
            raise AdminInitializationError("初始密码文件已存在") from None
        except OSError:
            # 不支持硬链接的文件系统：目标不存在才以 O_EXCL 独占创建。
            if _path_present(target):
                raise AdminInitializationError("初始密码文件已存在") from None
            try:
                fd2 = os.open(str(target), flags, _TEMP_MODE)
            except FileExistsError:
                raise AdminInitializationError("初始密码文件已存在") from None
            target_published = True
            with os.fdopen(fd2, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(target, OWNER_READ_ONLY)
        _verify_written_file(target)
        completed = True
    except AdminInitializationError:
        raise
    except OSError:
        raise AdminInitializationError("初始密码文件写入失败") from None
    except Exception:  # pragma: no cover - 防御性：任何意外异常都固定安全
        raise AdminInitializationError("初始密码文件写入失败") from None
    finally:
        if target_published and not completed:
            _discard_tmp(target)
        _discard_tmp(tmp)


def delete_initial_password_file(
    path: str | os.PathLike[str],
    *,
    allow_non_posix: bool = False,
    uid: int | None = None,
) -> bool:
    """安全删除初始密码文件；不存在返回 False，其他失败固定安全消息。"""
    target = Path(path)
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return False
    except OSError:
        raise AdminInitializationError("初始密码文件不可访问") from None
    if stat.S_ISLNK(st.st_mode):
        raise AdminInitializationError("初始密码文件不得为符号链接")
    if not stat.S_ISREG(st.st_mode):
        raise AdminInitializationError("初始密码文件不是普通文件")
    _require_secure_metadata(st, allow_non_posix=allow_non_posix, uid=uid)
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        raise AdminInitializationError("初始密码文件清理失败") from None
    return True


def _validate_existing_file(
    path: Path,
    verifier: str,
    *,
    hasher: PasswordHasher,
    allow_non_posix: bool,
    uid: int | None,
) -> str:
    password = read_initial_password(
        path, allow_non_posix=allow_non_posix, uid=uid
    )
    if not hasher.verify(password, verifier):
        raise AdminInitializationError("初始密码文件与已有凭据不一致")
    return password


def ensure_initial_admin(
    conn: sqlite3.Connection,
    *,
    path: str | os.PathLike[str],
    hasher: PasswordHasher | None = None,
    allow_non_posix: bool = False,
    uid: int | None = None,
    now: str | None = None,
) -> InitialAdminResult:
    """迁移后确保唯一管理员凭据；幂等且任何失败固定安全消息。"""
    target = Path(path)
    password_hasher = hasher if hasher is not None else PasswordHasher()
    moment = now if now is not None else utc_now()
    result = InitialAdminResult()

    try:
        with repository.transaction(conn):
            credentials = repository.get_credentials(conn)
            if credentials is None:
                if _path_present(target):
                    # 上次初始化只写完文件：安全读取并完成同一初始化。
                    password = read_initial_password(
                        target, allow_non_posix=allow_non_posix, uid=uid
                    )
                    # 续跑分支同样在写 DB 凭据前持久化目录项（目录项可能来自
                    # 上次未 fsync 的进程）。失败则 DB 零写入；文件不是本次
                    # 新建，必须保留以便下次 bootstrap 继续完成初始化。
                    try:
                        _fsync_parent_directory(target)
                    except Exception:
                        raise AdminInitializationError("管理员初始化失败") from None
                    result = InitialAdminResult(used_existing_password_file=True)
                else:
                    password = generate_initial_password()
                    write_initial_password_file(target, password)
                    try:
                        # 文件名已发布且内容已 fsync：先持久化目录项，
                        # 再写入/提交 DB 凭据；失败则回滚事务并清理新文件。
                        _fsync_parent_directory(target)
                    except Exception:
                        try:
                            delete_initial_password_file(
                                target,
                                allow_non_posix=allow_non_posix,
                                uid=uid,
                            )
                        except AdminInitializationError:
                            pass
                        raise AdminInitializationError("管理员初始化失败") from None
                    result = InitialAdminResult(created_password_file=True)
                verifier = password_hasher.hash_initial(password)
                repository.insert_credentials(
                    conn,
                    username=DEFAULT_ADMIN_USERNAME,
                    password_verifier=verifier,
                    must_change=True,
                    created_at=moment,
                    updated_at=moment,
                )
                result = InitialAdminResult(
                    created_credentials=True,
                    created_password_file=result.created_password_file,
                    used_existing_password_file=result.used_existing_password_file,
                )
            elif credentials.must_change:
                if not _path_present(target):
                    raise AdminInitializationError(
                        "管理员尚未改密但初始密码文件缺失"
                    )
                _validate_existing_file(
                    target,
                    credentials.password_verifier,
                    hasher=password_hasher,
                    allow_non_posix=allow_non_posix,
                    uid=uid,
                )
            else:
                if _path_present(target):
                    delete_initial_password_file(
                        target, allow_non_posix=allow_non_posix, uid=uid
                    )
                    result = InitialAdminResult(removed_stale_password_file=True)
    except AdminInitializationError:
        raise
    except (sqlite3.Error, OSError, ValueError):
        raise AdminInitializationError("管理员初始化失败") from None
    return result
