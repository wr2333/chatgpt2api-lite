"""上游运行时共享构造：从配置/密钥卷打开 ``UpstreamAccounts``。

生成网关、管理面刷新与后台维护共用同一套代理/指纹/OAuth 配置，避免三处漂移。
"""

from __future__ import annotations

from sqlite3 import Connection

from app.config import Paths, Settings
from app.security.aead import FieldCipher
from app.upstream.accounts import UpstreamAccounts

__all__ = ["open_accounts"]


def open_accounts(
    conn: Connection,
    paths: Paths,
    settings: Settings,
    *,
    allow_non_posix: bool = False,
) -> UpstreamAccounts:
    cipher = FieldCipher.from_secrets_dir(
        paths.secrets_dir, allow_non_posix=allow_non_posix
    )
    return UpstreamAccounts(
        conn,
        cipher,
        proxy=settings.upstream_proxy,
        impersonate=settings.upstream_impersonate,
        verify_tls=settings.upstream_verify_tls,
        client_version=settings.upstream_client_version or None,
        client_build_number=settings.upstream_client_build_number or None,
        oauth_client_id=settings.upstream_oauth_client_id,
    )
