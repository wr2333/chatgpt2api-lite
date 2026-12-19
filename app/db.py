"""SQLite 访问层（标准库 ``sqlite3``，单写者）。

连接统一设置：WAL、``foreign_keys=ON``、``busy_timeout=5000``。
不在此模块做业务查询；Phase 0 只提供连接与 pragma 约定。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

__all__ = ["connect", "open_db", "read_only_uri", "DB_TIMEOUT_SECONDS", "BUSY_TIMEOUT_MS"]

DB_TIMEOUT_SECONDS = 5.0
BUSY_TIMEOUT_MS = 5_000


def connect(db_path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    """打开连接并应用固定 pragma。

    ``read_only=True`` 时以 URI 只读方式打开（就绪检查用，避免创建 WAL/SHM）。
    """
    if read_only:
        return _connect_read_only(Path(db_path))

    path = Path(db_path)
    conn = sqlite3.connect(
        str(path),
        timeout=DB_TIMEOUT_SECONDS,
        isolation_level=None,  # 显式事务；避免隐式 BEGIN 造成执行计划歧义
        check_same_thread=True,
    )
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        conn.close()
        raise
    return conn


def read_only_uri(db_path: str | Path) -> str:
    """构造 SQLite 只读 URI：对路径做正确百分号编码（空格、``?``、``#`` 等）。

    直接用 ``file:{path}?mode=ro`` 会把路径中的 ``?``/``#`` 当作 query/fragment，
    也会把相对路径拼成错误位置；这里统一规范为绝对路径后交给 ``Path.as_uri()``。
    不访问文件系统、不创建任何文件。
    """
    target = Path(db_path)
    if not target.is_absolute():
        target = target.resolve()
    return f"{target.as_uri()}?mode=ro"


def _connect_read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(
        read_only_uri(path), uri=True, timeout=DB_TIMEOUT_SECONDS, isolation_level=None
    )
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def open_db(db_path: str | Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path, read_only=read_only)
    try:
        yield conn
    finally:
        conn.close()
