"""调用日志：只记录元数据（无 prompt/凭据），写入失败不影响主请求。

* ``endpoint`` 只来自固定白名单（``/v1/images/generations``、``/v1/images/edits``）；
* 不保存请求体、prompt、token、URL、上游原文；``key_name`` 仅用于管理员辨认；
* 所有写入/读取失败折叠为固定 ``log_failed``，绝不中断生图请求；
* 列表固定 50/页、按 ``created_at DESC, id DESC``。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.db import connect

__all__ = [
    "LOG_ENDPOINT_FILTERS",
    "LOG_ENDPOINTS",
    "LOG_PAGE_SIZE",
    "list_calls",
    "list_call_filter_options",
    "summarize_calls",
    "record_call",
    "record_call_for_paths",
]

LOG_PAGE_SIZE = 50
LOG_ENDPOINTS = {
    "generate": "/v1/images/generations",
    "edit": "/v1/images/edits",
}
LOG_ENDPOINT_FILTERS = frozenset(LOG_ENDPOINTS)
_ENDPOINTS = frozenset(LOG_ENDPOINTS.values())
_STATUSES = frozenset({"success", "error"})


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def record_call(
    conn: sqlite3.Connection,
    *,
    key_id: str | None,
    key_name: str | None,
    endpoint: str,
    model: str | None,
    status: str,
    error_code: str | None = None,
    duration_ms: int = 0,
    image_count: int = 0,
    account_id: str | None = None,
) -> None:
    """写入一条调用日志；非法参数静默丢弃（不抛错）。"""
    if endpoint not in _ENDPOINTS or status not in _STATUSES:
        return
    try:
        conn.execute(
            """
            INSERT INTO call_logs (
                key_id, key_name, endpoint, model, status, error_code,
                duration_ms, image_count, account_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key_id,
                key_name,
                endpoint,
                model,
                status,
                error_code,
                max(0, int(duration_ms)),
                max(0, int(image_count)),
                account_id,
                _now(),
            ),
        )
    except (sqlite3.Error, ValueError, TypeError):
        return


def record_call_for_paths(
    db_path: str | Path,
    *,
    key_id: str | None,
    key_name: str | None,
    endpoint: str,
    model: str | None,
    status: str,
    error_code: str | None = None,
    duration_ms: int = 0,
    image_count: int = 0,
    account_id: str | None = None,
) -> None:
    """独立连接写入（best-effort；调用方在线程池中执行）。"""
    try:
        conn = connect(db_path)
    except Exception:
        return
    try:
        record_call(
            conn,
            key_id=key_id,
            key_name=key_name,
            endpoint=endpoint,
            model=model,
            status=status,
            error_code=error_code,
            duration_ms=duration_ms,
            image_count=image_count,
            account_id=account_id,
        )
    finally:
        conn.close()


def list_calls(
    conn: sqlite3.Connection,
    *,
    page: int = 1,
    status: str | None = None,
    endpoint: str | None = None,
    model: str | None = None,
    error_code: str | None = None,
    key_name: str | None = None,
) -> tuple[tuple[dict[str, object], ...], int]:
    """只读分页：返回 (rows, total)；非法筛选返回空。"""
    if type(page) is not int or page < 1:
        return (), 0
    clauses: list[str] = []
    params: list[object] = []
    if status:
        if status not in _STATUSES:
            return (), 0
        clauses.append("status = ?")
        params.append(status)
    if endpoint:
        if endpoint not in _ENDPOINTS:
            return (), 0
        clauses.append("endpoint = ?")
        params.append(endpoint)
    for column, value in (("model", model), ("error_code", error_code), ("key_name", key_name)):
        selected = "" if value is None else value.strip()
        if selected:
            clauses.append(f"{column} = ?")
            params.append(selected)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        total_row = conn.execute(
            f"SELECT COUNT(*) FROM call_logs{where}", params
        ).fetchone()
        total = 0 if total_row is None else int(total_row[0])
        rows = conn.execute(
            f"""
            SELECT id, key_name, endpoint, model, status, error_code,
                   duration_ms, image_count, account_id, created_at
            FROM call_logs{where}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, LOG_PAGE_SIZE, (page - 1) * LOG_PAGE_SIZE],
        ).fetchall()
    except sqlite3.Error:
        return (), 0
    items = []
    for row in rows:
        items.append(
            {
                "id": row[0],
                "key_name": row[1],
                "endpoint": row[2],
                "model": row[3],
                "status": row[4],
                "error_code": row[5],
                "duration_ms": row[6],
                "image_count": row[7],
                "account_id": (
                    None
                    if row[8] is None
                    else f"{str(row[8])[:6]}…{str(row[8])[-6:]}"
                ),
                "created_at": row[9],
            }
        )
    return tuple(items), total


def summarize_calls(conn: sqlite3.Connection, *, hours: int = 24) -> dict[str, object]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    empty: dict[str, object] = {
        "hours": hours,
        "total": 0,
        "success": 0,
        "error": 0,
        "success_rate": 0.0,
        "avg_duration_ms": 0,
        "top_errors": (),
    }
    try:
        row = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), "
            "AVG(duration_ms) FROM call_logs WHERE created_at >= ?",
            (cutoff,),
        ).fetchone()
        total = int(row[0] or 0)
        success = int(row[1] or 0)
        error = int(row[2] or 0)
        top_errors = conn.execute(
            "SELECT error_code, COUNT(*) FROM call_logs "
            "WHERE created_at >= ? AND error_code IS NOT NULL AND TRIM(error_code) != '' "
            "GROUP BY error_code ORDER BY COUNT(*) DESC, error_code ASC LIMIT 5",
            (cutoff,),
        ).fetchall()
    except sqlite3.Error:
        return empty
    return {
        "hours": hours,
        "total": total,
        "success": success,
        "error": error,
        "success_rate": 0.0 if total == 0 else round(success * 100.0 / total, 1),
        "avg_duration_ms": 0 if total == 0 else int(row[3] or 0),
        "top_errors": tuple((str(item[0]), int(item[1])) for item in top_errors),
    }


def list_call_filter_options(conn: sqlite3.Connection) -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = {"models": (), "error_codes": (), "key_names": ()}
    for output, column in (("models", "model"), ("error_codes", "error_code"), ("key_names", "key_name")):
        try:
            rows = conn.execute(
                f"SELECT DISTINCT {column} FROM call_logs "
                f"WHERE {column} IS NOT NULL AND TRIM({column}) != '' "
                f"ORDER BY {column} ASC LIMIT 50"
            ).fetchall()
        except sqlite3.Error:
            return {"models": (), "error_codes": (), "key_names": ()}
        result[output] = tuple(str(row[0]) for row in rows)
    return result
