"""运行参数数据访问层：只对既有 ``settings`` 表做固定 SELECT/UPSERT。

边界：
* 复用 Phase 0 已建的 ``settings(key, value_json, updated_at)``，**不新增迁移**；
* SQL 文本在模块内固定，键只来自固定白名单常量，不接受外部拼接；
* 不开启事务（写事务与嵌套事务由 service 负责）、不写审计、不记日志、
  不打印、不访问网络或账号凭据。
"""

from __future__ import annotations

import sqlite3

from app.runtime_settings.models import RUNTIME_SETTING_KEYS

__all__ = [
    "read_runtime_rows",
    "upsert_runtime_row",
]

# 固定 SELECT：只读取白名单 8 键，未知行不会返回。
_SELECT_SQL = """
SELECT key, value_json FROM settings
WHERE key IN (
    'queue.max_concurrency',
    'queue.capacity',
    'queue.max_wait_seconds',
    'queue.retry_after_seconds',
    'media.retention_days',
    'media.url_ttl_seconds',
    'media.min_free_ratio',
    'media.min_free_bytes'
)
"""

# 固定 UPSERT：只覆盖 value_json/updated_at，键由 service 限定为白名单。
_UPSERT_SQL = """
INSERT INTO settings (key, value_json, updated_at)
VALUES (?, ?, ?)
ON CONFLICT(key) DO UPDATE SET
    value_json = excluded.value_json,
    updated_at = excluded.updated_at
"""

_KEYS = frozenset(RUNTIME_SETTING_KEYS)


def read_runtime_rows(conn: sqlite3.Connection) -> dict[str, str]:
    """只读取固定白名单 8 键的原始 ``value_json`` 文本。"""
    rows = conn.execute(_SELECT_SQL).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def upsert_runtime_row(
    conn: sqlite3.Connection,
    *,
    key: str,
    value_json: str,
    updated_at: str,
) -> None:
    """固定单行 UPSERT；键必须是白名单成员，否则拒绝（不拼接任何 SQL）。"""
    if key not in _KEYS:
        raise ValueError("非白名单设置键")
    conn.execute(_UPSERT_SQL, (key, value_json, updated_at))
