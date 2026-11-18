"""Phase 0 启动引导：目录 → 密钥（生成 + 校验）→ SQLite + 迁移。

只做骨架，不建业务表、不写业务记录、不初始化管理员、不启动调度器。
密钥在 ensure 之后必须通过生产规则校验（32 字节 + POSIX ``0400`` + 属主 app UID）；
校验失败立即阻止启动，且先于打开数据库。
失败时抛出的异常消息只含路径名/规则，绝不含密钥内容。

迁移完成后（安全时点）依次：fail-closed 解析运行参数 → 过期/已消费下载令牌
清理一次 → 过期媒体清理一次 → 崩溃遗留媒体清理一次（严格 ``.tmp-*`` 与无 DB
记录的孤儿文件）→ OAuth 会话安全 purge → 管理员会话清理 → 管理员初始化，最后
做导入暂存清理
``LocalImportStaging.purge()``：任一失败即 ``BootstrapError``，不静默启动。
本阶段**没有** OAuth/导入/媒体定时后台任务，媒体清理时机只有“启动一次 +
（未来 adapter）每次 ``store_result`` 前”。

``allow_non_posix=True`` 仅为本机（Windows）fake-data 单测显式放宽非 POSIX 主机
的权限校验；``app.main`` 绝不传入该参数，生产不存在静默放宽路径。
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app import db, migrate
from app.admin import initial as admin_initial
from app.admin import repository as admin_repository
from app.admin.models import utc_now as admin_utc_now
from app.config import Paths
from app.imports.models import ImportFailure
from app.imports.staging import LocalImportStaging
from app.logging import get_logger
from app.media.models import MediaStorageError
from app.media.models import utc_now as media_utc_now
from app.media.service import purge_expired_images
from app.oauth import repository as oauth_repository
from app.oauth.models import utc_now as oauth_utc_now
from app.runtime_settings.models import RuntimeSettingsError
from app.runtime_settings.service import RuntimeSettingsService
from app.security import aead as field_crypto
from app.security import keys as key_files

__all__ = ["BootstrapError", "BootstrapResult", "bootstrap"]

logger = get_logger("app.bootstrap")

DIR_MODE = 0o750
SECRETS_DIR_MODE = 0o700


class BootstrapError(RuntimeError):
    """引导失败（消息安全，不含密钥/凭据）。"""


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    paths: Paths
    field_key_path: Path
    created_keys: tuple[str, ...]
    applied_migrations: tuple[int, ...]
    current_version: int


def _ensure_dir(path: Path, mode: int) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BootstrapError(f"目录创建失败：{path.name}（{exc.strerror or 'error'}）") from None
    if os.name == "posix":
        try:
            os.chmod(path, mode)
        except OSError:
            # 权限收紧失败不致命（启动初始化已负责），但不静默改动其他属性
            logger.warning("目录权限设置失败：%s", path.name)


def bootstrap(
    paths: Paths,
    *,
    allow_non_posix: bool = False,
    uid: int | None = None,
    gid: int | None = None,
) -> BootstrapResult:
    for path in paths.required_dirs():
        mode = SECRETS_DIR_MODE if path == paths.secrets_dir else DIR_MODE
        _ensure_dir(path, mode)

    key_paths = key_files.key_paths(paths.secrets_dir)
    created: list[str] = []
    for name, key_path in key_paths.items():
        try:
            if key_files.ensure_key(key_path):
                created.append(name)
        except OSError as exc:
            raise BootstrapError(
                f"密钥文件生成失败：{key_path.name}（{exc.strerror or 'error'}）"
            ) from None
        # fail-fast：新建或已存在的密钥都必须符合生产规则。
        # load_key 只读取并校验，错误消息不含密钥内容。
        try:
            key_files.load_key(
                key_path,
                allow_non_posix=allow_non_posix,
                uid=uid,
                gid=gid,
            )
        except (key_files.KeyFileError, OSError) as exc:
            raise BootstrapError(f"密钥校验失败：{exc}") from None

    # fail-fast（先于任何 DB/迁移/首次写密文）：字段级 AEAD 后端必须已就绪。
    # 检查无文件/网络/日志副作用；错误消息不包含密钥或库内部细节。
    try:
        field_crypto.require_aead_backend()
    except field_crypto.AEADError:
        raise BootstrapError("字段加密后端不可用：cryptography AES-GCM 未就绪") from None

    try:
        conn = db.connect(paths.db_path)
    except Exception as exc:  # sqlite3.Error 等；消息里不含密钥
        raise BootstrapError(f"数据库打开失败：{paths.db_path.name}（{type(exc).__name__}）") from None

    try:
        applied = migrate.run_migrations(conn)
        current = migrate.state(conn).current_version
        # Phase 5B：先按 fail-closed 解析运行参数（已保存的非法值阻止启动），
        # 再依次执行一次过期媒体清理与一次崩溃遗留媒体清理；本阶段没有媒体
        # 定时后台任务。两步都先于其他清理，失败一律 fail-fast 阻止启动，
        # 错误消息固定，不包含路径、SQL、记录内容或运行参数值。
        try:
            RuntimeSettingsService(conn).resolve()
        except RuntimeSettingsError:
            raise BootstrapError("运行参数解析失败：已保存的设置值非法") from None
        try:
            purge_expired_images(
                conn, media_dir=paths.media_dir, now=media_utc_now()
            )
        except (MediaStorageError, sqlite3.Error, OSError):
            raise BootstrapError(
                "媒体清理失败：无法完成启动前的过期/遗留媒体清理"
            ) from None
        # 迁移完成后清理一次过期/已消费 OAuth 会话（无需 OAuth 已配置）。
        # 本阶段仍无 OAuth 后台调度；失败一律 fail-fast 阻止启动。
        try:
            oauth_repository.purge_sessions(conn, now=oauth_utc_now())
        except sqlite3.Error:
            raise BootstrapError(
                "OAuth 会话清理失败：无法完成启动前的过期会话清理"
            ) from None
        # Phase 4C：登录前/启动时的管理员会话安全清理，再确保唯一管理员。
        try:
            admin_repository.purge_expired_sessions(conn, now=admin_utc_now())
        except sqlite3.Error:
            raise BootstrapError(
                "管理员会话清理失败：无法完成启动前的过期会话清理"
            ) from None
        # 历史账号的 email_hint 可能为空；启动时按单账号解密一次掩码回填。
        # 失败不阻止启动，也不记录任何邮箱/凭据值。
        try:
            from app.accounts.service import AccountService
            from app.security.aead import FieldCipher

            AccountService(
                conn,
                FieldCipher.from_secrets_dir(
                    paths.secrets_dir,
                    allow_non_posix=allow_non_posix,
                    uid=uid,
                    gid=gid,
                ),
            ).backfill_email_hints()
        except Exception:
            pass
        try:
            admin_result = admin_initial.ensure_initial_admin(
                conn,
                path=paths.admin_initial_password_path,
                allow_non_posix=allow_non_posix,
                uid=uid,
            )
        except Exception:
            # 固定安全消息：不转发路径、文件内容、密码或 SQLite 文本。
            raise BootstrapError("管理员初始化失败") from None
        if (
            admin_result.created_password_file
            or admin_result.used_existing_password_file
        ):
            # 只在“新建文件”或“复用既有文件完成初始化”时记录**固定文件路径**，
            # 绝不记录文件内容/密码值；目录 fsync 失败后重试的运维可据此定位。
            logger.info(
                "管理员初始化完成：初始密码文件=%s",
                paths.admin_initial_password_path,
            )
    except migrate.MigrationError as exc:
        raise BootstrapError(str(exc)) from None
    finally:
        conn.close()

    # 启动时清理一次导入暂存（连同每次 ``stage`` 前清理；本阶段**无**定时调度）。
    # 失败一律 fail-fast 阻止启动，不静默忽略。
    try:
        LocalImportStaging(paths.media_tmp_dir).purge()
    except ImportFailure:
        raise BootstrapError(
            "导入暂存清理失败：无法完成启动前的过期暂存清理"
        ) from None
    except OSError:
        raise BootstrapError(
            "导入暂存清理失败：无法完成启动前的过期暂存清理"
        ) from None

    logger.info(
        "bootstrap 完成：目录=%d 密钥新建=%d 迁移应用=%d 当前版本=%d",
        len(paths.required_dirs()),
        len(created),
        len(applied),
        current,
    )
    return BootstrapResult(
        paths=paths,
        field_key_path=key_paths["field_encryption"],
        created_keys=tuple(created),
        applied_migrations=applied,
        current_version=current,
    )
