"""异步图片任务：持久化状态 + 后台线程执行 + 重启恢复。

* 任务输入（prompt/图片）只保存在进程内，不落库；结果只保存媒体 ID 与 usage；
* 状态：queued → running → success/error；重启时未完成任务统一标记 error；
* 进度只保存固定步骤名（不含上游原文/凭据）；
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from app.config import Paths, Settings
from app.db import connect
from app.images.catalog import ResolvedEdit, ResolvedGeneration
from app.media.service import MediaService
from app.upstream.errors import api_error_code
from app.logs import LOG_ENDPOINTS, record_call_for_paths
from app.upstream.gateway import ImageGateway

__all__ = [
    "create_task",
    "get_task",
    "list_tasks",
    "recover_unfinished",
]
_PROGRESS_STEP_RE = 64


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_id() -> str:
    return uuid.uuid4().hex


def _insert(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    key_id: str,
    key_name: str,
    mode: str,
    model: str,
    size: str | None,
    quality: str | None,
    response_format: str,
) -> None:
    now = _now()
    conn.execute(
        """
        INSERT INTO image_tasks (
            id, key_id, key_name, mode, status, model, size, quality,
            response_format, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)
        """,
        (
            task_id,
            key_id,
            key_name,
            mode,
            model,
            size,
            quality,
            response_format,
            now,
            now,
        ),
    )


def _update(conn: sqlite3.Connection, task_id: str, **fields: Any) -> None:
    allowed = {
        "status",
        "image_ids",
        "usage_json",
        "error_code",
        "progress",
        "account_id",
        "conversation_id",
        "started_at",
        "finished_at",
    }
    updates = {key: value for key, value in fields.items() if key in allowed}
    assignments = "".join(f"{key} = ?, " for key in updates)
    params = list(updates.values())
    params.extend([_now(), task_id])
    conn.execute(
        f"UPDATE image_tasks SET {assignments}updated_at = ? WHERE id = ?",
        params,
    )


def _run(
    paths: Paths,
    settings: Settings,
    task_id: str,
    mode: str,
    contract: ResolvedGeneration | ResolvedEdit,
    key_id: str,
    key_name: str,
) -> None:
    conn = connect(paths.db_path)
    started = _now()

    def progress(step: str) -> None:
        clean = str(step or "")[:_PROGRESS_STEP_RE]
        try:
            if clean.startswith("account:"):
                _update(conn, task_id, account_id=clean.split(":", 1)[1])
            elif clean.startswith("conversation:"):
                _update(conn, task_id, conversation_id=clean.split(":", 1)[1])
            elif clean:
                _update(conn, task_id, progress=clean)
        except sqlite3.Error:
            return

    try:
        _update(conn, task_id, status="running", started_at=started)
        gateway = ImageGateway(paths, settings)
        outcome = (
            gateway.generate(contract, progress=progress)
            if mode == "generate"
            else gateway.edit(contract, progress=progress)
        )
        image_ids = [image.id for image in outcome.images]
        usage = {
            "image_count": len(outcome.images),
            "bytes": sum(len(payload) for payload in outcome.payloads),
        }
        _update(
            conn,
            task_id,
            status="success",
            image_ids=json.dumps(image_ids, separators=(",", ":")),
            usage_json=json.dumps(usage, separators=(",", ":")),
            progress="completed",
            finished_at=_now(),
        )
        record_call_for_paths(
            paths.db_path,
            key_id=key_id or None,
            key_name=key_name or None,
            endpoint=LOG_ENDPOINTS["generate" if mode == "generate" else "edit"],
            model=contract.entry.id,
            status="success",
            image_count=len(image_ids),
            account_id=None,
        )
    except Exception as exc:
        try:
            _update(
                conn,
                task_id,
                status="error",
                error_code=api_error_code(exc),
                progress="failed",
                finished_at=_now(),
            )
        except sqlite3.Error:
            pass
        try:
            record_call_for_paths(
                paths.db_path,
                key_id=key_id or None,
                key_name=key_name or None,
                endpoint=LOG_ENDPOINTS["generate" if mode == "generate" else "edit"],
                model=contract.entry.id,
                status="error",
                error_code=api_error_code(exc),
            )
        except Exception:
            pass
    finally:
        conn.close()


def create_task(
    paths: Paths,
    settings: Settings,
    *,
    key_id: str,
    key_name: str,
    mode: str,
    contract: ResolvedGeneration | ResolvedEdit,
) -> str:
    """创建任务并立即启动后台线程；返回 32hex 任务 ID。"""
    task_id = _new_id()
    conn = connect(paths.db_path)
    try:
        _insert(
            conn,
            task_id=task_id,
            key_id=key_id,
            key_name=key_name,
            mode=mode,
            model=contract.entry.id,
            size=contract.size,
            quality=contract.quality,
            response_format=contract.response_format,
        )
    finally:
        conn.close()
    thread = threading.Thread(
        target=_run,
        args=(paths, settings, task_id, mode, contract, key_id, key_name),
        name=f"image-task-{task_id[:8]}",
        daemon=True,
    )
    thread.start()
    return task_id


def _row_to_item(row: sqlite3.Row, *, media: MediaService | None) -> dict[str, Any]:
    image_ids: list[str] = []
    if row["image_ids"]:
        try:
            value = json.loads(row["image_ids"])
            if isinstance(value, list):
                image_ids = [str(item) for item in value if isinstance(item, str)]
        except (ValueError, RecursionError):
            image_ids = []
    usage = None
    if row["usage_json"]:
        try:
            usage = json.loads(row["usage_json"])
        except (ValueError, RecursionError):
            usage = None
    data = []
    if media is not None:
        for image_id in image_ids:
            try:
                data.append({"url": media.build_public_url(image_id)})
            except Exception:
                continue
    item: dict[str, Any] = {
        "id": str(row["id"]),
        "status": str(row["status"]),
        "mode": str(row["mode"]),
        "model": row["model"],
        "size": row["size"],
        "quality": row["quality"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "progress": row["progress"] or "",
        "data": data,
    }
    if usage is not None:
        item["usage"] = usage
    if row["error_code"]:
        item["error"] = {"code": str(row["error_code"])}
    return item


def _select_sql(where: str) -> str:
    return (
        "SELECT id, key_id, key_name, mode, status, model, size, quality, "
        "response_format, image_ids, usage_json, error_code, progress, "
        "account_id, conversation_id, created_at, updated_at "
        f"FROM image_tasks{where}"
    )


def list_tasks(
    paths: Paths,
    settings: Settings,
    *,
    key_id: str,
    task_ids: list[str] | None = None,
) -> dict[str, Any]:
    conn = connect(paths.db_path)
    try:
        media = MediaService(
            conn,
            media_dir=paths.media_dir,
            result_max_bytes=settings.result_max_bytes,
            base_url=settings.base_url,
        )
        if task_ids:
            clean = [item for item in task_ids if len(item) == 32][:50]
            if not clean:
                return {"items": [], "missing_ids": list(task_ids)}
            placeholders = ", ".join("?" for _ in clean)
            rows = conn.execute(
                _select_sql(f" WHERE key_id = ? AND id IN ({placeholders})"),
                [key_id, *clean],
            ).fetchall()
            found = {str(row["id"]) for row in rows}
            return {
                "items": [_row_to_item(row, media=media) for row in rows],
                "missing_ids": [item for item in task_ids if item not in found],
            }
        rows = conn.execute(
            _select_sql(" WHERE key_id = ? ORDER BY created_at DESC, id DESC LIMIT 50"),
            (key_id,),
        ).fetchall()
        return {"items": [_row_to_item(row, media=media) for row in rows], "missing_ids": []}
    finally:
        conn.close()


def get_task(
    paths: Paths, settings: Settings, *, key_id: str, task_id: str
) -> dict[str, Any] | None:
    conn = connect(paths.db_path)
    try:
        media = MediaService(
            conn,
            media_dir=paths.media_dir,
            result_max_bytes=settings.result_max_bytes,
            base_url=settings.base_url,
        )
        row = conn.execute(
            _select_sql(" WHERE id = ? AND key_id = ?"), (task_id, key_id)
        ).fetchone()
        return None if row is None else _row_to_item(row, media=media)
    finally:
        conn.close()


def recover_unfinished(paths: Paths) -> int:
    """启动时把 queued/running 任务标记为 error（无跨重启执行）。"""
    conn = connect(paths.db_path)
    try:
        cursor = conn.execute(
            "UPDATE image_tasks SET status = 'error', error_code = 'service_restarted', "
            "progress = 'failed', updated_at = ? "
            "WHERE status IN ('queued','running')",
            (_now(),),
        )
        return int(cursor.rowcount or 0)
    finally:
        conn.close()
