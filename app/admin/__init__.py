"""单管理员安全核心包（Phase 4C 数据层/服务层 + 精确白名单管理路由）。

核心服务模块 ``models``/``passwords``/``repository``/``service``/``initial``
不含 HTTP 路由、页面渲染、静态资源、网络、上游请求或真实账号凭据读取。
``routes.py`` 是本包**唯一**的 HTTP 路由模块，只提供由 ``app/main.py``
include 的精确白名单管理路由（9 条 GET/POST，不注册 ``/static``）。

* ``models``：固定安全错误、公开视图与输入边界；
* ``passwords``：版本化 PBKDF2-HMAC-SHA256 verifier（默认 600000 迭代）；
* ``repository``：纯 SQL 的两张表访问与事务/SAVEPOINT 风格；
* ``service``：登录/会话/CSRF/改密与失败退避；
* ``initial``：首启唯一管理员与 ``0400`` 初始密码文件；
* ``routes``：唯一精确白名单管理路由（HTTP 接线；不访问网络/上游/账号凭据）。
"""

from __future__ import annotations

from app.admin.initial import (
    InitialAdminResult,
    ensure_initial_admin,
    initial_password_path,
)
from app.admin.models import (
    ADMIN_CSRF_LABEL,
    ADMIN_INITIAL_PASSWORD_FILENAME,
    ADMIN_PRELOGIN_CSRF_LABEL,
    ADMIN_SESSION_DIGEST_LABEL,
    LOGIN_FAILURE_THRESHOLD,
    LOGIN_LOCK_BASE_SECONDS,
    LOGIN_LOCK_MAX_SECONDS,
    MAX_PASSWORD_BYTES,
    MIN_PASSWORD_BYTES,
    SESSION_ABSOLUTE_TTL_SECONDS,
    SESSION_IDLE_TTL_SECONDS,
    AdminAuthenticationError,
    AdminError,
    AdminInitialFileError,
    AdminInitializationError,
    AdminPasswordPolicyError,
    AdminSessionInvalid,
    LoginResult,
    SessionAuth,
)
from app.admin.passwords import DEFAULT_ITERATIONS, PasswordHasher
from app.admin.service import AdminService

__all__ = [
    "ADMIN_CSRF_LABEL",
    "ADMIN_INITIAL_PASSWORD_FILENAME",
    "ADMIN_PRELOGIN_CSRF_LABEL",
    "ADMIN_SESSION_DIGEST_LABEL",
    "DEFAULT_ITERATIONS",
    "AdminAuthenticationError",
    "AdminError",
    "AdminInitialFileError",
    "AdminInitializationError",
    "AdminPasswordPolicyError",
    "AdminService",
    "AdminSessionInvalid",
    "InitialAdminResult",
    "LOGIN_FAILURE_THRESHOLD",
    "LOGIN_LOCK_BASE_SECONDS",
    "LOGIN_LOCK_MAX_SECONDS",
    "LoginResult",
    "MAX_PASSWORD_BYTES",
    "MIN_PASSWORD_BYTES",
    "PasswordHasher",
    "SESSION_ABSOLUTE_TTL_SECONDS",
    "SESSION_IDLE_TTL_SECONDS",
    "SessionAuth",
    "ensure_initial_admin",
    "initial_password_path",
]
