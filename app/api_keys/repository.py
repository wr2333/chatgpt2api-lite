"""API Key 数据访问层：纯 sqlite3 SQL，不持有密钥、不接触明文。

* 只读写 ``api_keys`` 与固定字段的 ``audit_log`` 行；
* 不做域隔离摘要/不解密，不 import ``secrets`` 或密钥文件；
* **不开启任何事务**：所有业务写由 service 用 ``BEGIN IMMEDIATE``
  （或已有事务内的唯一 ``SAVEPOINT``）显式包裹；
* 动态 SQL 的列名一律来自本模块固定常量，不拼接外部输入。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from app.api_keys.models import LIST_DEFAULT_LIMIT, LIST_MAX_LIMIT, ApiKeyView

__all__ = [
    "StoredApiKey",
    "confirm_active_key",
    "find_api_key_by_hash",
    "get_api_key",
    "insert_api_key",
    "insert_audit",
    "list_keys",
    "revoke_api_key",
    "touch_last_used",
]

_COLUMNS = "id, key_hash, prefix, name, created_at, last_used_at, revoked_at"


@dataclass(frozen=True, slots=True)
class StoredApiKey:
    """仅在 service 内部使用的查表结果；hash/前缀/名称在 repr 中隐藏。"""

    id: str
    key_hash: str = field(repr=False)
    prefix: str = field(repr=False)
    name: str = field(repr=False)
    created_at: str = ""
    last_used_at: str | None = None
    revoked_at: str | None = None

    def view(self) -> ApiKeyView:
        return ApiKeyView(
            id=self.id,
            prefix=self.prefix,
            name=self.name,
            created_at=self.created_at,
            last_used_at=self.last_used_at,
            revoked_at=self.revoked_at,
        )


def _row_to_stored(row: sqlite3.Row) -> StoredApiKey:
    return StoredApiKey(
        id=str(row["id"]),
        key_hash=str(row["key_hash"]),
        prefix=str(row["prefix"]),
        name=str(row["name"]),
        created_at=str(row["created_at"]),
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
    )


def insert_api_key(
    conn: sqlite3.Connection,
    *,
    key_id: str,
    key_hash: str,
    prefix: str,
    name: str,
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO api_keys (id, key_hash, prefix, name, created_at, last_used_at, revoked_at)
        VALUES (?, ?, ?, ?, ?, NULL, NULL)
        """,
        (key_id, key_hash, prefix, name, created_at),
    )


def find_api_key_by_hash(
    conn: sqlite3.Connection, key_hash: str
) -> StoredApiKey | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM api_keys WHERE key_hash = ?", (key_hash,)
    ).fetchone()
    return None if row is None else _row_to_stored(row)


def get_api_key(conn: sqlite3.Connection, key_id: str) -> ApiKeyView | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM api_keys WHERE id = ?", (key_id,)
    ).fetchone()
    return None if row is None else _row_to_stored(row).view()


def list_keys(
    conn: sqlite3.Connection, *, limit: int = LIST_DEFAULT_LIMIT
) -> tuple[ApiKeyView, ...]:
    """只读列表：created_at DESC, id DESC；limit 1..100。

    只返回 :class:`ApiKeyView`（不含 key_hash / 明文 token / 名称以外的值）。
    """
    if type(limit) is not int or not (1 <= limit <= LIST_MAX_LIMIT):
        raise ValueError("limit 必须是 1..100 的整数")
    rows = conn.execute(
        f"""
        SELECT {_COLUMNS} FROM api_keys
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return tuple(_row_to_stored(row).view() for row in rows)


def confirm_active_key(
    conn: sqlite3.Connection, *, key_id: str, key_hash: str
) -> bool:
    """受限条件写：不改变任何列值，只用于取得/确认写锁并确认未吊销。

    ``SET revoked_at = revoked_at`` 不修改值，但 SQLite 仍会先取得写事务，
    因此调用方把它放在事务/``SAVEPOINT`` 内时，旧只读快照的写锁升级会在
    此语句处失败（``SQLITE_BUSY_SNAPSHOT``/``database is locked``），由
    service 映射为固定安全错误。命中（返回 True）表示在该写锁下 ``id`` 与
    ``key_hash`` 匹配且 ``revoked_at IS NULL``，此后的重读才是权威结论。

    不写审计、不写 token/hash 明文。
    """
    cursor = conn.execute(
        """
        UPDATE api_keys SET revoked_at = revoked_at
        WHERE id = ? AND key_hash = ? AND revoked_at IS NULL
        """,
        (key_id, key_hash),
    )
    return cursor.rowcount == 1


def touch_last_used(
    conn: sqlite3.Connection,
    *,
    key_id: str,
    now: str,
    stale_before: str,
) -> bool:
    """单条条件 UPDATE：仅未吊销且上次使用早于节流阈值时写入。"""
    cursor = conn.execute(
        """
        UPDATE api_keys SET last_used_at = ?
        WHERE id = ?
          AND revoked_at IS NULL
          AND (last_used_at IS NULL OR last_used_at <= ?)
        """,
        (now, key_id, stale_before),
    )
    return cursor.rowcount == 1


def revoke_api_key(
    conn: sqlite3.Connection, *, key_id: str, revoked_at: str
) -> bool:
    """条件吊销：只在尚未吊销时写入，保证并发/重复调用幂等。"""
    cursor = conn.execute(
        "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
        (revoked_at, key_id),
    )
    return cursor.rowcount == 1


def insert_audit(
    conn: sqlite3.Connection,
    *,
    actor: str,
    action: str,
    target_ref: str | None,
    ip: str | None,
    created_at: str,
) -> None:
    """只写入固定字段；调用方负责白名单校验，DB CHECK 兜底。"""
    conn.execute(
        """
        INSERT INTO audit_log (actor, action, target_ref, ip, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (actor, action, target_ref, ip, created_at),
    )
