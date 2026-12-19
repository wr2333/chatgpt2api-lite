"""管理员数据访问层：纯 sqlite3 SQL，不持密码/verifier/token 明文。

* 只读写 ``admin_credentials`` / ``admin_sessions`` 两张表；
* 不写 ``audit_log``（管理员登录/会话不是审计动作）；
* **不保存** 明文密码、raw session token 或 CSRF 值；
* 事务风格：外层无事务时 ``BEGIN IMMEDIATE``，已有事务时使用唯一
  ``SAVEPOINT``（与账号/API Key 服务一致）；
* 动态 SQL 的列名全部来自模块常量，不拼接外部输入。
"""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

__all__ = [
    "StoredAdminCredentials",
    "StoredAdminSession",
    "count_sessions",
    "record_login_failure",
    "delete_all_sessions",
    "delete_session",
    "delete_session_by_token_hash",
    "find_session_by_token_hash",
    "get_credentials",
    "insert_credentials",
    "insert_session",
    "purge_expired_sessions",
    "reset_login_failures",
    "touch_session",
    "transaction",
    "update_credentials",
]

_CREDENTIAL_COLUMNS = (
    "id, username, password_verifier, must_change, failed_attempts, locked_until, "
    "created_at, updated_at"
)
_SESSION_COLUMNS = (
    "id, token_hash, created_at, last_seen_at, idle_expires_at, absolute_expires_at"
)

_SAVEPOINT_SEQ = itertools.count(1)


@dataclass(frozen=True, slots=True)
class StoredAdminCredentials:
    """单管理员凭据行；verifier 在 repr 中隐藏。"""

    id: int
    username: str
    password_verifier: str = field(repr=False)
    must_change: bool
    failed_attempts: int
    locked_until: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredAdminSession:
    """会话行；token 摘要只在 service 内部使用。"""

    id: str
    token_hash: str = field(repr=False)
    created_at: str
    last_seen_at: str
    idle_expires_at: str
    absolute_expires_at: str


def _row_to_credentials(row: sqlite3.Row) -> StoredAdminCredentials:
    return StoredAdminCredentials(
        id=int(row["id"]),
        username=str(row["username"]),
        password_verifier=str(row["password_verifier"]),
        must_change=bool(row["must_change"]),
        failed_attempts=int(row["failed_attempts"]),
        locked_until=row["locked_until"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_session(row: sqlite3.Row) -> StoredAdminSession:
    return StoredAdminSession(
        id=str(row["id"]),
        token_hash=str(row["token_hash"]),
        created_at=str(row["created_at"]),
        last_seen_at=str(row["last_seen_at"]),
        idle_expires_at=str(row["idle_expires_at"]),
        absolute_expires_at=str(row["absolute_expires_at"]),
    )


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """外层无事务时 ``BEGIN IMMEDIATE``；已有事务时唯一 SAVEPOINT 嵌套。"""
    if conn.in_transaction:
        name = f"admin_sp_{next(_SAVEPOINT_SEQ)}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            except sqlite3.Error:
                pass
            try:
                conn.execute(f"RELEASE SAVEPOINT {name}")
            except sqlite3.Error:
                pass
            raise
        else:
            conn.execute(f"RELEASE SAVEPOINT {name}")
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    else:
        conn.execute("COMMIT")


# --------------------------------------------------------------------- credentials
def get_credentials(conn: sqlite3.Connection) -> StoredAdminCredentials | None:
    row = conn.execute(
        f"SELECT {_CREDENTIAL_COLUMNS} FROM admin_credentials WHERE id = 1"
    ).fetchone()
    return None if row is None else _row_to_credentials(row)


def insert_credentials(
    conn: sqlite3.Connection,
    *,
    username: str,
    password_verifier: str,
    must_change: bool,
    created_at: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO admin_credentials (
            id, username, password_verifier, must_change, failed_attempts,
            locked_until, created_at, updated_at
        )
        VALUES (1, ?, ?, ?, 0, NULL, ?, ?)
        """,
        (
            username,
            password_verifier,
            1 if must_change else 0,
            created_at,
            updated_at,
        ),
    )


def update_credentials(
    conn: sqlite3.Connection,
    *,
    username: str,
    password_verifier: str,
    updated_at: str,
) -> bool:
    """更新用户名/verifier、清除 must_change 与失败锁；调用方删除会话。"""
    cursor = conn.execute(
        """
        UPDATE admin_credentials
        SET username = ?,
            password_verifier = ?,
            must_change = 0,
            failed_attempts = 0,
            locked_until = NULL,
            updated_at = ?
        WHERE id = 1
        """,
        (username, password_verifier, updated_at),
    )
    return cursor.rowcount == 1


def record_login_failure(
    conn: sqlite3.Connection,
    *,
    failed_attempts: int,
    locked_until: str | None,
    updated_at: str,
) -> bool:
    cursor = conn.execute(
        """
        UPDATE admin_credentials
        SET failed_attempts = ?, locked_until = ?, updated_at = ?
        WHERE id = 1
        """,
        (failed_attempts, locked_until, updated_at),
    )
    return cursor.rowcount == 1


def reset_login_failures(conn: sqlite3.Connection, *, updated_at: str) -> bool:
    cursor = conn.execute(
        """
        UPDATE admin_credentials
        SET failed_attempts = 0, locked_until = NULL, updated_at = ?
        WHERE id = 1
        """,
        (updated_at,),
    )
    return cursor.rowcount == 1


# ------------------------------------------------------------------------ sessions
def insert_session(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    token_hash: str,
    created_at: str,
    last_seen_at: str,
    idle_expires_at: str,
    absolute_expires_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO admin_sessions (
            id, token_hash, created_at, last_seen_at, idle_expires_at,
            absolute_expires_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            session_id,
            token_hash,
            created_at,
            last_seen_at,
            idle_expires_at,
            absolute_expires_at,
        ),
    )


def find_session_by_token_hash(
    conn: sqlite3.Connection, token_hash: str
) -> StoredAdminSession | None:
    row = conn.execute(
        f"SELECT {_SESSION_COLUMNS} FROM admin_sessions WHERE token_hash = ?",
        (token_hash,),
    ).fetchone()
    return None if row is None else _row_to_session(row)


def touch_session(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    last_seen_at: str,
    idle_expires_at: str,
    absolute_expires_at: str,
) -> bool:
    """滑动续期；条件写保证不会越过绝对过期上限。"""
    cursor = conn.execute(
        """
        UPDATE admin_sessions
        SET last_seen_at = ?, idle_expires_at = ?
        WHERE id = ?
          AND last_seen_at <= ?
          AND idle_expires_at > ?
          AND absolute_expires_at > ?
          AND ? <= absolute_expires_at
          AND ? > ?
        """,
        (
            last_seen_at,
            idle_expires_at,
            session_id,
            last_seen_at,
            last_seen_at,
            last_seen_at,
            idle_expires_at,
            idle_expires_at,
            last_seen_at,
        ),
    )
    return cursor.rowcount == 1


def delete_session(conn: sqlite3.Connection, session_id: str) -> bool:
    cursor = conn.execute("DELETE FROM admin_sessions WHERE id = ?", (session_id,))
    return cursor.rowcount == 1


def delete_session_by_token_hash(
    conn: sqlite3.Connection, token_hash: str
) -> bool:
    cursor = conn.execute(
        "DELETE FROM admin_sessions WHERE token_hash = ?", (token_hash,)
    )
    return cursor.rowcount == 1


def delete_all_sessions(conn: sqlite3.Connection) -> int:
    cursor = conn.execute("DELETE FROM admin_sessions")
    return int(cursor.rowcount if cursor.rowcount is not None else 0)


def purge_expired_sessions(conn: sqlite3.Connection, *, now: str) -> int:
    cursor = conn.execute(
        """
        DELETE FROM admin_sessions
        WHERE idle_expires_at <= ? OR absolute_expires_at <= ?
        """,
        (now, now),
    )
    return int(cursor.rowcount if cursor.rowcount is not None else 0)


def count_sessions(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0])
