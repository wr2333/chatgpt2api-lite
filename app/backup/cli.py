"""维护命令：``python -m app.backup {create | verify <snapshot> | restore <snapshot> --confirm}``。

前置与边界：

* 本命令是**离线运维工具**，只读写 configured ``Paths.backup_dir`` /
  ``Paths.db_path`` / ``Paths.media_dir``；不注册任何 HTTP 路由、不访问网络/
  Docker、不读取或列出任何凭据样本目录、不安装依赖；
* ``restore`` **只能在停机/维护态执行**：先停止 app（容器）再运行，命令强制
  要求 ``--confirm``；本工具不检测运行中的进程，也不提供在线替换方式；
* 所有输出为固定 ASCII 文本，只含快照目录/结果状态；错误只输出固定
  ``error: <code>``，**不**打印 manifest 内容、目录清单、数据库内容、媒体
  原文或任何凭据；
* 退出码：``0`` 成功，``1`` 失败，``2`` 用法错误/缺少确认。
"""

from __future__ import annotations

import sqlite3
import sys
from typing import Mapping, Sequence

from app.backup.models import BackupError
from app.backup.service import create_snapshot, restore_snapshot, verify_snapshot
from app.config import Paths

__all__ = ["EXIT_FAILED", "EXIT_OK", "EXIT_USAGE", "USAGE", "main"]

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

USAGE = (
    "usage: python -m app.backup {create | verify <snapshot> | "
    "restore <snapshot> --confirm}"
)
MAINTENANCE_NOTICE = (
    "maintenance: stop the app before restoring; restore is offline-only"
)


def _usage() -> int:
    print(USAGE, file=sys.stderr)
    return EXIT_USAGE


def _run(args: Sequence[str], paths: Paths) -> int:
    if not args:
        return _usage()
    command, rest = args[0], list(args[1:])
    if command == "create":
        if rest:
            return _usage()
        info = create_snapshot(paths)
        print(f"created: {info.path}")
        return EXIT_OK
    if command == "verify":
        if len(rest) != 1:
            return _usage()
        info = verify_snapshot(paths, rest[0])
        print(f"verified: {info.path}")
        return EXIT_OK
    if command == "restore":
        print(MAINTENANCE_NOTICE, file=sys.stderr)
        if len(rest) not in (1, 2):
            return _usage()
        if len(rest) == 1:
            print("error: confirmation_required", file=sys.stderr)
            return _usage()
        if rest[1] != "--confirm":
            return _usage()
        result = restore_snapshot(paths, rest[0], confirm=True)
        print(f"rollback: {result.rollback.path}")
        print(f"restored: {result.snapshot.path}")
        return EXIT_OK
    return _usage()


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """CLI 入口：返回进程退出码（不调用 ``sys.exit``）。"""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        paths = Paths.from_environment(environ)
        return _run(args, paths)
    except BackupError as exc:
        print(f"error: {exc.code}", file=sys.stderr)
        return EXIT_FAILED
    except (OSError, sqlite3.Error):
        print("error: internal_failure", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover - 由 ``__main__`` 模块调用
    raise SystemExit(main())
