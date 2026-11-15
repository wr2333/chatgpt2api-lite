"""上游模型目录缓存（进程内 TTL 300 秒；失败回退为空）。

只用于 ``/v1/models`` 展示；不参与图片模型校验（图片白名单仍是静态目录）。
"""

from __future__ import annotations

import threading
import time

from app.config import Paths, Settings
from app.db import connect
from app.upstream.runtime import open_accounts

__all__ = ["list_upstream_models"]

_TTL_SECONDS = 300.0
_lock = threading.Lock()
_cache: list[str] = []
_expires_at = 0.0


def list_upstream_models(paths: Paths, settings: Settings) -> list[str]:
    global _cache, _expires_at
    now = time.monotonic()
    with _lock:
        if _expires_at > now:
            return list(_cache)
    models: list[str] = []
    conn = None
    try:
        conn = connect(paths.db_path)
        accounts = open_accounts(conn, paths, settings)
        candidates = accounts.candidate_ids()
        if candidates:
            creds = accounts.ensure_fresh(candidates[0])
            client = accounts.client(creds.access_token, account_id=candidates[0])
            try:
                models = client.list_models()
            finally:
                client.close()
    except Exception:
        models = []
    finally:
        if conn is not None:
            conn.close()
    with _lock:
        _cache = list(models)
        _expires_at = time.monotonic() + _TTL_SECONDS
    return list(models)
