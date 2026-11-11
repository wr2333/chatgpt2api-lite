"""OAuth 安全骨架包（Phase 3 skeleton only）。

本包不包含 HTTP 路由、不发起网络请求、不兑换 token、不写账号/凭据；
只在**已显式配置官方参数**时提供可测试的本地会话内核：

* ``pkce``：S256 verifier/challenge 与一次性 state；
* ``parser``：人工粘贴 callback URL / raw code 的严格解析；
* ``repository``：只存 hash 与 verifier 密文；
* ``service``：start/complete 与一次性消费；
* ``models``：固定安全错误码与公开视图。
"""

from __future__ import annotations

from app.oauth.models import (
    CONSUMED_MODE_CALLBACK,
    CONSUMED_MODE_RAW_CODE,
    OUTCOME_VALIDATED_NO_EXCHANGE,
    OAuthCompletionView,
    OAuthDisabled,
    OAuthError,
    OAuthSessionConflict,
    OAuthSessionConsumed,
    OAuthSessionExpired,
    OAuthSessionLimited,
    OAuthSessionNotFound,
    OAuthStartView,
)
from app.oauth.service import OAuthService, build_authorization_url

__all__ = [
    "CONSUMED_MODE_CALLBACK",
    "CONSUMED_MODE_RAW_CODE",
    "OUTCOME_VALIDATED_NO_EXCHANGE",
    "OAuthCompletionView",
    "OAuthDisabled",
    "OAuthError",
    "OAuthService",
    "OAuthSessionConflict",
    "OAuthSessionConsumed",
    "OAuthSessionExpired",
    "OAuthSessionLimited",
    "OAuthSessionNotFound",
    "OAuthStartView",
    "build_authorization_url",
]
