"""Phase 4C/4E/5C + 账号导入入口 管理面 HTTP 接线（唯一允许的管理路由集合）。

边界：
* 只注册任务白名单中的 GET/POST 与 ``/static`` 挂载（账号、图片库、日志、
  远端来源、浏览器/OAuth 导入等显式路由）；
* 每个请求在同一同步调用栈内打开 SQLite 连接、构造 ``FieldCipher`` /
  ``AdminService`` / ``ApiKeyService`` / ``AccountService``，并在 ``finally``
  关闭；不把连接、密钥或 token 放入 ``app.state``；
* 登录前 CSRF 使用独立 ``__Host-`` cookie 的随机 seed + 域隔离摘要，
  登录后 CSRF 由会话服务派生；所有非 GET 都校验 CSRF；
* 管理员会话默认持久化 30 天；只在管理员会话校验成功的非清 cookie
  响应上重发同名 ``__Host-`` session cookie（``Max-Age=2592000``），避免浏览器
  cookie 先于服务端会话过期；绝对 30 天仍由数据库拒绝，绝不写入或
  延长；登出/改密成功、认证或 CSRF 失败、未认证请求、登录前 cookie 路径
  一律不重发；
* 响应（含错误）统一 ``no-store`` / ``no-referrer`` / ``DENY``；
* 账号页只读安全列表/确认页，绝不渲染外部 ``account_id``、``jwt_sub``、
  ``email_hash``、quota 快照 JSON、账号凭据类 token/secret 或明文密码；
  不解密、不访问凭据密文表；启用/禁用/删除全部复用 ``AccountService``
  的既有状态机与审计，删除固定双步确认；列表 GET 与删除第一步只读，对
  账号元数据、凭据密文表与 ``audit_log`` 零写入/零审计（认证成功
  时按既有规则滑动 ``admin_sessions``，属正常会话维护，不算账号写，也不产生
  审计事件）；
* 账号导入入口只处理管理员经 HTTP 主动上传的 multipart 内容：先写入
  ``<media_tmp_dir>/imports`` 受限暂存（8 MiB 单文件上限），再用无状态 ``ImportService`` 渲染不含凭据的预览；确认/取消
  都从同一预览表单回传 opaque ``staged_id`` + 隐藏 ``confirmation_token``，
  不接受逐项选择（确认整批导入全部 valid），令牌只出现在受保护的 no-store
  HTML 隐藏字段，绝不进入 URL/日志/普通文本；不读取、不列出、不解析
  凭据样本目录；页面与错误响应不回显凭据、邮箱、JWT、token、原始 JSON、
  原始文件名或真实暂存路径，也不显示新账号 ID；
* 不渲染明文密码与账号凭据类 secret；CSRF 令牌只作为受控表单的隐藏字段
  渲染，不写日志、不落库（服务端派生，非 DB 列）；API Key 明文仅在创建成功
  的既有一次性响应中展示（Phase 4A 语义，``no-store``），不写日志、不落库、
  不进 ``app.state``；不访问网络、不读取凭据样本目录，不记录密码/凭据
  token/secret/CSRF；会话 token 只经 ``__Host-`` cookie 传递，不作为页面
  内容渲染。
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.templating import Jinja2Templates

from app.accounts.models import (
    AccountCandidate,
    AccountError,
    AccountNotFound,
    AccountStatus,
    AdminAccountPage,
    DuplicateAccount,
    InvalidTransition,
    SourceType,
    ValidationError,
    require_local_id,
)
from app.accounts.service import AccountService
from app.admin.models import (
    AdminAuthenticationError,
    AdminError,
    AdminInitialFileError,
    AdminPasswordPolicyError,
    AdminUsernamePolicyError,
    AdminSessionInvalid,
    SessionAuth,
    SESSION_IDLE_TTL_SECONDS,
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
from app.imports.remote import (
    RemoteImportError,
    fetch_cpa_candidates,
    fetch_sub2api_candidates,
)
from app.imports import (
    DEFAULT_LIMITS,
    ImportCommitResult,
    ImportFailure,
    ImportKind,
    ImportPreview,
    ImportService,
    LocalImportStaging,
    ParseMode,
)
from app.media.admin import ImageState, require_batch_ids
from app.logs import (
    LOG_ENDPOINTS,
    LOG_ENDPOINT_FILTERS,
    list_calls,
    list_call_filter_options,
    summarize_calls,
)
from app.media.models import (
    EXTENSIONS,
    INVALID_INPUT,
    NOT_FOUND,
    MediaStorageError,
    mime_for_format,
)
from app.media.service import MediaService
from app.runtime_settings.models import (
    INVALID_RUNTIME_SETTINGS,
    RUNTIME_FORM_FIELDS,
    RUNTIME_SETTING_SPECS,
    RuntimeSettingsError,
    RuntimeSettingsSnapshot,
    format_runtime_values,
)
from app.runtime_settings.service import RuntimeSettingsService
from app.security.aead import FieldCipher
from app.upstream.errors import UpstreamError
from app.upstream.admin import refresh_account
from app.upstream.password_login import PasswordLoginError, login_with_password
from app.upstream.relogin import ReloginError, relogin_account
from app.remote_sources import (
    SOURCE_CACHE,
    SOURCE_IMPORT_JOB,
    RemoteSourceError,
    add_source,
    delete_source,
    fetch_items,
    get_source,
    list_sources,
)
from app.upstream.oauth_login import (
    OAuthLoginError,
    OAuthLoginSessions,
    id_token_email,
)
from app.upstream.maintenance import REFRESH_JOB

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


def _format_datetime(value: object) -> str:
    """模板时间过滤器：UTC ISO-8601 → 人读格式；空值显示 ``—``。"""
    if value is None or value == "":
        return "—"
    text = str(value).strip()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _format_bytes(value: object) -> str:
    """模板字节过滤器：233KB / 1.2MB；非法值返回 ``—``。"""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return "—"
    if value < 1024:
        return f"{value}B"
    scaled = float(value)
    for unit in ("KB", "MB", "GB", "TB"):
        scaled /= 1024.0
        if scaled < 1024 or unit == "TB":
            text = f"{scaled:.1f}".rstrip("0").rstrip(".")
            return f"{text}{unit}"
    return f"{value}B"


def _format_remaining(value: object) -> str:
    """模板剩余时间过滤器：距离额度刷新的天数/小时/分钟。"""
    if value is None or value == "":
        return "—"
    text = str(value).strip()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return "—"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = (moment - datetime.now(timezone.utc)).total_seconds()
    minutes = max(0, int(seconds // 60))
    days, remainder = divmod(minutes, 24 * 60)
    hours, mins = divmod(remainder, 60)
    return f"{days}d{hours}h{mins}m"


templates.env.filters["dt"] = _format_datetime
templates.env.filters["bytes"] = _format_bytes
templates.env.filters["remaining"] = _format_remaining

SESSION_COOKIE = "__Host-admin_session"
PRELOGIN_COOKIE = "__Host-admin_login"
SESSION_COOKIE_MAX_AGE_SECONDS = SESSION_IDLE_TTL_SECONDS
PRELOGIN_MAX_AGE_SECONDS = 600
_FORM_CSRF = "csrf"

# 管理面固定路径常量：重定向目标只来自这里，绝不接受外部输入。
ACCOUNTS_PATH = "/admin/accounts"
IMAGES_PATH = "/admin/images"
# 删除双步确认的固定值（第二个请求必须原样回传，不参与任何重定向）。
DELETE_CONFIRM_VALUE = "delete"

ADMIN_NOTICE_LABELS = {
    "refreshed": "账号刷新完成", "enabled": "账号已启用", "disabled": "账号已禁用",
    "deleted": "账号已删除", "batch_enabled": "批量启用完成",
    "batch_disabled": "批量禁用完成", "batch_deleted": "批量删除完成",
    "credentials_updated": "凭据已更新", "relogin_ok": "重新登录成功",
    "refresh_started": "刷新任务已启动", "key_revoked": "密钥已撤销",
    "source_deleted": "来源已删除",
}
ADMIN_ERROR_LABELS = {
    "refresh_failed": "刷新失败", "relogin_failed": "重新登录失败",
    "invalid_password": "密码无效", "invalid_totp": "验证码无效",
    "need_verification_code": "需要验证码", "rate_limited": "请求过于频繁",
    "unsupported_region": "当前地区不支持", "no_credentials": "缺少登录凭据",
    "invalid_request": "请求无效", "refresh_busy": "已有刷新任务运行中",
}

# 图片库展示标签（固定白名单，不回显任何未通过白名单的输入）。
IMAGE_STATE_LABELS = {
    ImageState.ACTIVE.value: "活跃",
    ImageState.DELETED.value: "已删除",
}
IMAGE_FORMAT_LABELS = {
    "png": "PNG",
    "jpeg": "JPEG",
    "webp": "WebP",
}

# 列表筛选的展示标签（固定白名单，不回显任何未通过白名单的输入）。
STATUS_LABELS = {
    AccountStatus.ACTIVE.value: "可用",
    AccountStatus.QUOTA_EXHAUSTED.value: "额度耗尽",
    AccountStatus.PENDING_MANUAL_OAUTH.value: "待人工登录",
    AccountStatus.ERROR.value: "错误",
    AccountStatus.DISABLED.value: "已禁用",
}
SOURCE_LABELS = {
    SourceType.TOTP.value: "TOTP",
    SourceType.CPA.value: "CPA",
    SourceType.SUB2API.value: "Sub2API",
    SourceType.GENERIC_JSON.value: "通用 JSON",
    SourceType.TXT.value: "TXT",
    SourceType.SESSION.value: "Session",
    SourceType.CODEX.value: "Codex",
    SourceType.OAUTH.value: "OAuth",
}

# 账号导入入口（唯一路径常量；确认/取消只跳回固定账号列表）。
IMPORT_PATH = "/admin/accounts/import"
# 导入格式/解析模式标签：固定白名单，不回显任何未通过白名单的输入。
IMPORT_KIND_LABELS = {
    ImportKind.CPA.value: "CPA",
    ImportKind.SUB2API.value: "Sub2API",
    ImportKind.GENERIC_JSON.value: "通用 JSON",
    ImportKind.TXT.value: "TXT",
    ImportKind.SESSION.value: "Session",
    ImportKind.CODEX.value: "Codex",
}
PARSE_MODE_LABELS = {
    ParseMode.AUTO.value: "自动识别",
    ParseMode.CPA.value: "CPA",
    ParseMode.SUB2API.value: "Sub2API",
    ParseMode.GENERIC_JSON.value: "通用 JSON",
}
# 预览原因码的安全中文标签（只按固定 code 映射，绝不回显候选字段）。
DUPLICATE_REASON_LABELS = {
    "account_id": "账号标识已存在",
    "jwt_sub": "令牌主体已存在",
    "email": "邮箱标识已存在",
    "batch": "本次文件内重复",
}
INVALID_REASON_LABELS = {
    "missing_access_token": "缺少访问令牌",
    "invalid_access_token": "访问令牌非法",
    "invalid_record": "记录无法安全规范化",
}
# 回传字段严格校验：opaque 暂存 ID 与派生确认令牌的固定形态。
_IMPORT_STAGED_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_IMPORT_CONFIRMATION_TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")


def _secure(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _safe_accounts_return(raw: str) -> str:
    if not isinstance(raw, str) or len(raw) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in unquote(raw)):
        return ACCOUNTS_PATH
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return ACCOUNTS_PATH
    if parsed.scheme or parsed.netloc or parsed.path != ACCOUNTS_PATH or raw.startswith("//"):
        return ACCOUNTS_PATH
    pairs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k not in {"notice", "err"}]
    return urlunsplit(("", "", ACCOUNTS_PATH, urlencode(pairs), ""))


def _redirect_accounts(return_to: str, *, notice: str | None = None, err: str | None = None) -> RedirectResponse:
    if not return_to.strip() and err is None:
        return _redirect(ACCOUNTS_PATH)
    target = _safe_accounts_return(return_to) if return_to.strip() else ACCOUNTS_PATH
    pairs = parse_qsl(urlsplit(target).query, keep_blank_values=True)
    if notice in ADMIN_NOTICE_LABELS:
        pairs.append(("notice", notice))
    if err in ADMIN_ERROR_LABELS:
        pairs.append(("err", err))
    query = urlencode(pairs)
    return _redirect(ACCOUNTS_PATH + ("?" + query if query else ""))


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
) -> Iterator[
    tuple[AdminService, ApiKeyService, AccountService, RuntimeSettingsService]
]:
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
        accounts = AccountService(conn, cipher)
        runtime = RuntimeSettingsService(conn)
        yield admin, api_keys, accounts, runtime
    finally:
        conn.close()


def _content_not_found() -> Response:
    """内容路由统一 404：空体 + 不缓存/不可嗅探/不发送来源。"""
    response = Response(status_code=404)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _file_response(
    target: Path, media_type: str, *, filename: str | None = None
) -> Response:
    """固定 MIME 的图片响应；``filename`` 仅用于下载（attachment）。"""
    response = FileResponse(target, media_type=media_type, filename=filename)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _media_error_response(exc: MediaStorageError) -> Response:
    """固定映射：非法输入 400 / 不存在 404 / 其它 500（不回显细节）。"""
    if exc.code == INVALID_INPUT:
        return _fixed(400, "请求无效")
    if exc.code == NOT_FOUND:
        return _fixed(404, "未找到")
    return _fixed(500, "服务器错误")


@contextmanager
def _media_services(request: Request) -> Iterator[tuple[AdminService, MediaService]]:
    """单请求同步上下文：管理会话 + 媒体，finally 关闭连接。"""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        raise AdminError("管理面配置不可用")
    paths = settings.paths
    conn = connect(paths.db_path)
    try:
        cipher = _open_cipher(paths)
        admin = AdminService(
            conn,
            cipher,
            initial_password_path=paths.admin_initial_password_path,
        )
        media = MediaService(
            conn,
            media_dir=paths.media_dir,
            result_max_bytes=settings.result_max_bytes,
            base_url=settings.base_url,
        )
        yield admin, media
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


def _begin_login(
    request: Request,
    *,
    username: str = "",
    error: str = "",
    status_code: int = 200,
) -> Response:
    with _services(request) as (admin, _api_keys, _accounts, _runtime):
        seed = secrets.token_urlsafe(32)
        csrf_token = admin.prelogin_csrf(seed)
    response = _html(
        request,
        "login.html",
        {"csrf_token": csrf_token, "username": username, "error": error},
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
    runtime: RuntimeSettingsSnapshot,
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
            "runtime_text": format_runtime_values(runtime.values),
            "saved_fields": frozenset(
                spec.form_name
                for spec in RUNTIME_SETTING_SPECS
                if spec.key in runtime.saved_keys
            ),
        },
        status_code=status_code,
    )


@router.get("/")
def root() -> Response:
    return _redirect(ACCOUNTS_PATH)


@router.get("/admin/login")
def login_form(request: Request) -> Response:
    try:
        return _begin_login(request)
    except Exception:
        return _fixed(500, "服务器错误")


@router.post("/admin/login")
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    seed = request.cookies.get(PRELOGIN_COOKIE, "")
    if not seed or not csrf:
        return _fixed(403, "请求被拒绝")
    failed = False
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            if not admin.verify_prelogin_csrf(seed, csrf):
                return _fixed(403, "请求被拒绝")
            try:
                result = admin.login(username, password)
            except AdminAuthenticationError:
                failed = True
    except Exception:
        return _fixed(500, "服务器错误")

    if failed:
        # 第一层 _services 连接已退出后才渲染错误登录页：绝不在持有连接时
        # 打开第二个连接；仍是固定 400 + 预登录 cookie + “登录失败”文案。
        try:
            return _begin_login(
                request,
                username=username,
                error="登录失败",
                status_code=400,
            )
        except Exception:
            return _fixed(500, "服务器错误")

    # 仅在 failed 为 False 时执行，result 必然已赋值。
    response = _redirect(
        "/admin/password" if result.must_change else ACCOUNTS_PATH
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
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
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
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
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
                "username": auth.username,
                "error": "",
            },
        ),
        token,
    )


@router.post("/admin/password")
def password_submit(
    request: Request,
    current_password: str = Form(""),
    new_username: str = Form(""),
    new_password: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    changed = False
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            try:
                admin.change_password(
                    token, current_password, new_username, new_password
                )
                changed = True
            except (
                AdminPasswordPolicyError,
                AdminUsernamePolicyError,
                AdminAuthenticationError,
            ):
                return _slide_session(
                    _html(
                        request,
                        "admin_password.html",
                        {
                            "csrf_token": auth.csrf_token,
                            "must_change": auth.must_change,
                            "username": new_username or auth.username,
                            "error": "当前密码错误，或新用户名/密码不符合要求",
                        },
                        status_code=400,
                    ),
                    token,
                )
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
        with _services(request) as (admin, api_keys, _accounts, runtime):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            keys = api_keys.list_keys()
            snapshot = runtime.snapshot()
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_render_settings(request, auth, keys, snapshot), token)


@router.post("/admin/settings/api-keys")
def create_api_key(request: Request, name: str = Form(""), csrf: str = Form("")) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, api_keys, _accounts, runtime):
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
                snapshot = runtime.snapshot()
                return _slide_session(
                    _render_settings(
                        request,
                        auth,
                        keys,
                        snapshot,
                        error="名称不符合要求",
                        status_code=400,
                    ),
                    token,
                )
            except ApiKeyError:
                return _fixed(500, "服务器错误")
            keys = api_keys.list_keys()
            snapshot = runtime.snapshot()
            return _slide_session(
                _render_settings(
                    request, auth, keys, snapshot, created_token=created.token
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
        with _services(request) as (admin, api_keys, _accounts, _runtime):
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


@router.post("/admin/settings/runtime")
def update_runtime_settings(
    request: Request,
    queue_max_concurrency: str = Form(""),
    queue_max_wait_seconds: str = Form(""),
    queue_retry_after_seconds: str = Form(""),
    media_retention_days: str = Form(""),
    refresh_interval_minutes: str = Form(""),
    routing_strategy: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """固定 6 字段运行参数更新：认证 → CSRF → must_change → 全字段校验/原子写。

    非法输入固定 400 重新渲染设置页（不回显任何提交值），成功 303 回固定
    ``/admin/settings``；不新增审计动作、不写审计、不接受任意键。
    """
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    payload: dict[str, object] = {
        "queue_max_concurrency": queue_max_concurrency,
        "queue_max_wait_seconds": queue_max_wait_seconds,
        "queue_retry_after_seconds": queue_retry_after_seconds,
        "media_retention_days": media_retention_days,
        "refresh_interval_minutes": refresh_interval_minutes,
        "routing_strategy": routing_strategy,
    }
    if tuple(payload) != RUNTIME_FORM_FIELDS:  # pragma: no cover - 防御性
        return _fixed(500, "服务器错误")
    try:
        with _services(request) as (admin, api_keys, _accounts, runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                runtime.update(payload)
            except RuntimeSettingsError:
                keys = api_keys.list_keys()
                snapshot = runtime.snapshot()
                return _slide_session(
                    _render_settings(
                        request,
                        auth,
                        keys,
                        snapshot,
                        error=INVALID_RUNTIME_SETTINGS,
                        status_code=400,
                    ),
                    token,
                )
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect("/admin/settings"), token)


def _parse_page(raw: object) -> int:
    """只接受 ASCII 十进制数字的页码文本（缺省空字符串 → 1）；其余固定 400。

    不做 ``strip``：纯空白、带前后空白、正负号、小数点、非 ASCII 数字与
    超长页码一律 :class:`ValidationError`（路由层固定 400），绝不静默回落到
    第 1 页。
    """
    if not isinstance(raw, str):
        raise ValidationError("page 必须是正整数")
    if raw == "":
        return 1
    # 长度上限避免超长数字串进入 int() 的字符串位数限制
    if len(raw) > 9 or not (raw.isascii() and raw.isdigit()):
        raise ValidationError("page 必须是正整数")
    return int(raw)


def _render_accounts(
    request: Request,
    auth: SessionAuth,
    listing: AdminAccountPage,
    *,
    status_value: str,
    source_value: str,
    query: str = "",
    sort: str = "",
    health: dict[str, int] | None = None,
    current_accounts_url: str = ACCOUNTS_PATH,
    notice_message: str = "",
    error_message: str = "",
) -> Response:
    return _html(
        request,
        "admin_accounts.html",
        {
            "csrf_token": auth.csrf_token,
            "accounts": listing.items,
            "page": listing.page,
            "page_size": listing.page_size,
            "total": listing.total,
            "total_pages": listing.total_pages,
            "has_previous": listing.has_previous,
            "has_next": listing.has_next,
            "status_value": status_value,
            "source_value": source_value,
            "status_labels": STATUS_LABELS,
            "source_labels": SOURCE_LABELS,
            "health": health or {},
            "q": query,
            "sort_value": sort,
            "sort_labels": {"created_desc": "最新添加", "quota_desc": "额度从高到低", "quota_asc": "额度从低到高", "fail_desc": "失败次数最多", "last_used_desc": "最近使用"},
            "current_accounts_url": current_accounts_url,
            "notice_message": notice_message,
            "error_message": error_message,
        },
    )


@router.get("/admin/accounts")
def accounts_page(
    request: Request,
    status: str = "",
    source: str = "",
    page: str = "",
    q: str = "",
    sort: str = "",
    notice: str = "",
    err: str = "",
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    status_filter: AccountStatus | None = None
    source_filter: SourceType | None = None
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                status_filter = None if not status else AccountStatus.parse(status)
                source_filter = None if not source else SourceType.parse(source)
                listing = accounts.list_accounts(
                    page=_parse_page(page),
                    status=status_filter,
                    source_type=source_filter,
                    query=q or None,
                    sort=sort or None,
                )
                health = accounts.health_summary()
            except AccountError:
                # 非法筛选/页码固定 400，不回显任何输入
                return _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _render_accounts(
            request,
            auth,
            listing,
            status_value="" if status_filter is None else status_filter.value,
            source_value="" if source_filter is None else source_filter.value,
            query=q,
            sort=sort,
            health=health,
            current_accounts_url=ACCOUNTS_PATH + (("?" + urlencode([(k, v) for k, v in (("status", status), ("source", source), ("q", q), ("sort", sort), ("page", page)) if v])) if any((status, source, q, sort, page)) else ""),
            notice_message=ADMIN_NOTICE_LABELS.get(notice, ""),
            error_message=ADMIN_ERROR_LABELS.get(err, ""),
        ),
        token,
    )


# --------------------------------------------------- 账号导入入口（限制路由 4 条）
def _import_service(
    accounts: AccountService,
    paths: Paths,
    staging: LocalImportStaging,
) -> ImportService:
    """构造无状态导入服务：连接/密码器/暂存只在单请求内，绝不进应用级状态。"""
    return ImportService(
        accounts,
        _open_cipher(paths),
        limits=DEFAULT_LIMITS,
        staging=staging,
    )


def _import_reason_counts(
    preview: ImportPreview, state: str, labels: dict[str, str]
) -> tuple[tuple[str, int], ...]:
    """按固定标签顺序汇总原因计数（只输出固定中文标签与计数）。"""
    counts: list[tuple[str, int]] = []
    for code, label in labels.items():
        total = sum(
            1
            for record in preview.records
            if record.state == state and record.reason == code
        )
        if total:
            counts.append((label, total))
    return tuple(counts)


def _render_import(
    request: Request,
    auth: SessionAuth,
    *,
    kind_value: str = "",
    mode_value: str = "",
    preview: ImportPreview | None = None,
    staged_id: str = "",
    confirmation_token: str = "",
    result: ImportCommitResult | None = None,
    oauth_session: dict[str, str] | None = None,
    oauth_error: str = "",
    active_tab: str = "token",
    password_batch_snapshot: dict[str, object] | None = None,
    show_password_batch: bool = False,
) -> Response:
    """上传页/预览页/完成页共用一个模板；只渲染安全计数与固定标签。"""
    return _html(
        request,
        "admin_import.html",
        {
            "csrf_token": auth.csrf_token,
            "kind_labels": IMPORT_KIND_LABELS,
            "mode_labels": PARSE_MODE_LABELS,
            "kind_value": kind_value,
            "mode_value": mode_value,
            "preview": preview,
            "staged_id": staged_id,
            "confirmation_token": confirmation_token,
            "duplicate_labels": (
                ()
                if preview is None
                else _import_reason_counts(preview, "duplicate", DUPLICATE_REASON_LABELS)
            ),
            "invalid_labels": (
                ()
                if preview is None
                else _import_reason_counts(preview, "invalid", INVALID_REASON_LABELS)
            ),
            "result": result,
            "oauth_session": oauth_session or {},
            "oauth_error": oauth_error,
            "active_tab": active_tab,
            "password_batch_snapshot": password_batch_snapshot or PASSWORD_LOGIN_JOB.snapshot(),
            "show_password_batch": show_password_batch,
            "password_batch_result": None,
        },
    )


@router.get("/admin/accounts/import")
def import_page(request: Request) -> Response:
    """上传页：已认证且非 must_change 才可访问；未认证沿既有登录跳转。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    snapshot = PASSWORD_LOGIN_JOB.snapshot()
    return _slide_session(_render_import(request, auth, password_batch_snapshot=snapshot, show_password_batch=bool(request.query_params.get("pw_job")) or bool(snapshot["running"])), token)


@router.post("/admin/accounts/import")
def import_upload(
    request: Request,
    kind: str = Form(""),
    mode: str = Form(""),
    csrf: str = Form(""),
    upload: UploadFile | None = File(None),
) -> Response:
    """接收 multipart 上传：写受限暂存 → 无状态预览 → 直接渲染预览页。

    无文件/非法 kind/mode/暂存与解析失败统一固定 400，绝不回显输入、原始文件名、
    凭据或真实暂存路径；成功直接把预览渲染在当前 POST 响应（不增加 GET 预览路由）。
    """
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                resolved_kind = ImportKind.parse(kind)
                resolved_mode = ParseMode.parse(mode)
            except ValueError:
                return _fixed(400, "请求无效")
            if upload is None:
                return _fixed(400, "请求无效")
            paths = _paths(request)
            staging = LocalImportStaging(paths.media_tmp_dir)
            service = _import_service(accounts, paths, staging)
            try:
                # 上传流只交给受限暂存，路由自己不读取/打印任何 bytes。
                staged = staging.stage(upload.file)
                preview, prepared = service.prepare_staged(
                    staged.opaque_id, resolved_kind, resolved_mode
                )
            except ImportFailure:
                # 包含超限/总量已满/暂存读写/解析/预览失败：固定安全错误。
                return _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _render_import(
            request,
            auth,
            kind_value=resolved_kind.value,
            mode_value=resolved_mode.value,
            preview=preview,
            staged_id=str(prepared.staged_id),
            confirmation_token=preview.confirmation_token,
        ),
        token,
    )


def _import_staged_fields(
    staged_id: str,
    confirmation_token: str,
    kind: str,
    mode: str,
) -> tuple[str, ImportKind, ParseMode] | None:
    """严格校验回传字段：只有固定形态的 opaque ID/派生令牌与白名单 kind/mode。"""
    if _IMPORT_STAGED_ID_RE.fullmatch(staged_id) is None:
        return None
    if _IMPORT_CONFIRMATION_TOKEN_RE.fullmatch(confirmation_token) is None:
        return None
    try:
        resolved_kind = ImportKind.parse(kind)
        resolved_mode = ParseMode.parse(mode)
    except ValueError:
        return None
    return staged_id, resolved_kind, resolved_mode


@router.post("/admin/accounts/import/confirm")
def import_confirm(
    request: Request,
    staged_id: str = Form(""),
    kind: str = Form(""),
    mode: str = Form(""),
    confirmation_token: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """一次性确认：重新准备暂存后再校令牌，整批导入全部 valid（不接受选择）。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            fields = _import_staged_fields(staged_id, confirmation_token, kind, mode)
            if fields is None:
                return _fixed(400, "请求无效")
            clean_id, resolved_kind, resolved_mode = fields
            paths = _paths(request)
            staging = LocalImportStaging(paths.media_tmp_dir)
            service = _import_service(accounts, paths, staging)
            try:
                _preview, prepared = service.prepare_staged(
                    clean_id, resolved_kind, resolved_mode
                )
                result = service.confirm_staged(
                    prepared,
                    confirmation_token=confirmation_token,
                    actor="admin",
                    ip=None,
                )
            except ImportFailure:
                # 令牌/绑定/过期/新重复/暂存删除/写入失败：只回固定安全错误。
                return _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_render_import(request, auth, result=result), token)


@router.post("/admin/accounts/import/cancel")
def import_cancel(
    request: Request,
    staged_id: str = Form(""),
    kind: str = Form(""),
    mode: str = Form(""),
    confirmation_token: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """取消导入：只有绑定令牌校验通过才删除暂存，成功固定跳回账号列表。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            fields = _import_staged_fields(staged_id, confirmation_token, kind, mode)
            if fields is None:
                return _fixed(400, "请求无效")
            clean_id, resolved_kind, resolved_mode = fields
            paths = _paths(request)
            staging = LocalImportStaging(paths.media_tmp_dir)
            service = _import_service(accounts, paths, staging)
            try:
                _preview, prepared = service.prepare_staged(
                    clean_id, resolved_kind, resolved_mode
                )
                service.cancel_staged(
                    prepared, confirmation_token=confirmation_token
                )
            except ImportFailure:
                return _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect(ACCOUNTS_PATH), token)


def _status_change(
    request: Request,
    account_id: str,
    csrf: str,
    *,
    target: AccountStatus,
    return_to: str = "",
) -> Response:
    """启用/禁用共用接线：认证 → CSRF → must_change → 既有状态机/审计。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                if target is AccountStatus.ACTIVE:
                    accounts.enable(account_id, actor="admin", ip=None)
                else:
                    accounts.disable(account_id, actor="admin", ip=None)
            except AccountNotFound:
                return _fixed(404, "未找到")
            except (InvalidTransition, ValidationError):
                return _fixed(400, "请求无效")
            except AccountError:
                return _fixed(500, "服务器错误")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect_accounts(return_to, notice="enabled" if target is AccountStatus.ACTIVE else "disabled"), token)


@router.post("/admin/accounts/{account_id}/enable")
def enable_account(
    request: Request,
    account_id: str,
    csrf: str = Form(""),
    return_to: str = Form(""),
) -> Response:
    return _status_change(request, account_id, csrf, target=AccountStatus.ACTIVE, return_to=return_to)


@router.post("/admin/accounts/{account_id}/disable")
def disable_account(
    request: Request,
    account_id: str,
    csrf: str = Form(""),
    return_to: str = Form(""),
) -> Response:
    return _status_change(request, account_id, csrf, target=AccountStatus.DISABLED, return_to=return_to)


def _selected_ids(selected: list[str]) -> tuple[str, ...]:
    """批量操作选择集：1..100 个去重后的本地 ID（畸形固定 400）。"""
    items = tuple(dict.fromkeys(item for item in selected if item))
    if not 1 <= len(items) <= 100:
        raise ValidationError("选择集必须是 1..100 个账号")
    for item in items:
        require_local_id(item)
    return items


@router.get("/admin/accounts/{account_id}/credentials")
def account_credentials_page(request: Request, account_id: str) -> Response:
    """凭据编辑页：只显示掩码 ID、掩码邮箱，不回显 token。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                item = accounts.get_account_summary(account_id)
            except ValidationError:
                return _fixed(400, "请求无效")
            except AccountError:
                return _fixed(404, "未找到")
            if item is None:
                return _fixed(404, "未找到")
            return _slide_session(
                _html(
                    request,
                    "admin_account_edit.html",
                    {
                        "csrf_token": auth.csrf_token,
                        "account": item,
                        "status_labels": STATUS_LABELS,
                        "source_labels": SOURCE_LABELS,
                    },
                ),
                token,
            )
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")


@router.post("/admin/accounts/{account_id}/credentials")
def update_account_credentials(
    request: Request,
    account_id: str,
    access_token: str = Form(""),
    refresh_token: str = Form(""),
    id_token: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    totp_secret: str = Form(""),
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """替换凭据/邮箱；空字段表示保持原值。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                accounts.update_credentials(
                    account_id,
                    access_token=access_token or None,
                    refresh_token=refresh_token or None,
                    id_token=id_token or None,
                    email=email or None,
                    password=password or None,
                    totp_secret=totp_secret or None,
                )
            except AccountNotFound:
                return _fixed(404, "未找到")
            except (ValidationError, DuplicateAccount):
                return _fixed(400, "请求无效")
            except AccountError:
                return _fixed(500, "服务器错误")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect_accounts(return_to, notice="credentials_updated"), token)


def _batch_status(
    request: Request, selected: list[str], csrf: str, *, target: AccountStatus, return_to: str = ""
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                ids = _selected_ids(selected)
            except ValidationError:
                return _slide_session(_redirect_accounts(return_to, err="invalid_request"), token) if return_to else _fixed(400, "请求无效")
            for account_id in ids:
                try:
                    if target is AccountStatus.ACTIVE:
                        accounts.enable(account_id)
                    else:
                        accounts.disable(account_id)
                except (AccountNotFound, ValidationError, InvalidTransition):
                    continue
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect_accounts(return_to, notice="batch_enabled" if target is AccountStatus.ACTIVE else "batch_disabled"), token)


@router.post("/admin/accounts/batch-enable")
def batch_enable_accounts(
    request: Request,
    selected: list[str] = Form([]),
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    return _batch_status(request, selected, csrf, target=AccountStatus.ACTIVE, return_to=return_to)


@router.post("/admin/accounts/batch-delete")
def batch_delete_accounts(
    request: Request,
    selected: list[str] = Form([]),
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                ids = _selected_ids(selected)
                accounts.delete_accounts(ids, actor="admin")
            except ValidationError:
                return _slide_session(_redirect_accounts(return_to, err="invalid_request"), token) if return_to else _fixed(400, "请求无效")
            except AccountError:
                return _fixed(500, "服务器错误")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect_accounts(return_to, notice="batch_deleted"), token)


@router.post("/admin/accounts/batch-disable")
def batch_disable_accounts(
    request: Request,
    selected: list[str] = Form([]),
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    return _batch_status(request, selected, csrf, target=AccountStatus.DISABLED, return_to=return_to)


@router.post("/admin/accounts/refresh")
def start_refresh_accounts(
    request: Request,
    selected: list[str] = Form([]),
    all_accounts: str = Form(""),
    only_error: str = Form(""),
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """批量刷新：启动后台任务，页面轮询进度。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _fixed(500, "服务器错误")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                ids = (
                    accounts.list_error_ids() if only_error
                    else accounts.list_ids(limit=None, only_enabled=True)
                    if all_accounts
                    else _selected_ids(selected)
                )
            except ValidationError:
                return _slide_session(_redirect_accounts(return_to, err="invalid_request"), token) if return_to else _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    if not REFRESH_JOB.start(settings.paths, settings, ids):
        return _slide_session(_redirect_accounts(return_to, err="refresh_busy"), token) if return_to else _fixed(409, "已有刷新任务运行中")
    return _slide_session(_redirect_accounts(return_to, notice="refresh_started"), token)


@router.get("/admin/accounts/password-login/progress")
def password_login_progress(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                admin.authenticate(token)
            except AdminSessionInvalid:
                return _fixed(403, "请求被拒绝")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    response = JSONResponse(PASSWORD_LOGIN_JOB.snapshot())
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/admin/accounts/refresh/progress")
def refresh_progress(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                admin.authenticate(token)
            except AdminSessionInvalid:
                return _fixed(403, "请求被拒绝")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    response = JSONResponse(REFRESH_JOB.snapshot())
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post("/admin/accounts/export")
def export_accounts(
    request: Request,
    selected: list[str] = Form([]),
    all_accounts: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """导出账号（含凭据明文）为 JSON 下载；仅管理员 + CSRF。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                ids = (
                    accounts.list_ids(limit=None, only_enabled=False)
                    if all_accounts
                    else _selected_ids(selected)
                )
            except ValidationError:
                return _fixed(400, "请求无效")
            items: list[dict[str, object]] = []
            for account_id in ids:
                view = accounts.get_account(account_id)
                if view is None:
                    continue
                try:
                    secrets_map = accounts.read_temporary_credentials(
                        account_id,
                        fields=("access_token", "refresh_token", "id_token", "email"),
                    )
                except AccountError:
                    continue
                items.append(
                    {
                        "id": view.id,
                        "email": secrets_map.get("email", ""),
                        "access_token": secrets_map.get("access_token", ""),
                        "refresh_token": secrets_map.get("refresh_token", ""),
                        "id_token": secrets_map.get("id_token", ""),
                        "plan_type": view.plan_type,
                        "status": view.status.value,
                    }
                )
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    payload = {
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "accounts": items,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    response = Response(body, media_type="application/json")
    filename = (
        "accounts-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + ".json"
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return _slide_session(response, token)


@router.post("/admin/accounts/{account_id}/refresh")
def refresh_account_view(
    request: Request,
    account_id: str,
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """真实刷新单个账号的 token/额度（会话 + CSRF + must_change）。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _fixed(500, "服务器错误")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    try:
        refresh_account(settings.paths, settings, account_id)
    except ValidationError:
        return _slide_session(_redirect_accounts(return_to, err="invalid_request"), token) if return_to else _fixed(400, "请求无效")
    except AccountNotFound:
        return _fixed(404, "未找到")
    except UpstreamError:
        return _slide_session(_redirect_accounts(return_to, err="refresh_failed"), token) if return_to else _fixed(502, "刷新失败")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect_accounts(return_to, notice="refreshed"), token)


@router.post("/admin/accounts/{account_id}/delete")
def delete_account(
    request: Request,
    account_id: str,
    confirm: str = Form(""),
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """删除双步确认：同一路径；首个无 ``confirm`` 的请求只渲染确认页。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            if confirm != DELETE_CONFIRM_VALUE:
                # 第一步：只读取安全单项视图并渲染确认页，绝不删除
                try:
                    item = accounts.get_account_summary(account_id)
                except ValidationError:
                    # 畸形本地 ID 与第二步/enable/disable 口径一致：固定 400
                    return _fixed(400, "请求无效")
                except AccountError:
                    return _fixed(404, "未找到")
                if item is None:
                    return _fixed(404, "未找到")
                return _slide_session(
                    _html(
                        request,
                        "admin_account_delete.html",
                        {
                            "csrf_token": auth.csrf_token,
                            "account": item,
                            "confirm_value": DELETE_CONFIRM_VALUE,
                            "status_labels": STATUS_LABELS,
                            "source_labels": SOURCE_LABELS,
                        },
                    ),
                    token,
                )
            try:
                accounts.delete(account_id, actor="admin", ip=None)
            except AccountNotFound:
                return _fixed(404, "未找到")
            except ValidationError:
                return _fixed(400, "请求无效")
            except AccountError:
                return _fixed(500, "服务器错误")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect_accounts(return_to, notice="deleted"), token)


# --------------------------------------------------------------- 图片库（Phase 5C）
def _render_images(
    request: Request,
    auth: SessionAuth,
    listing: object,
    *,
    state_value: str,
    format_value: str,
    created_from: str = "",
    created_to: str = "",
    stats: dict[str, int] | None = None,
    public_urls: dict[str, str] | None = None,
) -> Response:
    return _html(
        request,
        "admin_images.html",
        {
            "csrf_token": auth.csrf_token,
            "images": listing.items,
            "public_urls": public_urls or {},
            "page": listing.page,
            "page_size": listing.page_size,
            "total": listing.total,
            "total_pages": listing.total_pages,
            "has_previous": listing.has_previous,
            "has_next": listing.has_next,
            "state_value": state_value,
            "format_value": format_value,
            "created_from": created_from,
            "created_to": created_to,
            "stats": stats or {},
            "state_labels": IMAGE_STATE_LABELS,
            "format_labels": IMAGE_FORMAT_LABELS,
            "has_selectable_images": any(
                image.state is ImageState.ACTIVE
                for image in listing.items
            ),
        },
    )


def _parse_date_bound(value: str, *, end: bool) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text) is None:
        raise ValidationError("日期格式非法")
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise ValidationError("日期非法") from None
    return text + ("T23:59:59.999999Z" if end else "T00:00:00.000000Z")


@router.get("/admin/images")
def images_page(
    request: Request,
    state: str = "",
    format: str = "",
    created_from: str = "",
    created_to: str = "",
    page: str = "",
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    state_filter: ImageState | None = None
    format_filter: str | None = None
    from_bound: str | None = None
    to_bound: str | None = None
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                media.purge_expired()
                state_filter = (
                    ImageState.ACTIVE if not state else ImageState.parse(state)
                )
                format_filter = None if not format else format
                from_bound = _parse_date_bound(created_from, end=False)
                to_bound = _parse_date_bound(created_to, end=True)
                if from_bound and to_bound and from_bound > to_bound:
                    raise ValidationError("日期范围非法")
                listing = media.list_images(
                    page=_parse_page(page),
                    state=state_filter,
                    format=format_filter,
                    created_from=from_bound,
                    created_to=to_bound,
                )
                stats = media.stats()
            except ValidationError:
                return _fixed(400, "请求无效")
            except MediaStorageError as exc:
                return _media_error_response(exc)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _render_images(
            request,
            auth,
            listing,
            state_value=state_filter.value,
            format_value="" if format_filter is None else format_filter,
            created_from=created_from.strip(),
            created_to=created_to.strip(),
            stats=stats,
            public_urls={img.id: media.build_public_url(img.id) for img in listing.items},
        ),
        token,
    )


@router.get("/admin/images/{image_id}/content")
def image_content(request: Request, image_id: str) -> Response:
    """图片内容预览：只接受会话 cookie，不接受任何 query。"""
    if request.query_params:
        return _content_not_found()
    return _image_content_preview(request, image_id)


def _image_content_preview(request: Request, image_id: str) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _content_not_found()
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                return _content_not_found()
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                record, target = media.open_active_image(image_id)
            except MediaStorageError:
                return _content_not_found()
            media_type = mime_for_format(record.format)
    except AdminError:
        return _content_not_found()
    except Exception:
        return _content_not_found()
    return _slide_session(_file_response(target, media_type), token)


@router.post("/admin/images/{image_id}/download")
def download_image(
    request: Request,
    image_id: str,
    csrf: str = Form(""),
) -> Response:
    """管理面下载：校验会话与 CSRF 后直接返回附件。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                record, target = media.open_active_image(image_id)
            except MediaStorageError as exc:
                return _media_error_response(exc)
            media_type = mime_for_format(record.format)
            filename = f"{record.id}.{EXTENSIONS[record.format]}"
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _file_response(target, media_type, filename=filename), token
    )


@router.post("/admin/images/{image_id}/delete")
def delete_image(
    request: Request,
    image_id: str,
    confirm: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """删除单张图片；前端已弹窗确认，服务端仍要求固定 confirm。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            if confirm != DELETE_CONFIRM_VALUE:
                return _fixed(400, "请求无效")
            try:
                deleted = media.delete_result(image_id)
            except MediaStorageError as exc:
                return _media_error_response(exc)
            if not deleted:
                return _fixed(404, "未找到")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect(IMAGES_PATH), token)


@router.post("/admin/images/batch-delete")
def batch_delete_images(
    request: Request,
    selected: list[str] = Form([]),
    confirm: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """批量删除图片；前端已弹窗确认，服务端仍要求固定 confirm。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            if confirm != DELETE_CONFIRM_VALUE:
                return _fixed(400, "请求无效")
            try:
                clean_ids = require_batch_ids(selected)
            except MediaStorageError:
                return _fixed(400, "请求无效")
            try:
                media.batch_delete_results(clean_ids)
            except MediaStorageError as exc:
                return _media_error_response(exc)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect(IMAGES_PATH), token)


@router.get("/admin/images/{image_id}/thumbnail")
def image_thumbnail(request: Request, image_id: str) -> Response:
    """会话授权下的缩略图预览（320px PNG，不缓存）。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _content_not_found()
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                return _content_not_found()
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                target = media.ensure_thumbnail(image_id)
            except MediaStorageError:
                return _content_not_found()
    except AdminError:
        return _content_not_found()
    except Exception:
        return _content_not_found()
    return _file_response(target, "image/png")


@router.post("/admin/images/zip")
def download_images_zip(
    request: Request,
    selected: list[str] = Form([]),
    csrf: str = Form(""),
) -> Response:
    """把选中的活跃图片打包为 ZIP 下载（仅管理员 + CSRF）。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                payload = media.zip_images(selected)
            except MediaStorageError as exc:
                return _media_error_response(exc)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    response = Response(payload, media_type="application/zip")
    filename = "images-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + ".zip"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return _slide_session(response, token)


@router.post("/admin/images/compress")
def compress_images(request: Request, csrf: str = Form("")) -> Response:
    """重新压缩 PNG 并回写 bytes/sha256（仅更小时替换）。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, media):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                media.compress_images()
            except MediaStorageError as exc:
                return _media_error_response(exc)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect(IMAGES_PATH), token)


@router.get("/admin/logs")
def logs_page(
    request: Request,
    status: str = "",
    endpoint: str = "",
    page: str = "",
    model: str = "",
    error_code: str = "",
    key_name: str = "",
    window: str = "24h",
) -> Response:
    """调用日志：只展示元数据（无 prompt/凭据），固定 50/页。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    try:
        page_number = _parse_page(page)
    except ValidationError:
        return _fixed(400, "请求无效")
    if status and status not in {"success", "error"}:
        return _fixed(400, "请求无效")
    if endpoint and endpoint not in LOG_ENDPOINT_FILTERS:
        return _fixed(400, "请求无效")
    endpoint_value = LOG_ENDPOINTS.get(endpoint, "") if endpoint else ""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _fixed(500, "服务器错误")
    conn = connect(settings.paths.db_path)
    try:
        items, total = list_calls(
            conn,
            page=page_number,
            status=status or None,
            endpoint=endpoint_value or None,
            model=model or None,
            error_code=error_code or None,
            key_name=key_name or None,
        )
        summary_24h = summarize_calls(conn, hours=24)
        summary_7d = summarize_calls(conn, hours=168)
        filter_options = list_call_filter_options(conn)
    finally:
        conn.close()
    total_pages = max(1, (total + 49) // 50)
    return _slide_session(
        _html(
            request,
            "admin_logs.html",
            {
                "csrf_token": auth.csrf_token,
                "items": items,
                "page": page_number,
                "total": total,
                "total_pages": total_pages,
                "has_previous": page_number > 1,
                "has_next": page_number < total_pages,
                "status_value": status,
                "endpoint_value": endpoint,
                "summary_24h": summary_24h,
                "summary_7d": summary_7d,
                "filter_options": filter_options,
                "model_value": model,
                "error_code_value": error_code,
                "key_name_value": key_name,
                "window_value": window,
            },
        ),
        token,
    )

def _login_candidate(
    settings: object,
    email: str,
    password: str,
    totp_secret: str | None = None,
):
    from app.accounts.models import AccountCandidate
    from app.accounts.models import SourceType

    result = login_with_password(
        email,
        password,
        totp_secret=totp_secret or None,
        proxy=getattr(settings, "upstream_proxy", None),
        impersonate=getattr(settings, "upstream_impersonate", "chrome110"),
        verify_tls=bool(getattr(settings, "upstream_verify_tls", True)),
    )
    return AccountCandidate(
        source_type=SourceType.TOTP,
        access_token=result["access_token"],
        refresh_token=result.get("refresh_token") or None,
        id_token=result.get("id_token") or None,
        email=result.get("email") or email,
        password=password,
        totp_secret=totp_secret or None,
    )


def _login_error_message(exc: PasswordLoginError | ReloginError) -> tuple[int, str]:
    """Return only fixed safe messages; never include upstream exception text."""
    code = getattr(exc, "code", "")
    if code == "no_credentials":
        return 400, "账号未保存邮箱/密码"
    if code == "account_not_found":
        return 404, "未找到"
    if code == "invalid_password":
        return 400, "邮箱或密码错误"
    if code == "invalid_totp":
        return 400, "2FA 验证码无效或已过期"
    if code == "need_verification_code":
        return 400, "账号需要 2FA 验证码；请先保存 TOTP 密钥"
    if code in {"rate_limited", "relogin_cooldown", "relogin_limit"}:
        return 429, "上游限流，请稍后重试"
    if code == "unsupported_region":
        return 400, "当前出口地区不受支持"
    return 502, "登录失败"


def _login_error_response(exc: PasswordLoginError | ReloginError) -> Response:
    status_code, message = _login_error_message(exc)
    return _fixed(status_code, message)


class _PasswordLoginJob:
    """Single in-process batch login worker; snapshots contain only safe labels/counts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, object] = self._empty()

    @staticmethod
    def _empty() -> dict[str, object]:
        return {"running": False, "total": 0, "done": 0, "created": 0, "updated": 0, "failed": 0, "failures": []}

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {**self._state, "failures": list(self._state["failures"])}

    def reset(self) -> None:
        with self._lock:
            if not self._state["running"]:
                self._state = self._empty()

    def start(self, paths: Paths, settings: object, entries: list[tuple[int, str, str, str | None]], pre_failures: list[dict[str, object]]) -> bool:
        with self._lock:
            if self._state["running"]:
                return False
            total = len(entries) + len(pre_failures)
            self._state = {"running": bool(entries), "total": total, "done": len(pre_failures), "created": 0, "updated": 0, "failed": len(pre_failures), "failures": list(pre_failures)}
            if not entries:
                return True
        threading.Thread(target=self._run, args=(paths, settings, entries), name="password-login-job", daemon=True).start()
        return True

    def _run(self, paths: Paths, settings: object, entries: list[tuple[int, str, str, str | None]]) -> None:
        for line_no, email, password, totp_secret in entries:
            created = updated = 0
            failure: dict[str, object] | None = None
            try:
                candidate = _login_candidate(settings, email, password, totp_secret)
                conn = connect(paths.db_path)
                try:
                    accounts = AccountService(conn, _open_cipher(paths))
                    existing = accounts.find_id_by_email(candidate.email) if candidate.email else None
                    if existing:
                        accounts.update_credentials(existing, access_token=candidate.access_token, refresh_token=candidate.refresh_token, id_token=candidate.id_token, email=candidate.email, password=candidate.password, totp_secret=candidate.totp_secret, source_type=SourceType.TOTP)
                        local_id, updated = existing, 1
                    else:
                        local_id, created = accounts.create_accounts([candidate], actor="admin")[0], 1
                finally:
                    conn.close()
                try:
                    refresh_account(paths, settings, local_id)
                except Exception:
                    pass
            except PasswordLoginError as exc:
                _status, reason = _login_error_message(exc)
                failure = {"line_no": line_no, "label": email, "reason": reason}
            except Exception:
                failure = {"line_no": line_no, "label": email, "reason": "请求无效"}
            with self._lock:
                self._state["done"] = int(self._state["done"]) + 1
                self._state["created"] = int(self._state["created"]) + created
                self._state["updated"] = int(self._state["updated"]) + updated
                if failure is not None:
                    self._state["failed"] = int(self._state["failed"]) + 1
                    cast_failures = self._state["failures"]
                    cast_failures.append(failure)
        with self._lock:
            self._state["running"] = False


PASSWORD_LOGIN_JOB = _PasswordLoginJob()


def _parse_password_login_lines(
    content: str,
) -> tuple[list[tuple[int, str, str, str | None]], list[tuple[int, str, str]], int]:
    """Parse safe account tuples and fixed-reason failures, preserving source lines."""
    entries: list[tuple[int, str, str, str | None]] = []
    failures: list[tuple[int, str, str]] = []
    non_empty = 0
    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        if not raw_line.strip():
            continue
        non_empty += 1
        parts = raw_line.strip().split("----")
        email = parts[0].strip() if parts else ""
        if (
            len(parts) not in (2, 3)
            or not email
            or "@" not in email
            or any(char.isspace() for char in email)
            or not parts[1]
        ):
            safe_email = email if "@" in email and not any(c.isspace() for c in email) else ""
            failures.append((line_no, safe_email, "格式错误"))
            continue
        password = parts[1]
        totp_secret = parts[2].strip() or None if len(parts) == 3 else None
        entries.append((line_no, email, password, totp_secret))
    return entries, failures, non_empty


@router.post("/admin/accounts/password-login")
def password_login_account(
    request: Request,
    content: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    totp_secret: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """批量邮箱密码登录；保留旧版单账号表单兼容。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _fixed(500, "服务器错误")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")

    batch_mode = bool(content) or (not email and not password)
    if batch_mode:
        entries, failures, non_empty = _parse_password_login_lines(content)
        if non_empty == 0:
            return _fixed(400, "请求无效")
        formatted_failures = [
            {"line_no": line, "label": safe_email or "格式错误", "reason": reason}
            for line, safe_email, reason in failures
        ]
        if not PASSWORD_LOGIN_JOB.start(settings.paths, settings, entries, formatted_failures):
            return _fixed(409, "已有批量登录任务运行中")
        return _slide_session(_redirect("/admin/accounts/import?pw_job=1"), token)

    # Legacy single-account mode; preserve the original fixed error and redirect behavior.
    try:
        candidate = _login_candidate(
            settings, email.strip(), password, totp_secret.strip() or None
        )
    except PasswordLoginError as exc:
        return _login_error_response(exc)
    except Exception:
        return _fixed(502, "登录失败")
    try:
        with _services(request) as (_admin, _api_keys, accounts, _runtime):
            existing = accounts.find_id_by_email(candidate.email) if candidate.email else None
            if existing:
                accounts.update_credentials(
                    existing, access_token=candidate.access_token,
                    refresh_token=candidate.refresh_token, id_token=candidate.id_token,
                    email=candidate.email, password=candidate.password,
                    totp_secret=candidate.totp_secret, source_type=SourceType.TOTP,
                )
                local_id = existing
            else:
                local_id = accounts.create_accounts([candidate], actor="admin")[0]
    except (ValidationError, AccountError):
        return _fixed(400, "请求无效")
    except Exception:
        return _fixed(500, "服务器错误")
    if local_id:
        try:
            refresh_account(settings.paths, settings, local_id)
        except Exception:
            pass
    return _slide_session(_redirect(ACCOUNTS_PATH), token)


@router.post("/admin/accounts/{account_id}/password-login")
def password_relogin_account(
    request: Request,
    account_id: str,
    return_to: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """用已保存的邮箱/密码/TOTP 重新登录并替换 token（手动按钮，绕过冷却）。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _fixed(500, "服务器错误")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                relogin_account(
                    settings.paths, settings, account_id, automatic=False
                )
            except ReloginError as exc:
                if return_to:
                    code = getattr(exc, "code", "")
                    safe_code = code if code in ADMIN_ERROR_LABELS else "relogin_failed"
                    return _slide_session(_redirect_accounts(return_to, err=safe_code), token)
                return _login_error_response(exc)
            except Exception:
                return _slide_session(_redirect_accounts(return_to, err="relogin_failed"), token) if return_to else _fixed(502, "登录失败")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect_accounts(return_to, notice="relogin_ok"), token)


@router.post("/admin/accounts/import/remote")
def import_accounts_remote(
    request: Request,
    source: str = Form(""),
    base_url: str = Form(""),
    secret_key: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """从 CPA/Sub2API 管理端一次性拉取并导入（不持久化服务器配置）。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _fixed(500, "服务器错误")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                if source == "cpa":
                    candidates = fetch_cpa_candidates(
                        base_url, secret_key, proxy=settings.upstream_proxy
                    )
                elif source == "sub2api":
                    candidates = fetch_sub2api_candidates(
                        base_url, secret_key, proxy=settings.upstream_proxy
                    )
                else:
                    return _fixed(400, "请求无效")
            except RemoteImportError:
                return _fixed(400, "请求无效")
            except Exception:
                return _fixed(502, "拉取失败")
            if not candidates:
                return _slide_session(_redirect(ACCOUNTS_PATH), token)
            try:
                bases = accounts.preview_duplicate_bases(candidates)
                unique = [
                    candidate
                    for candidate, basis in zip(candidates, bases)
                    if basis is None
                ]
                if unique:
                    accounts.create_accounts(unique, actor="admin")
            except (ValidationError, AccountError):
                return _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect(ACCOUNTS_PATH), token)

_OAUTH_LOGIN_SESSIONS = OAuthLoginSessions()


@router.get("/admin/accounts/import/browser")
def browser_import_page(request: Request) -> Response:
    """兼容旧书签：浏览器/文本导入已合并到导入页。"""
    return _redirect("/admin/accounts/import")


@router.post("/admin/accounts/import/browser")
def browser_import_submit(
    request: Request,
    mode: str = Form(""),
    content: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """浏览器/文本导入：Token 行、Session JSON、Codex auth、账号 JSON。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            text = str(content or "").strip()
            if not text:
                return _fixed(400, "请求无效")
            if mode == "token":
                kind = ImportKind.TXT
                payload = text.encode("utf-8")
            elif mode == "session":
                kind = ImportKind.GENERIC_JSON
                try:
                    raw = json.loads(text)
                except (ValueError, RecursionError):
                    return _fixed(400, "请求无效")
                if not isinstance(raw, dict):
                    return _fixed(400, "请求无效")
                access = str(raw.get("accessToken") or raw.get("access_token") or "").strip()
                if not access:
                    return _fixed(400, "请求无效")
                user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
                email = str(user.get("email") or raw.get("email") or "").strip()
                payload = json.dumps(
                    {"access_token": access, "email": email},
                    ensure_ascii=False,
                ).encode("utf-8")
            elif mode == "codex":
                kind = ImportKind.CODEX
                payload = text.encode("utf-8")
            elif mode == "account":
                kind = ImportKind.GENERIC_JSON
                payload = text.encode("utf-8")
            else:
                return _fixed(400, "请求无效")
            paths = _paths(request)
            staging = LocalImportStaging(paths.media_tmp_dir)
            service = _import_service(accounts, paths, staging)
            try:
                staged = staging.stage(payload)
                preview, prepared = service.prepare_staged(
                    staged.opaque_id, kind, ParseMode.AUTO
                )
            except ImportFailure:
                return _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _render_import(
            request,
            auth,
            kind_value=kind.value,
            mode_value=ParseMode.AUTO.value,
            preview=preview,
            staged_id=str(prepared.staged_id),
            confirmation_token=preview.confirmation_token,
        ),
        token,
    )


@router.post("/admin/accounts/import/oauth/start")
def oauth_login_start(
    request: Request,
    email_hint: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    try:
        session = _OAUTH_LOGIN_SESSIONS.start(email_hint)
    except Exception:
        return _slide_session(
            _render_import(
                request,
                auth,
                oauth_error="生成授权链接失败",
                active_tab="oauth",
            ),
            token,
        )
    session["email_hint"] = str(email_hint or "").strip()
    return _slide_session(
        _render_import(
            request,
            auth,
            oauth_session=session,
            active_tab="oauth",
        ),
        token,
    )


@router.post("/admin/accounts/import/oauth/finish")
def oauth_login_finish(
    request: Request,
    session_id: str = Form(""),
    email_hint: str = Form(""),
    callback: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _fixed(500, "服务器错误")
    local_id = ""
    try:
        with _services(request) as (admin, _api_keys, accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                tokens = _OAUTH_LOGIN_SESSIONS.finish(
                    session_id,
                    callback,
                    proxy=settings.upstream_proxy,
                    impersonate=settings.upstream_impersonate,
                    verify_tls=settings.upstream_verify_tls,
                )
            except OAuthLoginError as exc:
                return _slide_session(
                    _render_import(
                        request,
                        auth,
                        active_tab="oauth",
                        oauth_error={
                            "session_not_found": "授权会话不存在或已过期",
                            "session_expired": "授权会话已过期，请重新开始",
                            "state_mismatch": "回调 state 不匹配",
                            "callback_invalid": "回调地址/授权码无效",
                            "callback_required": "请粘贴回调地址或授权码",
                        }.get(exc.code, "授权码兑换失败"),
                    ),
                    token,
                )
            email = id_token_email(tokens.get("id_token", "")) or str(
                email_hint or ""
            ).strip()
            try:
                candidate = AccountCandidate(
                    source_type=SourceType.OAUTH,
                    access_token=tokens["access_token"],
                    refresh_token=tokens.get("refresh_token") or None,
                    id_token=tokens.get("id_token") or None,
                    email=email or None,
                )
            except Exception:
                return _fixed(400, "请求无效")
            existing = accounts.find_id_by_email(candidate.email) if candidate.email else None
            try:
                if existing:
                    local_id = existing
                    accounts.update_credentials(
                        existing,
                        access_token=candidate.access_token,
                        refresh_token=candidate.refresh_token,
                        id_token=candidate.id_token,
                        email=candidate.email,
                    )
                else:
                    local_id = accounts.create_accounts([candidate], actor="admin")[0]
            except (ValidationError, AccountError):
                return _fixed(400, "请求无效")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    if local_id:
        try:
            refresh_account(settings.paths, settings, local_id)
        except Exception:
            pass
    return _slide_session(_redirect(ACCOUNTS_PATH), token)

def _sources_settings(request: Request):
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        raise AdminError("管理面配置不可用")
    return settings


def _render_sources(
    request: Request,
    auth: SessionAuth,
    *,
    selected_source: dict | None = None,
    items: list[dict] | None = None,
    error: str = "",
) -> Response:
    settings = _sources_settings(request)
    conn = connect(settings.paths.db_path)
    try:
        sources = list_sources(conn)
    finally:
        conn.close()
    return _html(
        request,
        "admin_sources.html",
        {
            "csrf_token": auth.csrf_token,
            "sources": sources,
            "selected_source": selected_source or {},
            "items": items or [],
            "error": error,
        },
    )


@router.get("/admin/sources")
def sources_page(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    source_id = request.query_params.get("source_id", "").strip()
    selected = None
    items: list[dict] = []
    if source_id:
        settings = _sources_settings(request)
        conn = connect(settings.paths.db_path)
        try:
            selected = get_source(conn, source_id)
        finally:
            conn.close()
        if selected is not None:
            items = SOURCE_CACHE.get(source_id)
    return _slide_session(
        _render_sources(request, auth, selected_source=selected, items=items), token
    )


@router.post("/admin/sources")
def create_source(
    request: Request,
    kind: str = Form(""),
    name: str = Form(""),
    base_url: str = Form(""),
    secret_key: str = Form(""),
    group_id: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = _sources_settings(request)
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            conn = connect(settings.paths.db_path)
            try:
                add_source(
                    conn,
                    _open_cipher(settings.paths),
                    kind=kind,
                    name=name,
                    base_url=base_url,
                    secret_key=secret_key,
                    group_id=group_id,
                )
            except RemoteSourceError:
                return _fixed(400, "请求无效")
            finally:
                conn.close()
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect("/admin/sources"), token)


@router.post("/admin/sources/{source_id}/delete")
def delete_source_view(
    request: Request,
    source_id: str,
    confirm: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = _sources_settings(request)
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            if confirm != "delete":
                return _fixed(400, "请求无效")
            conn = connect(settings.paths.db_path)
            try:
                if not delete_source(conn, source_id):
                    return _fixed(404, "未找到")
            finally:
                conn.close()
            SOURCE_CACHE.clear(source_id)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect("/admin/sources"), token)


@router.post("/admin/sources/{source_id}/fetch")
def fetch_source_items(
    request: Request,
    source_id: str,
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = _sources_settings(request)
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            conn = connect(settings.paths.db_path)
            try:
                fetch_items(
                    conn,
                    _open_cipher(settings.paths),
                    source_id,
                    proxy=settings.upstream_proxy,
                )
            except RemoteSourceError:
                return _slide_session(
                    _redirect(f"/admin/sources?source_id={source_id}"), token
                )
            finally:
                conn.close()
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _redirect(f"/admin/sources?source_id={source_id}"), token
    )


@router.post("/admin/sources/{source_id}/import")
def import_source_items(
    request: Request,
    source_id: str,
    selected: list[str] = Form([]),
    csrf: str = Form(""),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    settings = _sources_settings(request)
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            conn = connect(settings.paths.db_path)
            try:
                if get_source(conn, source_id) is None:
                    return _fixed(404, "未找到")
            finally:
                conn.close()
            if not SOURCE_IMPORT_JOB.start(
                settings.paths, settings, source_id, list(selected)
            ):
                return _fixed(409, "已有导入任务运行中")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(
        _redirect(f"/admin/sources?source_id={source_id}"), token
    )


@router.get("/admin/sources/progress")
def source_import_progress(request: Request) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
            try:
                admin.authenticate(token)
            except AdminSessionInvalid:
                return _fixed(403, "请求被拒绝")
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    response = JSONResponse(SOURCE_IMPORT_JOB.snapshot())
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response
