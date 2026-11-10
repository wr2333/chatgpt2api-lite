"""密钥文件管理（Phase 0）。

约定（与实施计划 §9 一致）：

* 两个 32 字节随机密钥：``field-encryption.key``（字段级 AEAD）、
  ``media-signing.key``（媒体签名 URL）；
* **只在文件不存在时生成**；已存在的文件（例如管理员提供的）不改内容；
* 生成后权限落为 ``0400``（属主只读）；
* 生产加载规则**只有一条**：``0400`` 且属主 = app 运行 UID；
  其他任何权限/属主（含 ``0440``/``0644``/``0664``/``o+r``/组可读）一律判不合规；
* 非 POSIX 主机（本地 Windows 开发）默认**拒绝**加载；测试必须显式
  ``allow_non_posix=True``，生产环境不存在静默放宽路径；
* 任何异常/日志都不包含密钥字节。
"""

from __future__ import annotations

import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "FIELD_ENCRYPTION_KEY",
    "MEDIA_SIGNING_KEY",
    "KEY_FILENAMES",
    "KEY_LENGTH",
    "OWNER_READ_ONLY",
    "KeyFileError",
    "KeyLengthError",
    "KeyMissingError",
    "KeyPermissionError",
    "KeyReport",
    "ensure_key",
    "ensure_keys",
    "inspect_key",
    "key_paths",
    "load_key",
    "load_field_encryption_key",
    "load_media_signing_key",
    "permission_allowed",
]

KEY_LENGTH = 32
FIELD_ENCRYPTION_KEY = "field-encryption.key"
MEDIA_SIGNING_KEY = "media-signing.key"
KEY_FILENAMES = (FIELD_ENCRYPTION_KEY, MEDIA_SIGNING_KEY)

OWNER_READ_ONLY = 0o400


class KeyFileError(RuntimeError):
    """密钥文件错误。消息只含文件名与规则，不含密钥内容。"""


class KeyMissingError(KeyFileError):
    """密钥文件不存在。"""


class KeyPermissionError(KeyFileError):
    """密钥文件权限/属主不合规或主机无法校验。"""


class KeyLengthError(KeyFileError):
    """密钥长度不是 32 字节。"""


@dataclass(frozen=True, slots=True)
class KeyReport:
    """面向就绪检查的无异常结果（不含密钥字节）。"""

    name: str
    exists: bool
    length_ok: bool
    permission_ok: bool
    detail: str

    @property
    def ok(self) -> bool:
        return self.exists and self.length_ok and self.permission_ok


def key_paths(secrets_dir: str | os.PathLike[str]) -> dict[str, Path]:
    root = Path(secrets_dir)
    return {
        "field_encryption": root / FIELD_ENCRYPTION_KEY,
        "media_signing": root / MEDIA_SIGNING_KEY,
    }


def permission_allowed(
    perm: int,
    file_uid: int,
    file_gid: int,
    *,
    uid: int,
    gid: int | None = None,
) -> bool:
    """§9 权限判定（纯函数，便于单测）：只接受 ``0400`` + 属主 = app UID。

    ``gid`` 参数仅为调用方兼容保留，不参与判定（不再接受组读模式）。
    """
    del file_gid, gid
    bits = perm & 0o7777
    return bits == OWNER_READ_ONLY and file_uid == uid


def ensure_key(
    path: str | os.PathLike[str],
    *,
    key_length: int = KEY_LENGTH,
) -> bool:
    """文件不存在时原子生成密钥；返回是否新建。

    实现：先写同目录临时文件（``O_EXCL``）→ ``fsync`` → ``chmod 0400`` →
    ``os.link`` 到目标（已存在则失败且不覆盖）→ 删除临时文件。
    不支持硬链接的文件系统退回到「目标不存在才 replace」。
    """
    target = Path(path)
    if target.exists():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)

    tmp = target.parent / f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(str(tmp), flags, 0o600)
    created_target = False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(secrets.token_bytes(key_length))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, OWNER_READ_ONLY)
        try:
            os.link(tmp, target)
            created_target = True
        except FileExistsError:
            return False
        except OSError:
            if target.exists():
                return False
            os.replace(tmp, target)
            created_target = True
        return created_target
    finally:
        _discard_tmp(tmp)


def _discard_tmp(tmp: Path) -> None:
    """删除临时文件；Windows 上 0400 文件需先去掉只读属性。"""
    try:
        tmp.unlink()
    except FileNotFoundError:
        return
    except PermissionError:
        try:
            os.chmod(tmp, 0o600)
            tmp.unlink()
        except OSError:
            pass
    except OSError:
        pass


def ensure_keys(secrets_dir: str | os.PathLike[str]) -> dict[str, Path]:
    """确保两把密钥存在，返回路径（不读取、不打印内容）。"""
    paths = key_paths(secrets_dir)
    for path in paths.values():
        ensure_key(path)
    return paths


def _stat_file(path: Path) -> os.stat_result:
    try:
        return path.stat()
    except FileNotFoundError:
        raise KeyMissingError(f"密钥文件不存在：{path.name}") from None


def _resolve_ids(uid: int | None, gid: int | None) -> tuple[int, int]:
    if os.name != "posix":
        return (uid if uid is not None else -1, gid if gid is not None else -1)
    return (
        os.geteuid() if uid is None else uid,
        os.getegid() if gid is None else gid,
    )


def load_key(
    path: str | os.PathLike[str],
    *,
    key_length: int = KEY_LENGTH,
    allow_non_posix: bool = False,
    uid: int | None = None,
    gid: int | None = None,
) -> bytes:
    """按生产规则校验并读取密钥；失败抛 :class:`KeyFileError` 子类。"""
    target = Path(path)
    st = _stat_file(target)
    if not stat.S_ISREG(st.st_mode):
        raise KeyFileError(f"密钥路径不是普通文件：{target.name}")

    if os.name != "posix" and not allow_non_posix:
        raise KeyPermissionError(
            "非 POSIX 主机无法校验密钥文件权限；仅测试可显式传入 allow_non_posix=True"
        )

    expected_uid, expected_gid = _resolve_ids(uid, gid)
    if os.name == "posix" and not permission_allowed(
        stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, uid=expected_uid, gid=expected_gid
    ):
        raise KeyPermissionError(
            "密钥文件权限不合规（需 0400 且属主为 app 运行 UID，组与其他用户均不可读）"
        )

    data = target.read_bytes()
    if len(data) != key_length:
        raise KeyLengthError(f"密钥长度非法（期望 {key_length} 字节）：{target.name}")
    return data


def load_field_encryption_key(
    secrets_dir: str | os.PathLike[str], **kwargs: object
) -> bytes:
    return load_key(key_paths(secrets_dir)["field_encryption"], **kwargs)  # type: ignore[arg-type]


def load_media_signing_key(secrets_dir: str | os.PathLike[str], **kwargs: object) -> bytes:
    return load_key(key_paths(secrets_dir)["media_signing"], **kwargs)  # type: ignore[arg-type]


def inspect_key(
    path: str | os.PathLike[str],
    *,
    key_length: int = KEY_LENGTH,
    uid: int | None = None,
    gid: int | None = None,
) -> KeyReport:
    """就绪检查用：不抛异常、不返回密钥内容。"""
    target = Path(path)
    try:
        st = target.stat()
    except FileNotFoundError:
        return KeyReport(target.name, False, False, False, "文件不存在")
    except OSError:
        return KeyReport(target.name, False, False, False, "文件不可访问")

    if not stat.S_ISREG(st.st_mode):
        return KeyReport(target.name, True, False, False, "不是普通文件")

    try:
        size = st.st_size
        length_ok = size == key_length
    except OSError:
        length_ok = False

    if os.name != "posix":
        return KeyReport(target.name, True, length_ok, False, "非 POSIX 主机无法校验权限")

    expected_uid, expected_gid = _resolve_ids(uid, gid)
    perm = stat.S_IMODE(st.st_mode)
    permitted = permission_allowed(perm, st.st_uid, st.st_gid, uid=expected_uid, gid=expected_gid)
    detail = "权限合规" if permitted else f"权限不合规（{perm:04o}）"
    return KeyReport(target.name, True, length_ok, permitted, detail)
