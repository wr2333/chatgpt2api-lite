"""媒体元数据数据访问层（Phase 5B）：只对 ``images`` 表做固定 SQL。

边界：

* SQL 文本与列顺序固定，不接受外部拼接的列名/表名；
* 不开启事务（写事务与嵌套 SAVEPOINT 由 service 负责）、不写审计、不记日志；
* 不读写图片文件、不访问网络或账号凭据；只保存/读取元数据行；
* ``account_id`` 只做 FK 关联，不读取 ``accounts`` 的任何凭据列。
"""

from __future__ import annotations

import sqlite3

from app.media.models import StoredImage, image_from_row

__all__ = [
    "COLUMNS",
    "get_active_image",
    "get_image",
    "insert_image",
    "list_expired",
    "list_image_paths",
    "mark_deleted",
]

COLUMNS = (
    "id",
    "account_id",
    "format",
    "bytes",
    "sha256",
    "path",
    "created_at",
    "expires_at",
    "deleted_at",
)

_INSERT_SQL = """
INSERT INTO images (
    id, account_id, format, bytes, sha256, path, created_at, expires_at, deleted_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
"""

_SELECT_SQL = """
SELECT id, account_id, format, bytes, sha256, path, created_at, expires_at, deleted_at
FROM images
"""

_SELECT_ANY = _SELECT_SQL + " WHERE id = ?"

_SELECT_ACTIVE = _SELECT_SQL + """
WHERE id = ?
  AND deleted_at IS NULL
  AND (expires_at IS NULL OR expires_at > ?)
"""

_LIST_EXPIRED = _SELECT_SQL + """
WHERE deleted_at IS NULL
  AND expires_at IS NOT NULL
  AND expires_at <= ?
ORDER BY expires_at, id
"""

_MARK_DELETED = """
UPDATE images SET deleted_at = ?
WHERE id = ? AND deleted_at IS NULL
"""

# 只取路径列：用于判定哪些 images/ 文件名仍受数据库记录保护。
_SELECT_PATHS = "SELECT path FROM images"


def _as_mapping(row: object) -> dict[str, object]:
    if isinstance(row, sqlite3.Row):
        return {name: row[name] for name in COLUMNS}
    values = tuple(row)  # type: ignore[arg-type]
    return dict(zip(COLUMNS, values))


def insert_image(
    conn: sqlite3.Connection,
    *,
    image_id: str,
    account_id: str | None,
    format: str,
    size_bytes: int,
    sha256: str,
    path: str,
    created_at: str,
    expires_at: str | None,
) -> None:
    """固定列插入；调用方负责事务、文件写入与失败清理。"""
    conn.execute(
        _INSERT_SQL,
        (
            image_id,
            account_id,
            format,
            size_bytes,
            sha256,
            path,
            created_at,
            expires_at,
        ),
    )


def get_image(conn: sqlite3.Connection, image_id: str) -> StoredImage | None:
    row = conn.execute(_SELECT_ANY, (image_id,)).fetchone()
    return None if row is None else image_from_row(_as_mapping(row))


def get_active_image(
    conn: sqlite3.Connection, image_id: str, *, now: str
) -> StoredImage | None:
    """只返回未删除且未过期的记录（永久图 ``expires_at IS NULL`` 始终有效）。"""
    row = conn.execute(_SELECT_ACTIVE, (image_id, now)).fetchone()
    return None if row is None else image_from_row(_as_mapping(row))


def list_expired(conn: sqlite3.Connection, *, now: str) -> tuple[StoredImage, ...]:
    """列出**仅**已过期且未删除的有效图片；永久图永不出现。"""
    rows = conn.execute(_LIST_EXPIRED, (now,)).fetchall()
    return tuple(image_from_row(_as_mapping(row)) for row in rows)


def mark_deleted(conn: sqlite3.Connection, image_id: str, *, deleted_at: str) -> bool:
    """软删除（只写 ``deleted_at``）；已删除或不存在返回 False。"""
    cursor = conn.execute(_MARK_DELETED, (deleted_at, image_id))
    return cursor.rowcount > 0


def list_image_paths(conn: sqlite3.Connection) -> tuple[str, ...]:
    """列出**全部**已登记相对路径（含永久/未到期/已软删除），只读一列。"""
    rows = conn.execute(_SELECT_PATHS).fetchall()
    paths: list[str] = []
    for row in rows:
        value = row[0]
        if isinstance(value, str):
            paths.append(value)
    return tuple(paths)
