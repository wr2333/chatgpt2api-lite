"""公开媒体读取路由（Phase 5B）：唯一新增对外端点。

边界：

* 只注册 ``GET /media/images/{image_id}``；无列表/上传/删除路由；
* 按随机 32hex 图片 ID 直接读取（ID 即能力凭据，与参考项目一致）；
* 不接受任何 query 参数；
* 不存在/过期/已删除/文件缺失/路径不安全/MIME 不符全部统一
  ``404``，响应带 ``Cache-Control: no-store`` 与
  ``X-Content-Type-Options: nosniff``；
* 不校验 API Key、不读取请求 ``Host``/``X-Forwarded-Host`` 推导 URL；
* 成功响应只用三种固定 MIME 的 ``FileResponse``；
* 不记录 URL、图片 ID 或任何异常文本。
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone


from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from app.db import connect
from app.media.models import MediaStorageError, mime_for_format, require_image_id
from app.media.service import MediaService
from app.runtime_settings.models import RuntimeSettingsError

__all__ = ["router"]

router = APIRouter()

_NO_STORE = "no-store"
_NOSNIFF = "nosniff"


def _close_fd(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def _not_found() -> Response:
    """统一 404：空体 + 固定不缓存/不可嗅探头（不泄露失败原因）。"""
    return Response(
        status_code=404,
        headers={"Cache-Control": _NO_STORE, "X-Content-Type-Options": _NOSNIFF},
    )


@router.get("/media/images/{image_id}")
def read_media_image(image_id: str, request: Request) -> Response:
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _not_found()
    if request.url.query:
        return _not_found()
    try:
        clean_id = require_image_id(image_id)
    except Exception:
        return _not_found()

    try:
        conn = connect(settings.paths.db_path)
    except Exception:
        return _not_found()
    try:
        service = MediaService(
            conn,
            media_dir=settings.paths.media_dir,
            result_max_bytes=settings.result_max_bytes,
            base_url=settings.base_url,
        )
        record, fd = service.open_active_image_descriptor(
            clean_id, now=datetime.now(timezone.utc)
        )
        media_type = mime_for_format(record.format)
    except (
        MediaStorageError,
        RuntimeSettingsError,
        sqlite3.Error,
        OSError,
        ValueError,
    ):
        return _not_found()
    finally:
        conn.close()

    def chunks():
        try:
            while True:
                chunk = os.read(fd, 64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    return StreamingResponse(
        chunks(),
        media_type=media_type,
        headers={"Cache-Control": _NO_STORE, "X-Content-Type-Options": _NOSNIFF},
        background=BackgroundTask(lambda: _close_fd(fd)),
    )
