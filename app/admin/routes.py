"""Phase 4C 管理面 HTTP 接线（唯一允许的管理路由集合）。

边界：
* 只注册任务白名单中的 9 个 GET/POST 与 ``/static`` 挂载；
* 每个请求在同一同步调用栈内打开 SQLite 连接、构造 ``FieldCipher`` /
  ``AdminService`` / ``ApiKeyService``，并在 ``finally`` 关闭；不把连接、
  密钥或 token 放入 ``app.state``；
* 登录前 CSRF 使用独立 ``__Host-`` cookie 的随机 seed + 域隔离摘要，
  登录后 CSRF 由会话服务派生；所有非 GET 都校验 CSRF；
* 服务端闲置窗口（30 分钟）滑动后，只在管理员会话校验成功的非清 cookie
  响应上重发同名 ``__Host-`` 会话 cookie（``Max-Age=1800``），避免浏览器
  cookie 先于服务端闲置窗口过期；绝对 12 小时仍由数据库拒绝，绝不写入或
  延长；登出/改密成功、认证或 CSRF 失败、未认证请求、登录前 cookie 路径
  一律不重发；
* 响应（含错误）统一 ``no-store`` / ``no-referrer`` / ``DENY``；
* 不访问网络、不读取凭据样本目录、不记录密码/token/CSRF，token 不进 HTML。
"""

from __future__ import annotations

import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.admin.models import (
    AdminAuthenticationError,
    AdminError,
    AdminInitialFileError,
    AdminPasswordPolicyError,
    AdminSessionInvalid,
    SessionAuth,
)
from app.admin.service import AdminService
from app.api_keys.models import (
    ApiKeyError,
    ApiKeyNotFound,
    ApiKeyValidationError,
    ApiKeyView,
)
from app.api_keys.service import ApiKeyService
from app.config import Paths
from app.db import connect
from app.security.aead import FieldCipher

__all__ = [
    "PRELOGIN_COOKIE",
    "PRELOGIN_MAX_AGE_SECONDS",
    "SESSION_COOKIE",
    "SESSION_COOKIE_MAX_AGE_SECONDS",
    "STATIC_DIR",
    "router",
]

router = APIRouter()

APP_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

SESSION_COOKIE = "__Host-admin_session"
PRELOGIN_COOKIE = "__Host-admin_login"
SESSION_COOKIE_MAX_AGE_SECONDS = 1_800
PRELOGIN_MAX_AGE_SECONDS = 600
_FORM_CSRF = "csrf"


def _secure(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _redirect(location: str) -> RedirectResponse:
    return _secure(RedirectResponse(location, status_code=303))  # type: ignore[return-value]


def _fixed(status_code: int, message: str) -> Response:
    return _secure(
        Response(
            message,
            status_code=status_code,
            media_type="text/plain; charset=utf-8",
        )
    )


def _paths(request: Request) -> Paths:
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        return settings.paths
    bootstrap = getattr(request.app.state, "bootstrap", None)
    if bootstrap is not None:
        return bootstrap.paths
    raise AdminError("管理面配置不可用")


def _open_cipher(paths: Paths) -> FieldCipher:
    return FieldCipher.from_secrets_dir(paths.secrets_dir)


@contextmanager
def _services(
    request: Request,
) -> Iterator[tuple[AdminService, ApiKeyService]]:
    """单请求同步上下文：打开数据库/密钥，finally 关闭连接。"""
    paths = _paths(request)
    conn = connect(paths.db_path)
    try:
        cipher = _open_cipher(paths)
        admin = AdminService(
            conn,
            cipher,
            initial_password_path=paths.admin_initial_password_path,
        )
        api_keys = ApiKeyService(conn, cipher)
        yield admin, api_keys
    finally:
        conn.close()


def _html(
    request: Request,
    name: str,
    context: dict[str, object],
    *,
    status_code: int = 200,
) -> HTMLResponse:
    context = {"request": request, **context}
    response = templates.TemplateResponse(request, name, context)
    response.status_code = status_code
    return _secure(response)  # type: ignore[return-value]


def _set_session_cookie(response: Response, token: str) -> Response:
    """登录成功与滑动续期共用的会话 cookie 属性。"""
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_COOKIE_MAX_AGE_SECONDS,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


def _slide_session(response: Response, token: str) -> Response:
    """会话校验成功后重发滑动 cookie（服务端绝对上限不变）。

    只用于已认证且不清理 cookie 的响应；不得用于登出/改密成功、认证或
    CSRF 失败、未认证请求或登录前 cookie 路径。renew 只发生在客户端
    ``Max-Age``，服务端 absolute 12 小时仍由数据库拒绝。
    """
    return _set_session_cookie(response, token)


def _clear_session(response: Response) -> None:
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def _begin_login(request: Request, *, error: str = "", status_code: int = 200) -> Response:
    with _services(request) as (admin, _api_keys):
        seed = secrets.token_urlsafe(32)
        csrf_token = admin.prelogin_csrf(seed)
    response = _html(
        request,
        "login.html",
        {"csrf_token": csrf_token, "error": error},
        status_code=status_code,
    )
    response.set_cookie(
        PRELOGIN_COOKIE,
        seed,
        max_age=PRELOGIN_MAX_AGE_SECONDS,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


def _render_settings(
    request: Request,
    auth: SessionAuth,
    keys: tuple[ApiKeyView, ...],
    *,
    created_token: str | None = None,
    error: str = "",
    status_code: int = 200,
) -> Response:
    return _html(
        request,
        "admin_settings.html",
        {
            "csrf_token": auth.csrf_token,
            "keys": keys,
            "created_token": created_token,
            "error": error,
        },
        status_code=status_code,
    )


@router.get("/")
def root() -> Response:
    return _redirect("/admin/settings")


@router.get("/admin/login")
def login_form(request: Request) -> Response:
    try:
        return _begin_login(request)
    except Exception:
        return _fixed(500, "服务器错误")


@router.post("/admin/login")
def login_submit(
    request: Request,
    password: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    seed = request.cookies.get(PRELOGIN_COOKIE, "")
    if not seed or not csrf:
        return _fixed(403, "请求被拒绝")
    failed = False
    try:
        with _services(request) as (admin, _api_keys):
            if not admin.verify_prelogin_csrf(seed, csrf):
                return _fixed(403, "请求被拒绝")
            try:
                result = admin.login(password)
            except AdminAuthenticationError:
                failed = True
    except Exception:
        return _fixed(500, "服务器错误")

    if failed:
        # 第一层 _services 连接已退出后才渲染错误登录页：绝不在持有连接时
        # 打开第二个连接；仍是固定 400 + 预登录 cookie + “登录失败”文案。
        try:
            return _begin_login(request, error="登录失败", status_code=400)
        except Exception:
            return _fixed(500, "服务器错误")

    # 仅在 failed 为 False 时执行，result 必然已赋值。
    response = _redirect(
        "/admin/password" if result.must_change else "/admin/settings"
    )
    _set_session_cookie(response, result.session_token)
    response.delete_cookie(
        PRELOGIN_COOKIE,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@router.post("/admin/logout")
def logout(request: Request, csrf: str = Form("")) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys):
            try:
                admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            admin.logout(token)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    response = _redirect("/admin/login")
    _clear_session(response)
    return response


@router.get("/admin/password")
def password_form(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _html(
            request,
            "admin_password.html",
            {
                "csrf_token": auth.csrf_token,
                "must_change": auth.must_change,
                "error": "",
            },
        ),
        token,
    )


@router.post("/admin/password")
def password_submit(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    changed = False
    try:
        with _services(request) as (admin, _api_keys):
            try:
                admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            try:
                admin.change_password(token, current_password, new_password)
                changed = True
            except (AdminPasswordPolicyError, AdminAuthenticationError):
                return _fixed(400, "请求无效")
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            except AdminInitialFileError:
                # 密码已更新且全部会话已删除；遗留文件由下次 bootstrap 清理。
                changed = True
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    if not changed:  # pragma: no cover - 防御性
        return _fixed(500, "服务器错误")
    response = _redirect("/admin/login")
    _clear_session(response)
    return response


@router.get("/admin/settings")
def settings_page(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, api_keys):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            keys = api_keys.list_keys()
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_render_settings(request, auth, keys), token)


@router.post("/admin/settings/api-keys")
def create_api_key(request: Request, name: str = Form(""), csrf: str = Form("")) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, api_keys):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                created = api_keys.create(name, actor="admin", ip=None)
            except ApiKeyValidationError:
                keys = api_keys.list_keys()
                return _slide_session(
                    _render_settings(
                        request,
                        auth,
                        keys,
                        error="名称不符合要求",
                        status_code=400,
                    ),
                    token,
                )
            except ApiKeyError:
                return _fixed(500, "服务器错误")
            keys = api_keys.list_keys()
            return _slide_session(
                _render_settings(
                    request, auth, keys, created_token=created.token
                ),
                token,
            )
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")


@router.post("/admin/settings/api-keys/{key_id}/revoke")
def revoke_api_key(
    request: Request,
    key_id: str,
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, api_keys):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                api_keys.revoke(key_id, actor="admin", ip=None)
            except (ApiKeyNotFound, ApiKeyValidationError):
                return _fixed(404, "未找到")
            except ApiKeyError:
                return _fixed(500, "服务器错误")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect("/admin/settings"), token)
