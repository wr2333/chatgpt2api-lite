"""Phase 4C/4E/5C + 账号导入入口 管理面 HTTP 接线（唯一允许的管理路由集合）。

边界：
* 只注册任务白名单中的 23 个 GET/POST 与 ``/static`` 挂载（Phase 5C 新增
  ``/admin/images`` 图片库 5 条、账号导入入口 4 条）；
* 每个请求在同一同步调用栈内打开 SQLite 连接、构造 ``FieldCipher`` /
  ``AdminService`` / ``ApiKeyService`` / ``AccountService``，并在 ``finally``
  关闭；不把连接、密钥或 token 放入 ``app.state``；
* 登录前 CSRF 使用独立 ``__Host-`` cookie 的随机 seed + 域隔离摘要，
  登录后 CSRF 由会话服务派生；所有非 GET 都校验 CSRF；
* 服务端闲置窗口（30 分钟）滑动后，只在管理员会话校验成功的非清 cookie
  响应上重发同名 ``__Host-`` session cookie（``Max-Age=1800``），避免浏览器
  cookie 先于服务端闲置窗口过期；绝对 12 小时仍由数据库拒绝，绝不写入或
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
  ``<media_tmp_dir>/imports`` 受限暂存（沿用 8 MiB 单文件 / 32 MiB 总量 /
  1 小时 TTL），再用无状态 ``ImportService`` 渲染不含凭据的预览；确认/取消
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

import re
import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.accounts.models import (
    AccountError,
    AccountNotFound,
    AccountStatus,
    AdminAccountPage,
    InvalidTransition,
    SourceType,
    ValidationError,
)
from app.accounts.service import AccountService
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
from app.media.downloads import DownloadTokenService, download_content_url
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

# 管理面固定路径常量：重定向目标只来自这里，绝不接受外部输入。
ACCOUNTS_PATH = "/admin/accounts"
IMAGES_PATH = "/admin/images"
# 删除双步确认的固定值（第二个请求必须原样回传，不参与任何重定向）。
DELETE_CONFIRM_VALUE = "delete"

# 图片库展示标签（固定白名单，不回显任何未通过白名单的输入）。
IMAGE_STATE_LABELS = {
    ImageState.ACTIVE.value: "有效",
    ImageState.EXPIRED.value: "已过期",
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
def _media_services(
    request: Request,
) -> Iterator[tuple[AdminService, MediaService, DownloadTokenService]]:
    """单请求同步上下文：管理会话 + 媒体 + 下载令牌，finally 关闭连接。"""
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
        tokens = DownloadTokenService(conn, cipher)
        yield admin, media, tokens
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
    with _services(request) as (admin, _api_keys, _accounts, _runtime):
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
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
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
        with _services(request) as (admin, _api_keys, _accounts, _runtime):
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
    queue_capacity: str = Form(""),
    queue_max_wait_seconds: str = Form(""),
    queue_retry_after_seconds: str = Form(""),
    media_retention_days: str = Form(""),
    media_url_ttl_seconds: str = Form(""),
    media_min_free_ratio: str = Form(""),
    media_min_free_bytes: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """固定 8 字段运行参数更新：认证 → CSRF → must_change → 全字段校验/原子写。

    非法输入固定 400 重新渲染设置页（不回显任何提交值），成功 303 回固定
    ``/admin/settings``；不新增审计动作、不写审计、不接受任意键。
    """
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    payload: dict[str, object] = {
        "queue_max_concurrency": queue_max_concurrency,
        "queue_capacity": queue_capacity,
        "queue_max_wait_seconds": queue_max_wait_seconds,
        "queue_retry_after_seconds": queue_retry_after_seconds,
        "media_retention_days": media_retention_days,
        "media_url_ttl_seconds": media_url_ttl_seconds,
        "media_min_free_ratio": media_min_free_ratio,
        "media_min_free_bytes": media_min_free_bytes,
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
        },
    )


@router.get("/admin/accounts")
def accounts_page(
    request: Request,
    status: str = "",
    source: str = "",
    page: str = "",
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
                )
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
    return _slide_session(_render_import(request, auth), token)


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
    return _slide_session(_redirect(ACCOUNTS_PATH), token)


@router.post("/admin/accounts/{account_id}/enable")
def enable_account(
    request: Request,
    account_id: str,
    csrf: str = Form(""),
) -> Response:
    return _status_change(request, account_id, csrf, target=AccountStatus.ACTIVE)


@router.post("/admin/accounts/{account_id}/disable")
def disable_account(
    request: Request,
    account_id: str,
    csrf: str = Form(""),
) -> Response:
    return _status_change(request, account_id, csrf, target=AccountStatus.DISABLED)


@router.post("/admin/accounts/{account_id}/delete")
def delete_account(
    request: Request,
    account_id: str,
    confirm: str = Form(""),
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
    return _slide_session(_redirect(ACCOUNTS_PATH), token)


# --------------------------------------------------------------- 图片库（Phase 5C）
def _render_images(
    request: Request,
    auth: SessionAuth,
    listing: object,
    *,
    state_value: str,
    format_value: str,
) -> Response:
    return _html(
        request,
        "admin_images.html",
        {
            "csrf_token": auth.csrf_token,
            "images": listing.items,
            "page": listing.page,
            "page_size": listing.page_size,
            "total": listing.total,
            "total_pages": listing.total_pages,
            "has_previous": listing.has_previous,
            "has_next": listing.has_next,
            "state_value": state_value,
            "format_value": format_value,
            "state_labels": IMAGE_STATE_LABELS,
            "format_labels": IMAGE_FORMAT_LABELS,
            "has_selectable_images": any(
                image.state in (ImageState.ACTIVE, ImageState.EXPIRED)
                for image in listing.items
            ),
        },
    )


@router.get("/admin/images")
def images_page(
    request: Request,
    state: str = "",
    format: str = "",
    page: str = "",
) -> Response:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    state_filter: ImageState | None = None
    format_filter: str | None = None
    try:
        with _media_services(request) as (admin, media, _tokens):
            try:
                auth = admin.authenticate(token)
            except AdminSessionInvalid:
                response = _redirect("/admin/login")
                _clear_session(response)
                return response
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                state_filter = (
                    ImageState.ACTIVE if not state else ImageState.parse(state)
                )
                format_filter = None if not format else format
                listing = media.list_images(
                    page=_parse_page(page),
                    state=state_filter,
                    format=format_filter,
                )
            except ValidationError:
                # 非法页码固定 400，不回显任何输入
                return _fixed(400, "请求无效")
            except MediaStorageError as exc:
                # 非法筛选 400 / not_found 404 / 其它（含 db_failed）500，不回显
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
        ),
        token,
    )


@router.get("/admin/images/{image_id}/content")
def image_content(request: Request, image_id: str) -> Response:
    """图片内容：空 query 走会话预览；恰好一个 ``download`` query 走一次性令牌。

    两条分支**互不代偿**：令牌分支绝不接受会话 cookie，预览分支拒绝任何
    query（包括 ``download``）。所有失败统一空体 404 + 固定安全头。
    """
    query_items = request.query_params.multi_items()
    if not query_items:
        return _image_content_preview(request, image_id)
    if len(query_items) != 1 or query_items[0][0] != "download":
        return _content_not_found()
    return _image_content_download(request, image_id, query_items[0][1])


def _image_content_preview(request: Request, image_id: str) -> Response:
    """会话预览分支：绝不使用公开签名路由，也不接受任何 query 参数。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _content_not_found()
    try:
        with _media_services(request) as (admin, media, _tokens):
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


def _image_content_download(
    request: Request, image_id: str, raw_token: str
) -> Response:
    """一次性令牌分支：先原子消费绑定令牌，再打开活跃图片。"""
    try:
        with _media_services(request) as (_admin, media, tokens):
            if not tokens.consume(raw_token, image_id):
                return _content_not_found()
            try:
                record, target = media.open_active_image(image_id)
            except MediaStorageError:
                return _content_not_found()
            media_type = mime_for_format(record.format)
            filename = f"{record.id}.{EXTENSIONS[record.format]}"
    except AdminError:
        return _content_not_found()
    except Exception:
        return _content_not_found()
    return _file_response(target, media_type, filename=filename)


@router.post("/admin/images/{image_id}/download")
def download_image(
    request: Request,
    image_id: str,
    csrf: str = Form(""),
) -> Response:
    """签发一次性下载令牌；明文只出现在一次 303 Location 中。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, _media, tokens):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                raw_token = tokens.issue(image_id)
                location = download_content_url(image_id, raw_token)
            except MediaStorageError as exc:
                return _media_error_response(exc)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect(location), token)


@router.post("/admin/images/{image_id}/delete")
def delete_image(
    request: Request,
    image_id: str,
    confirm: str = Form(""),
    csrf: str = Form(""),
) -> Response:
    """软删除双步确认：同一路径；首个无 ``confirm`` 的请求只渲染确认页。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, media, _tokens):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            if confirm != DELETE_CONFIRM_VALUE:
                # 第一步：只读取安全单项视图并渲染确认页，绝不删除
                try:
                    item = media.image_summary(image_id)
                except MediaStorageError as exc:
                    return _media_error_response(exc)
                if item is None or item.state is ImageState.DELETED:
                    return _fixed(404, "未找到")
                return _slide_session(
                    _html(
                        request,
                        "admin_image_delete.html",
                        {
                            "csrf_token": auth.csrf_token,
                            "image": item,
                            "confirm_value": DELETE_CONFIRM_VALUE,
                            "state_labels": IMAGE_STATE_LABELS,
                            "format_labels": IMAGE_FORMAT_LABELS,
                        },
                    ),
                    token,
                )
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
    """批量软删除双步确认：第一步只展示安全列表，第二步重新校验后再删除。"""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return _redirect("/admin/login")
    try:
        with _media_services(request) as (admin, media, _tokens):
            try:
                auth = admin.authenticate_csrf(token, csrf)
            except AdminAuthenticationError:
                return _fixed(403, "请求被拒绝")
            if auth.must_change:
                return _slide_session(_redirect("/admin/password"), token)
            try:
                clean_ids = require_batch_ids(selected)
            except MediaStorageError:
                return _fixed(400, "请求无效")
            if confirm != DELETE_CONFIRM_VALUE:
                # 第一步：只读安全列表，绝不删除
                try:
                    items = media.image_summaries(clean_ids)
                except MediaStorageError as exc:
                    return _media_error_response(exc)
                return _slide_session(
                    _html(
                        request,
                        "admin_image_batch_delete.html",
                        {
                            "csrf_token": auth.csrf_token,
                            "images": items,
                            "confirm_value": DELETE_CONFIRM_VALUE,
                            "state_labels": IMAGE_STATE_LABELS,
                            "format_labels": IMAGE_FORMAT_LABELS,
                        },
                    ),
                    token,
                )
            try:
                # 第二步：服务层重新校验全部 ID，任一非法即不写任何 deleted_at
                media.batch_delete_results(clean_ids)
            except MediaStorageError as exc:
                return _media_error_response(exc)
    except AdminError:
        return _fixed(500, "服务器错误")
    except Exception:
        return _fixed(500, "服务器错误")
    return _slide_session(_redirect(IMAGES_PATH), token)
