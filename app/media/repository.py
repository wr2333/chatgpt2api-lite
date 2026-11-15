"""媒体元数据数据访问层（Phase 5B）：只对 ``images`` 表做固定 SQL。

边界：

* SQL 文本与列顺序固定，不接受外部拼接的列名/表名；
* 不开启事务（写事务与嵌套 SAVEPOINT 由 service 负责）、不写审计、不记日志；
* 不读写图片文件、不访问网络或账号凭据；只保存/读取元数据行；
* ``account_id`` 只做 FK 关联，不读取 ``accounts`` 的任何凭据列。
"""

from __future__ import annotations

import json
import sqlite3

from app.media.admin import (
    AdminImageListItem,
    ImageState,
    image_state_for,
)
from app.media.models import StoredImage, image_from_row, require_format

__all__ = [
    "COLUMNS",
    "consume_download_token",
    "count_admin_images",
    "get_active_image",
    "get_admin_image_summary",
    "get_image",
    "get_images",
    "insert_download_token",
    "insert_image",
    "list_admin_images",
    "list_expired",
    "list_image_paths",
    "mark_deleted",
    "purge_download_tokens",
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

# 管理面只读列表列：绝不包含 account_id/path/sha256。
_ADMIN_LIST_COLUMNS = "id, format, bytes, created_at, expires_at, deleted_at, tags"
_ADMIN_SELECT = f"SELECT {_ADMIN_LIST_COLUMNS} FROM images"
_ADMIN_SUMMARY = _ADMIN_SELECT + " WHERE id = ?"

# 下载令牌：只存密钥化摘要；明文不进入本模块。
_INSERT_DOWNLOAD_TOKEN = """
INSERT INTO image_download_tokens (
    id, image_id, token_hash, purpose, created_at, expires_at, consumed_at
) VALUES (?, ?, ?, ?, ?, ?, NULL)
"""

# 原子条件消费：token_hash + image_id + purpose + 未消费 + 未过期；
# consumed_at 取 max(now, created_at)，系统时钟回拨时不早于 created_at。
_CONSUME_DOWNLOAD_TOKEN = """
UPDATE image_download_tokens
SET consumed_at = max(?, created_at)
WHERE token_hash = ?
  AND image_id = ?
  AND purpose = ?
  AND consumed_at IS NULL
  AND expires_at > ?
"""

_PURGE_DOWNLOAD_TOKENS = """
DELETE FROM image_download_tokens
WHERE consumed_at IS NOT NULL OR expires_at <= ?
"""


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


def _admin_row_to_item(
    row: object, *, now: str
) -> AdminImageListItem:
    """由只读列表行构造安全视图（派生状态；不读取其它列）。"""
    if isinstance(row, sqlite3.Row):
        values = {name: row[name] for name in (
            "id",
            "format",
            "bytes",
            "created_at",
            "expires_at",
            "deleted_at",
            "tags",
        )}
    else:
        values = dict(
            zip(
                (
                    "id",
                    "format",
                    "bytes",
                    "created_at",
                    "expires_at",
                    "deleted_at",
                    "tags",
                ),
                tuple(row),  # type: ignore[arg-type]
            )
        )
    expires_at = values["expires_at"]
    deleted_at = values["deleted_at"]
    return AdminImageListItem(
        id=str(values["id"]),
        format=str(values["format"]),
        bytes=int(values["bytes"]),  # type: ignore[arg-type]
        created_at=str(values["created_at"]),
        expires_at=None if expires_at is None else str(expires_at),
        deleted_at=None if deleted_at is None else str(deleted_at),
        state=image_state_for(
            expires_at=None if expires_at is None else str(expires_at),
            deleted_at=None if deleted_at is None else str(deleted_at),
            now=now,
        ),
        tags=_parse_tags(values.get("tags")),
    )


def _parse_tags(text: object) -> tuple[str, ...]:
    if not isinstance(text, str) or not text:
        return ()
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return ()
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _admin_where(
    state: ImageState | str | None,
    fmt: str | None,
    now: str,
    created_from: str | None = None,
    created_to: str | None = None,
    tag: str | None = None,
) -> tuple[str, list[object]]:
    """固定列名 + 参数绑定的状态/格式/日期/标签筛选（值只来自白名单）。"""
    resolved = ImageState.ACTIVE if state is None else ImageState.parse(state)
    if resolved is ImageState.ACTIVE:
        clauses = ["deleted_at IS NULL AND (expires_at IS NULL OR expires_at > ?)"]
        params: list[object] = [now]
    elif resolved is ImageState.EXPIRED:
        clauses = ["deleted_at IS NULL AND expires_at IS NOT NULL AND expires_at <= ?"]
        params = [now]
    else:
        clauses = ["deleted_at IS NOT NULL"]
        params = []
    if fmt is not None:
        clauses.append("format = ?")
        params.append(require_format(fmt))
    if created_from is not None:
        clauses.append("created_at >= ?")
        params.append(created_from)
    if created_to is not None:
        clauses.append("created_at <= ?")
        params.append(created_to)
    if tag is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM json_each(images.tags) WHERE json_each.value = ?)"
        )
        params.append(tag)
    return " WHERE " + " AND ".join(clauses), params


def count_admin_images(
    conn: sqlite3.Connection,
    *,
    state: ImageState | str | None = None,
    format: str | None = None,
    now: str,
    created_from: str | None = None,
    created_to: str | None = None,
    tag: str | None = None,
) -> int:
    where, params = _admin_where(
        state, format, now, created_from=created_from, created_to=created_to, tag=tag
    )
    row = conn.execute(f"SELECT COUNT(*) FROM images{where}", params).fetchone()
    return 0 if row is None else int(row[0])


def list_admin_images(
    conn: sqlite3.Connection,
    *,
    state: ImageState | str | None = None,
    format: str | None = None,
    now: str,
    limit: int,
    offset: int,
    created_from: str | None = None,
    created_to: str | None = None,
    tag: str | None = None,
) -> tuple[AdminImageListItem, ...]:
    """只读安全列表：``created_at DESC, id DESC`` 稳定序。"""
    if type(limit) is not int or limit < 1:
        raise ValueError("limit 必须是正整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    where, params = _admin_where(
        state, format, now, created_from=created_from, created_to=created_to, tag=tag
    )
    rows = conn.execute(
        f"{_ADMIN_SELECT}{where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return tuple(_admin_row_to_item(row, now=now) for row in rows)


def get_admin_image_summary(
    conn: sqlite3.Connection, image_id: str, *, now: str
) -> AdminImageListItem | None:
    """单条只读安全视图（确认页用）；不含账号关联/路径/摘要。"""
    row = conn.execute(_ADMIN_SUMMARY, (image_id,)).fetchone()
    return None if row is None else _admin_row_to_item(row, now=now)


def get_images(
    conn: sqlite3.Connection, image_ids: tuple[str, ...]
) -> tuple[StoredImage, ...]:
    """按固定数量的占位符读取多条记录（参数绑定，不做字符串拼接）。"""
    if not isinstance(image_ids, tuple) or not image_ids:
        raise ValueError("image_ids 必须是非空元组")
    placeholders = ", ".join("?" for _ in image_ids)
    rows = conn.execute(
        f"{_SELECT_SQL} WHERE id IN ({placeholders})", list(image_ids)
    ).fetchall()
    return tuple(image_from_row(_as_mapping(row)) for row in rows)


def insert_download_token(
    conn: sqlite3.Connection,
    *,
    token_id: str,
    image_id: str,
    token_hash: str,
    purpose: str,
    created_at: str,
    expires_at: str,
) -> None:
    """固定列插入（只存摘要）；调用方负责碰撞重试与错误映射。"""
    conn.execute(
        _INSERT_DOWNLOAD_TOKEN,
        (token_id, image_id, token_hash, purpose, created_at, expires_at),
    )


def consume_download_token(
    conn: sqlite3.Connection,
    *,
    token_hash: str,
    image_id: str,
    purpose: str,
    now: str,
) -> bool:
    """原子条件消费；只有未消费且未过期的绑定令牌返回 True。"""
    cursor = conn.execute(
        _CONSUME_DOWNLOAD_TOKEN, (now, token_hash, image_id, purpose, now)
    )
    return cursor.rowcount > 0


def purge_download_tokens(conn: sqlite3.Connection, *, now: str) -> int:
    """删除已消费或已过期令牌；返回删除条数。"""
    cursor = conn.execute(_PURGE_DOWNLOAD_TOKENS, (now,))
    return cursor.rowcount
