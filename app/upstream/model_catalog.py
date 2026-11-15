"""上游模型目录查询（只用于 ``/v1/models`` 展示）。

不缓存，避免上游失败时把空列表缓存数分钟；失败返回空列表，
图片模型校验仍使用静态白名单。
"""

from __future__ import annotations

from app.config import Paths, Settings
from app.db import connect
from app.upstream.runtime import open_accounts

__all__ = ["list_upstream_models"]


def list_upstream_models(paths: Paths, settings: Settings) -> list[str]:
    conn = None
    try:
        conn = connect(paths.db_path)
        accounts = open_accounts(conn, paths, settings)
        candidates = accounts.candidate_ids()
        if not candidates:
            return []
        creds = accounts.ensure_fresh(candidates[0])
        client = accounts.client(creds.access_token, account_id=candidates[0])
        try:
            return client.list_models()
        finally:
            client.close()
    except Exception:
        return []
    finally:
        if conn is not None:
            conn.close()
