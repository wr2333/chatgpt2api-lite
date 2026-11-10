"""容器内 exec 型就绪检查：``python -m app.readiness``。

约束（Phase 0）：

* 不监听任何 HTTP 端口，不注册应用路由；
* **不生成密钥**、不执行迁移、不写业务记录；
* **完全无副作用**：目录只做访问/权限位检查（不创建/删除 probe 文件），
  迁移状态读取走显式只读模式（不执行任何 DDL）；
* 只输出安全摘要（文件名/检查项/结论），不输出任何密钥、凭据或数据库内容；
* 成功退出码 0，失败非 0。
"""

from __future__ import annotations

import os
import sqlite3
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app import db, migrate
from app.config import (
    DEFAULT_APP_GID,
    DEFAULT_APP_UID,
    ConfigError,
    Paths,
    load_paths,
    positive_int,
)
from app.security import keys as key_files

__all__ = ["Check", "main", "run_checks"]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    ok: bool
    detail: str


def _check_dir_access(directory: Path) -> tuple[bool, str]:
    """无写入检查：只验证目录存在、可访问且权限位含写项，不创建任何文件。"""
    try:
        st = directory.stat()
    except FileNotFoundError:
        return False, f"{directory.name} 不存在"
    except OSError:
        return False, f"{directory.name} 不可访问"
    if not stat.S_ISDIR(st.st_mode):
        return False, f"{directory.name} 不是目录"
    if not os.access(directory, os.W_OK | os.X_OK):
        return False, f"{directory.name} 无写权限"
    if os.name == "posix" and not (stat.S_IMODE(st.st_mode) & 0o222):
        # root 下 os.access 恒真；权限位必须也含写项才能判定可写
        return False, f"{directory.name} 权限位无写项"
    return True, f"{directory.name} 可写"


def check_directories(paths: Paths) -> list[Check]:
    checks: list[Check] = []
    for directory in paths.writable_dirs():
        ok, detail = _check_dir_access(directory)
        checks.append(Check(f"dir:{directory.name}", ok, detail))
    return checks


def check_keys(paths: Paths, *, uid: int | None = None, gid: int | None = None) -> list[Check]:
    checks: list[Check] = []
    for _name, path in key_files.key_paths(paths.secrets_dir).items():
        report = key_files.inspect_key(path, uid=uid, gid=gid)
        parts: list[str] = []
        if not report.exists:
            parts.append("缺失")
        else:
            parts.append("长度正常" if report.length_ok else "长度非法")
            parts.append(report.detail)
        checks.append(Check(f"key:{path.name}", report.ok, "，".join(parts)))
    return checks


def check_database(paths: Paths) -> Check:
    if not paths.db_path.is_file():
        return Check("db:integrity", False, "数据库文件不存在")
    try:
        conn = db.connect(paths.db_path, read_only=True)
    except sqlite3.Error:
        return Check("db:integrity", False, "数据库无法以只读方式打开")
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        result = str(row[0]) if row else ""
    except sqlite3.Error:
        return Check("db:integrity", False, "integrity_check 执行失败")
    finally:
        conn.close()
    if result.lower() != "ok":
        return Check("db:integrity", False, "integrity_check 未通过")
    return Check("db:integrity", True, "integrity_check=ok")


def check_migrations(paths: Paths) -> Check:
    try:
        expected = migrate.latest_version()
    except migrate.MigrationError:
        return Check("db:migrations", False, "迁移文件集合非法")
    try:
        conn = db.connect(paths.db_path, read_only=True)
    except sqlite3.Error:
        return Check("db:migrations", False, "数据库无法以只读方式打开")
    try:
        # 显式只读：不执行 CREATE TABLE IF NOT EXISTS，不产生任何 DDL 副作用
        current = migrate.state(conn, read_only=True).current_version
    except (sqlite3.Error, migrate.MigrationError) as exc:
        detail = str(exc) if isinstance(exc, migrate.MigrationError) else "迁移状态读取失败"
        return Check("db:migrations", False, detail)
    finally:
        conn.close()
    if current != expected:
        return Check(
            "db:migrations", False, f"版本 {current} 与期望 {expected} 不一致（需运行迁移）"
        )
    return Check("db:migrations", True, f"版本 {current}")


def run_checks(paths: Paths, *, uid: int | None = None, gid: int | None = None) -> list[Check]:
    checks: list[Check] = []
    checks.extend(check_directories(paths))
    checks.extend(check_keys(paths, uid=uid, gid=gid))
    checks.append(check_database(paths))
    checks.append(check_migrations(paths))
    return checks


def _ids_from_env(environ: dict[str, str] | None = None) -> tuple[int, int]:
    env = os.environ if environ is None else environ
    try:
        uid = positive_int(env, "APP_UID", DEFAULT_APP_UID)
        gid = positive_int(env, "APP_GID", DEFAULT_APP_GID)
    except ConfigError:
        return DEFAULT_APP_UID, DEFAULT_APP_GID
    return uid, gid


def main(argv: Sequence[str] | None = None) -> int:
    del argv  # 该命令不接受参数：避免误用导致额外副作用
    try:
        paths = load_paths()
    except ConfigError as exc:
        print(f"FAIL  config: {exc}")
        print("readiness: FAILED")
        return 2

    uid, gid = _ids_from_env()
    checks = run_checks(paths, uid=uid, gid=gid)
    for check in checks:
        print(f"{'ok  ' if check.ok else 'FAIL'}  {check.name}: {check.detail}")
    if all(check.ok for check in checks):
        print("readiness: ok")
        return 0
    print("readiness: FAILED")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
