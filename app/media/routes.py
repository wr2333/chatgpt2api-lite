"""公开媒体读取路由（Phase 5B）：唯一新增对外端点。

边界：

* 只注册 ``GET /media/images/{image_id}``；无列表/上传/删除路由；
* 无 query 时按随机 32hex 图片 ID 直接读取（ID 即能力凭据，与参考项目一致）；
* 带 query 时必须是 ``exp`` + ``sig``（重复/额外参数一律拒绝）：先验签并校验到期，
  再查数据库；两种模式都不接受其它参数；
* 不存在/过期/已删除/文件缺失/路径不安全/MIME 不符/签名无效全部统一
  ``404``，响应带 ``Cache-Control: no-store`` 与
  ``X-Content-Type-Options: nosniff``；
* 不校验 API Key、不读取请求 ``Host``/``X-Forwarded-Host`` 推导 URL；
* 成功响应只用三种固定 MIME 的 ``FileResponse``；
* 不记录 URL、签名、图片 ID 或任何异常文本。
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone


from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response

from app.db import connect
from app.images.signing import MediaSignatureError, verify_media_path
from app.media.models import MediaStorageError, mime_for_format, require_image_id
from app.media.service import MediaService
from app.runtime_settings.models import RuntimeSettingsError
from app.security import keys as key_files

__all__ = ["router"]

router = APIRouter()

_NO_STORE = "no-store"
_NOSNIFF = "nosniff"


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
    media_key = None
    try:
        if request.url.query:
            media_key = key_files.load_media_signing_key(settings.paths.secrets_dir)
            # 原始 query 必须恰好是 exp+sig；先验签再判到期，随后才查数据库。
            clean_id = verify_media_path(
                media_key,
                f"/media/images/{image_id}?{request.url.query}",
                now=int(time.time()),
            )
        else:
            clean_id = require_image_id(image_id)
    except (MediaSignatureError, ValueError):
        return _not_found()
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
            signing_key=media_key,
        )
        record, target = service.open_active_image(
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

    return FileResponse(
        target,
        media_type=media_type,
        headers={"Cache-Control": _NO_STORE, "X-Content-Type-Options": _NOSNIFF},
    )
