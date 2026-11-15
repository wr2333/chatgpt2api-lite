"""媒体库运维查询（统计/标签/腾空间/压缩回写）：固定 SQL，无业务判断。

与 :mod:`app.media.repository` 分离，避免把管理面运维查询混进读取/写入主路径。
"""

from __future__ import annotations

import json
import sqlite3

__all__ = [
    "image_stats",
    "list_image_tags",
    "list_oldest_active",
    "update_image_content",
    "update_image_tags",
]


def update_image_content(
    conn: sqlite3.Connection,
    *,
    image_id: str,
    size_bytes: int,
    sha256: str,
) -> bool:
    """压缩后更新文件字节数与摘要（不动路径/时间）。"""
    cursor = conn.execute(
        "UPDATE images SET bytes = ?, sha256 = ? WHERE id = ? AND deleted_at IS NULL",
        (size_bytes, sha256, image_id),
    )
    return cursor.rowcount == 1


def update_image_tags(
    conn: sqlite3.Connection, *, image_id: str, tags: tuple[str, ...]
) -> bool:
    payload = json.dumps(list(tags), ensure_ascii=False, separators=(",", ":"))
    cursor = conn.execute(
        "UPDATE images SET tags = ? WHERE id = ? AND deleted_at IS NULL",
        (payload, image_id),
    )
    return cursor.rowcount == 1


def list_image_tags(conn: sqlite3.Connection) -> tuple[str, ...]:
    rows = conn.execute(
        """
        SELECT DISTINCT json_each.value AS tag
        FROM images, json_each(images.tags)
        WHERE images.tags IS NOT NULL
        ORDER BY tag
        """
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


def image_stats(conn: sqlite3.Connection, *, now: str) -> dict[str, int]:
    row = conn.execute(
        """
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(bytes), 0) AS total_bytes,
            COALESCE(SUM(CASE WHEN deleted_at IS NULL
                AND (expires_at IS NULL OR expires_at > ?) THEN 1 ELSE 0 END), 0) AS active,
            COALESCE(SUM(CASE WHEN deleted_at IS NULL
                AND expires_at IS NOT NULL AND expires_at <= ? THEN 1 ELSE 0 END), 0) AS expired,
            COALESCE(SUM(CASE WHEN deleted_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS deleted
        FROM images
        """,
        (now, now),
    ).fetchone()
    if row is None:  # pragma: no cover
        return {"total": 0, "total_bytes": 0, "active": 0, "expired": 0, "deleted": 0}
    return {
        "total": int(row["total"]),
        "total_bytes": int(row["total_bytes"]),
        "active": int(row["active"]),
        "expired": int(row["expired"]),
        "deleted": int(row["deleted"]),
    }


def list_oldest_active(
    conn: sqlite3.Connection, *, now: str, limit: int
) -> tuple[tuple[str, str], ...]:
    """按创建时间升序返回活跃、非永久图片（用于手动/自动腾空间）。"""
    if type(limit) is not int or limit < 1:
        raise ValueError("limit 必须是正整数")
    rows = conn.execute(
        """
        SELECT id, path FROM images
        WHERE deleted_at IS NULL
          AND expires_at IS NOT NULL
          AND expires_at > ?
        ORDER BY created_at ASC, id ASC
        LIMIT ?
        """,
        (now, limit),
    ).fetchall()
    return tuple((str(row[0]), str(row[1])) for row in rows)
