"""管理面账号刷新：真实刷新 access token 与生图额度。

* 由管理面在认证/CSRF/``must_change`` 之后调用；
* 只接受本地 32 位十六进制账号 ID（非法 ID 抛 ``ValidationError``）；
* 网络调用全部收敛在 :mod:`app.upstream.accounts`，本模块只做连接/凭据打开与
  错误透传；不记录 token、不返回上游原文。
"""

from __future__ import annotations

from typing import Any

from app.accounts.models import require_local_id
from app.config import Paths, Settings
from app.db import connect
from app.security.aead import FieldCipher
from app.upstream.accounts import UpstreamAccounts

__all__ = ["refresh_account"]


def refresh_account(
    paths: Paths, settings: Settings, account_id: str
) -> dict[str, Any]:
    """刷新单个账号：返回额度快照（``quota`` 为 -1 表示未知）。"""
    local_id = require_local_id(account_id)
    conn = connect(paths.db_path)
    try:
        cipher = FieldCipher.from_secrets_dir(paths.secrets_dir)
        accounts = UpstreamAccounts(
            conn,
            cipher,
            proxy=settings.upstream_proxy,
            impersonate=settings.upstream_impersonate,
            verify_tls=settings.upstream_verify_tls,
            client_version=settings.upstream_client_version or None,
            client_build_number=settings.upstream_client_build_number or None,
            oauth_client_id=settings.upstream_oauth_client_id,
        )
        return dict(accounts.quota(local_id, max_age_seconds=0))
    finally:
        conn.close()
