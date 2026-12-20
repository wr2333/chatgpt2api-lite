"""管理面路由/模板静态白名单，以及依赖可用时的完整 HTTP 流程。

本机缺少 fastapi/httpx 时只运行静态检查并如实 skip HTTP 测试；绝不把 skip
当作通过，也不读取/列出任何真实凭据目录。
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import HAS_FASTAPI, settings_for

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
ROUTES_SOURCE = APP / "admin" / "routes.py"
MAIN_SOURCE = APP / "main.py"
TEMPLATES = APP / "templates"
STATIC = APP / "static"

ROUTE_DECORATOR_RE = re.compile(r'^@router\.(get|post)\("([^"]+)"\)$', re.MULTILINE)

RUNTIME_FIELDS = (
    "queue_max_concurrency",
    "queue_max_wait_seconds",
    "queue_retry_after_seconds",
    "media_retention_days",
    "refresh_interval_minutes",
    "routing_strategy",
)
EXPECTED_ROUTES = {
    ("get", "/"),
    ("get", "/admin/login"),
    ("post", "/admin/login"),
    ("post", "/admin/logout"),
    ("get", "/admin/password"),
    ("post", "/admin/password"),
    ("get", "/admin/settings"),
    ("post", "/admin/settings/api-keys"),
    ("post", "/admin/settings/api-keys/{key_id}/revoke"),
    ("post", "/admin/settings/runtime"),
    ("get", "/admin/accounts"),
    ("get", "/admin/accounts/import"),
    ("post", "/admin/accounts/import"),
    ("post", "/admin/accounts/import/confirm"),
    ("post", "/admin/accounts/import/cancel"),
    ("post", "/admin/accounts/{account_id}/enable"),
    ("post", "/admin/accounts/{account_id}/disable"),
    ("post", "/admin/accounts/{account_id}/refresh"),
    ("get", "/admin/accounts/{account_id}/credentials"),
    ("post", "/admin/accounts/{account_id}/credentials"),
    ("post", "/admin/accounts/batch-enable"),
    ("post", "/admin/accounts/batch-disable"),
    ("post", "/admin/accounts/batch-delete"),
    ("post", "/admin/accounts/refresh"),
    ("get", "/admin/accounts/refresh/progress"),
    ("get", "/admin/accounts/password-login/progress"),
    ("post", "/admin/accounts/export"),
    ("post", "/admin/accounts/{account_id}/delete"),
    ("get", "/admin/images"),
    ("get", "/admin/images/{image_id}/thumbnail"),
    ("post", "/admin/images/zip"),
    ("post", "/admin/images/compress"),
    ("get", "/admin/logs"),
    ("post", "/admin/accounts/password-login"),
    ("post", "/admin/accounts/{account_id}/password-login"),
    ("post", "/admin/accounts/import/remote"),
    ("get", "/admin/accounts/import/browser"),
    ("post", "/admin/accounts/import/browser"),
    ("post", "/admin/accounts/import/oauth/start"),
    ("post", "/admin/accounts/import/oauth/finish"),
    ("get", "/admin/sources"),
    ("post", "/admin/sources"),
    ("post", "/admin/sources/{source_id}/delete"),
    ("post", "/admin/sources/{source_id}/fetch"),
    ("post", "/admin/sources/{source_id}/import"),
    ("get", "/admin/sources/progress"),
    ("get", "/admin/images/{image_id}/content"),
    ("post", "/admin/images/{image_id}/download"),
    ("post", "/admin/images/{image_id}/delete"),
    ("post", "/admin/images/batch-delete"),
}

FORBIDDEN_IN_UI = (
    "/media",
    "/health",
    "/chat",
    "/responses",
    "/anthropic",
    "text/event-stream",
    "EventSource",
    "SSE",
    "accountFile",
    "httpx",
    "urllib.request",
    "socket",
)

SLIDING_FUNCTIONS = (
    "password_form",
    "settings_page",
    "create_api_key",
    "revoke_api_key",
    "update_runtime_settings",
    "accounts_page",
    "import_page",
    "import_upload",
    "import_confirm",
    "import_cancel",
    "_status_change",
    "delete_account",
    "images_page",
    "_image_content_preview",
    "download_image",
    "delete_image",
    "batch_delete_images",
)
NO_SLIDING_FUNCTIONS = (
    "root",
    "login_form",
    "login_submit",
    "logout",
    "image_content",
    "_content_not_found",
)
AUTH_CALLS = {
    "password_form": "admin.authenticate(token)",
    "settings_page": "admin.authenticate(token)",
    "create_api_key": "admin.authenticate_csrf(token, csrf)",
    "revoke_api_key": "admin.authenticate_csrf(token, csrf)",
    "update_runtime_settings": "admin.authenticate_csrf(token, csrf)",
    "accounts_page": "admin.authenticate(token)",
    "import_page": "admin.authenticate(token)",
    "import_upload": "admin.authenticate_csrf(token, csrf)",
    "import_confirm": "admin.authenticate_csrf(token, csrf)",
    "import_cancel": "admin.authenticate_csrf(token, csrf)",
    "_status_change": "admin.authenticate_csrf(token, csrf)",
    "delete_account": "admin.authenticate_csrf(token, csrf)",
    "images_page": "admin.authenticate(token)",
    "_image_content_preview": "admin.authenticate(token)",
    "download_image": "admin.authenticate_csrf(token, csrf)",
    "delete_image": "admin.authenticate_csrf(token, csrf)",
    "batch_delete_images": "admin.authenticate_csrf(token, csrf)",
}


def function_source(name: str) -> str:
    """取 ``def <name>`` 到下一个顶层 ``def`` 之间的源码（含尾部缩进体）。"""
    source = ROUTES_SOURCE.read_text(encoding="utf-8")
    match = re.search(rf"^def {re.escape(name)}\(", source, re.MULTILINE)
    if match is None:  # pragma: no cover - 防御性
        raise AssertionError(f"缺少函数 {name}")
    following = re.search(r"^def ", source[match.end() :], re.MULTILINE)
    end = match.end() + following.start() if following else len(source)
    return source[match.start() : end]


def services_context_lines(body: str) -> list[str]:
    """返回 ``with _services(...)`` 缩进体内的源码行（含嵌套层）。"""
    lines = body.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.strip().startswith("with _services(")),
        None,
    )
    if start is None:
        return []
    indent = len(lines[start]) - len(lines[start].lstrip())
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if not line.strip():
            continue
        if len(line) - len(line.lstrip()) <= indent:
            return lines[start + 1 : index]
    return lines[start + 1 :]


class AdminRouteStaticTests(unittest.TestCase):
    def test_route_decorators_are_exact_whitelist(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        actual = set(ROUTE_DECORATOR_RE.findall(source))
        self.assertEqual(actual, EXPECTED_ROUTES)

    def test_no_other_route_registration_helpers(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        for forbidden in (
            "add_api_route",
            "add_route",
            "include_router",
            "APIRouter(prefix",
            "@router.put",
            "@router.patch",
            "@router.delete",
        ):
            self.assertNotIn(forbidden, source)

    def test_main_only_mounts_static_and_admin_router(self) -> None:
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn("from app.admin.routes import router as admin_router", source)
        # main 只 include 管理面、对外 API、异步任务与媒体读取四个 router。
        self.assertEqual(source.count("include_router("), 4)
        self.assertIn("application.include_router(admin_router)", source)
        self.assertIn("application.include_router(api_router)", source)
        self.assertIn("application.include_router(tasks_router)", source)
        self.assertIn("application.include_router(media_router)", source)
        self.assertIn('application.mount("/static", StaticFiles(', source)
        self.assertEqual(source.count(".mount("), 1)
        self.assertIn("docs_url=None", source)
        self.assertIn("redoc_url=None", source)
        self.assertIn("openapi_url=None", source)

    def test_no_forbidden_endpoints_or_network_imports_in_ui(self) -> None:
        files = [
            ROUTES_SOURCE,
            MAIN_SOURCE,
            APP / "static" / "app.js",
            *sorted(TEMPLATES.glob("*.html")),
        ]
        for path in files:
            source = path.read_text(encoding="utf-8")
            for forbidden in FORBIDDEN_IN_UI:
                with self.subTest(file=path.name, forbidden=forbidden):
                    self.assertNotIn(forbidden, source)

    def test_cookie_and_csrf_constants_and_flags(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertIn('SESSION_COOKIE = "__Host-admin_session"', source)
        self.assertIn('PRELOGIN_COOKIE = "__Host-admin_login"', source)
        self.assertIn("SESSION_COOKIE_MAX_AGE_SECONDS = SESSION_IDLE_TTL_SECONDS", source)
        from app.admin.models import SESSION_ABSOLUTE_TTL_SECONDS, SESSION_IDLE_TTL_SECONDS
        self.assertEqual(SESSION_IDLE_TTL_SECONDS, 2_592_000)
        self.assertEqual(SESSION_ABSOLUTE_TTL_SECONDS, 2_592_000)
        self.assertIn("PRELOGIN_MAX_AGE_SECONDS = 600", source)
        self.assertIn("secure=True", source)
        self.assertIn("httponly=True", source)
        self.assertIn('samesite="lax"', source)
        self.assertIn('path="/"', source)
        self.assertIn("authenticate_csrf", source)
        self.assertIn("verify_prelogin_csrf", source)
        self.assertIn("ADMIN_PRELOGIN_CSRF_LABEL", (APP / "admin" / "models.py").read_text(encoding="utf-8"))

    def test_session_cookie_helper_uses_fixed_attributes_and_no_absolute_ttl(self) -> None:
        setter = function_source("_set_session_cookie")
        for expected in (
            "max_age=SESSION_COOKIE_MAX_AGE_SECONDS",
            'path="/"',
            "secure=True",
            "httponly=True",
            'samesite="lax"',
        ):
            self.assertIn(expected, setter)
        slider = function_source("_slide_session")
        self.assertIn("_set_session_cookie(response, token)", slider)
        self.assertNotIn("set_cookie(", slider)
        # 服务端绝对 30 天上限只由数据库拒绝；路由层绝不写入/延长。
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("ABSOLUTE", source)
        self.assertNotIn("12 * 3600", source)
        self.assertNotIn("43200", source)

    def test_sliding_cookie_only_after_successful_authentication(self) -> None:
        for name in SLIDING_FUNCTIONS:
            body = function_source(name)
            with self.subTest(function=name):
                self.assertIn("_slide_session(", body)
                self.assertLess(
                    body.index(AUTH_CALLS[name]),
                    body.index("_slide_session("),
                    msg=f"{name} 需先认证成功再重发滑动 cookie",
                )
        for name in NO_SLIDING_FUNCTIONS:
            with self.subTest(function=name):
                self.assertNotIn("_slide_session(", function_source(name))
        # 改密失败（400）只在 authenticate_csrf 成功后才滑动 cookie；
        # 成功路径仍清 cookie（见下一个用例）。
        submit = function_source("password_submit")
        self.assertIn("admin.authenticate_csrf(token, csrf)", submit)
        self.assertLess(
            submit.index("admin.authenticate_csrf(token, csrf)"),
            submit.index("_slide_session("),
            msg="password_submit 需先认证成功再重发滑动 cookie",
        )
        self.assertIn(
            'response = _redirect("/admin/login")\n'
            "    _clear_session(response)\n"
            "    return response",
            submit,
        )
        # 强制改密的跳转（设置页/创建/吊销/图片与导入页等）也按认证成功滑动。
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        # 浏览器导入页已合并到 /admin/accounts/import，因此少一处 must_change 跳转。
        self.assertEqual(
            source.count('_slide_session(_redirect("/admin/password"), token)'), 38
        )

    def test_sliding_never_replaces_clearing_or_error_responses(self) -> None:
        # 登出/改密成功仍然清 cookie，未认证跳转不重发。
        for name in ("logout", "password_submit"):
            body = function_source(name)
            with self.subTest(function=name):
                self.assertIn("_clear_session(response)", body)
        # 固定错误文本与登录页辅助函数绝不重发会话 cookie。
        for name in ("_fixed", "_redirect", "_begin_login", "_clear_session"):
            with self.subTest(function=name):
                body = function_source(name)
                self.assertNotIn("_slide_session(", body)
                self.assertNotIn("_set_session_cookie(", body)
        self.assertIn('return _redirect("/admin/login")', function_source("settings_page"))

    def test_login_failure_renders_outside_services_context(self) -> None:
        body = function_source("login_submit")
        context_lines = services_context_lines(body)
        self.assertTrue(context_lines)
        context = "\n".join(context_lines)
        # 失败标志设在连接上下文内，但错误登录页绝不在持连接时渲染（不开第二连接）。
        self.assertIn("failed = True", context)
        self.assertNotIn("_begin_login(", context)
        self.assertLess(body.index("failed = True"), body.index("_begin_login("))
        # 400 / 预登录 cookie / 固定文案语义不变（用户名原样回填，但不回显密码）。
        self.assertRegex(body, r"\n    if failed:\n")
        self.assertRegex(
            body,
            r'return _begin_login\(\s*request,\s*username=username,\s*'
            r'error="登录失败",\s*status_code=400,\s*\)',
        )
        self.assertNotIn("password=password", body)
        # 其它 _begin_login 调用点同样不得嵌在 _services 上下文内。
        self.assertNotIn("_begin_login(", "\n".join(services_context_lines(function_source("login_form"))))
        # _begin_login 自身是唯一开连接的地方，且不在任何外层连接内。
        helper = services_context_lines(function_source("_begin_login"))
        self.assertTrue(helper)
        self.assertNotIn("_services(", "\n".join(helper))

    def test_token_never_rendered_in_html_or_logged(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("print(", source)
        self.assertNotIn("logging", source)
        templates = [
            (TEMPLATES / name).read_text(encoding="utf-8")
            for name in ("login.html", "admin_password.html", "admin_settings.html")
        ]
        for text in templates:
            with self.subTest(template="session"):
                self.assertNotIn("session_token", text)
                self.assertNotIn("SESSION_COOKIE", text)
                self.assertNotIn("__Host-admin_session", text)
        render = function_source("_render_settings")
        self.assertNotIn("session_token", render)
        self.assertIn('"created_token": created_token', render)

    def test_per_request_services_are_closed_and_not_kept_in_state(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertIn("FieldCipher.from_secrets_dir", source)
        self.assertIn("AdminService(", source)
        self.assertIn("ApiKeyService(", source)
        self.assertIn("finally:\n        conn.close()", source)
        self.assertNotIn("state.admin", source)
        self.assertNotIn("state.conn", source)
        self.assertNotIn("state.cipher", source)
        self.assertNotIn("state.session", source)
        self.assertNotIn("state.token", source)
        self.assertNotIn("state.csrf", source)

    def test_security_headers_and_no_store_are_centralized(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertIn('response.headers["Cache-Control"] = "no-store"', source)
        self.assertIn('response.headers["Referrer-Policy"] = "no-referrer"', source)
        self.assertIn('response.headers["X-Frame-Options"] = "DENY"', source)

    def test_templates_have_csrf_and_no_username_or_secret_display(self) -> None:
        login = (TEMPLATES / "login.html").read_text(encoding="utf-8")
        password = (TEMPLATES / "admin_password.html").read_text(encoding="utf-8")
        settings = (TEMPLATES / "admin_settings.html").read_text(encoding="utf-8")
        for source in (login, password, settings):
            self.assertIn('name="csrf"', source)
        # 登录页含 username 输入（允许），但绝不回显任何密码值。
        self.assertIn('name="username"', login)
        self.assertIn('name="password" type="password"', login)
        self.assertNotIn('name="password" value=', login)
        self.assertNotIn('id="password" type="text"', login)
        self.assertNotIn("password_verifier", login + password + settings)
        self.assertNotIn("key_hash", login + password + settings)
        self.assertNotIn("token_hash", login + password + settings)
        self.assertIn("图片接口", settings)
        self.assertIn("created_token", settings)
        self.assertIn("key.prefix", settings)
        self.assertIn("key.revoked_at", settings)
        self.assertIn("/admin/settings/api-keys", settings)

    def test_account_templates_render_only_safe_fields(self) -> None:
        listing = (TEMPLATES / "admin_accounts.html").read_text(encoding="utf-8")
        confirm = (TEMPLATES / "admin_account_delete.html").read_text(encoding="utf-8")
        forbidden = (
            "account_id",
            "jwt_sub",
            "email_hash",
            "account.quota_snapshot",
            "access_token",
            "refresh_token",
            "id_token",
            "|safe",
            "<script",
            "onclick=",
            "javascript:",
        )
        for name, source in (("accounts", listing), ("delete", confirm)):
            for item in forbidden:
                with self.subTest(template=name, forbidden=item):
                    self.assertNotIn(item, source)
            self.assertIn('name="csrf"', source)
            self.assertIn("masked_id", source)
        # 密码输入框不得预填任何值（只允许空输入）
        self.assertNotIn('name="password" value=', listing)
        self.assertNotIn('name="secret_key" value=', listing)
        # 表单 action 可以使用本地 ID 执行已批准操作，但页面只展示掩码
        self.assertIn("/admin/accounts/{{ account.id }}/enable", listing)
        self.assertIn("/admin/accounts/{{ account.id }}/disable", listing)
        self.assertIn("/admin/accounts/{{ account.id }}/delete", listing)
        self.assertIn('name="confirm" value="{{ confirm_value }}"', confirm)
        self.assertIn("删除后不可恢复", confirm)
        self.assertIn("筛选", listing)
        toolbar_start = listing.index('class="toolbar toolbar--accounts"')
        toolbar = listing[toolbar_start : listing.index("</form>", toolbar_start)]
        self.assertEqual(toolbar.count('type="submit" form="batch-'), 0)
        batch_toolbar = listing[listing.index('class="toolbar toolbar--batch"'):]
        self.assertIn("刷新全部启用账号", batch_toolbar)
        self.assertIn("删除选中", batch_toolbar)
        self.assertIn('id="batch-refresh-all"', listing)
        self.assertIn('id="batch-refresh"', listing)
        self.assertIn('id="batch-enable"', listing)
        self.assertIn('id="batch-disable"', listing)
        self.assertIn('id="batch-export"', listing)
        self.assertIn('id="batch-export-all"', listing)
        self.assertIn("刷新全部启用账号", listing)
        self.assertIn("导出全部", listing)
        self.assertNotIn("button--small", toolbar)
        refresh_route = function_source("start_refresh_accounts")
        export_route = function_source("export_accounts")
        self.assertIn("accounts.list_ids(limit=None, only_enabled=True)", refresh_route)
        self.assertIn("accounts.list_ids(limit=None, only_enabled=False)", export_route)

    def test_frontend_ux_templates_include_requested_controls(self) -> None:
        accounts = (TEMPLATES / "admin_accounts.html").read_text(encoding="utf-8")
        images = (TEMPLATES / "admin_images.html").read_text(encoding="utf-8")
        logs = (TEMPLATES / "admin_logs.html").read_text(encoding="utf-8")
        settings = (TEMPLATES / "admin_settings.html").read_text(encoding="utf-8")
        sources = (TEMPLATES / "admin_sources.html").read_text(encoding="utf-8")
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        for marker in ('id="confirm-dialog"', 'id="confirm-dialog-message"'):
            self.assertIn(marker, base)
        for marker in ('quota_exhausted', 'name="q"', 'name="sort"', 'batch-select-all', 'id="batch-delete"', 'return_to', 'badge--warn', 'cell-ellipsis'):
            self.assertIn(marker, accounts)
        for marker in ('batch-select-all', 'data-lightbox-trigger', 'id="lightbox-dialog"', 'data-copy=', 'data-lightbox-download='):
            self.assertIn(marker, images)
        for marker in ('summary_24h', 'summary_7d', '("model",', '("error_code",', '("key_name",'):
            self.assertIn(marker, logs)
        self.assertIn('data-copy="{{ created_token }}"', settings)
        self.assertIn('data-confirm-message="确定吊销此 API 密钥？吊销后立即失效且无法恢复。"', settings)
        self.assertIn('data-confirm-message="确定删除该远端来源及其缓存条目？"', sources)
        self.assertIn('batch-select-all', sources)

    def test_runtime_settings_form_and_route_are_fixed(self) -> None:
        settings = (TEMPLATES / "admin_settings.html").read_text(encoding="utf-8")
        for name in RUNTIME_FIELDS:
            self.assertIn(f'name="{name}"', settings)
            self.assertIn(f'id="{name}"', settings)
        self.assertIn('action="/admin/settings/runtime"', settings)
        self.assertIn('name="csrf"', settings)
        self.assertIn("运行参数", settings)
        self.assertNotIn("|safe", settings)
        self.assertNotIn("<script", settings)
        self.assertNotIn("onclick=", settings)
        body = function_source("update_runtime_settings")
        for name in RUNTIME_FIELDS:
            self.assertIn(f'{name}: str = Form("")', body)
        self.assertIn("admin.authenticate_csrf(token, csrf)", body)
        self.assertIn("auth.must_change", body)
        self.assertIn("runtime.update(payload)", body)
        self.assertIn("except RuntimeSettingsError:", body)
        self.assertIn("error=INVALID_RUNTIME_SETTINGS", body)
        self.assertIn("status_code=400", body)
        self.assertIn('return _slide_session(_redirect("/admin/settings"), token)', body)
        self.assertLess(
            body.index("admin.authenticate_csrf(token, csrf)"),
            body.index("auth.must_change"),
        )
        self.assertLess(
            body.index("auth.must_change"), body.index("runtime.update(payload)")
        )
        # 固定重定向、无开放重定向、无审计、无任意键回显。
        self.assertNotIn("next=", body)
        self.assertNotIn("audit", body)
        self.assertNotIn("request.form", body)
        self.assertNotIn("queue.arbitrary", body)

    def test_navigation_contains_only_necessary_links(self) -> None:
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        # base 是唯一主导航：账号/图片/设置；日志与来源作为页内入口。
        for href, label in (
            ("/admin/accounts", "账号"),
            ("/admin/images", "图片"),
            ("/admin/settings", "设置"),
        ):
            with self.subTest(nav=href):
                self.assertIn(f'href="{href}"', base)
                self.assertRegex(base, rf'href="{href}"[^>]*>{label}</a>')
        self.assertEqual(base.count("<nav"), 1)
        self.assertEqual(base.count("topbar__nav"), 1)
        # 账号页不再自带导航（统一由 base 提供）。
        listing = (TEMPLATES / "admin_accounts.html").read_text(encoding="utf-8")
        self.assertNotIn("<nav", listing)
        self.assertNotIn('href="/admin/settings"', listing)
        self.assertNotIn('href="/admin/images"', listing)
        self.assertNotIn('href="/admin/logs"', listing)
        login = (TEMPLATES / "login.html").read_text(encoding="utf-8")
        self.assertNotIn("/admin/accounts", login)

    def test_delete_route_is_two_step_and_never_deletes_first(self) -> None:
        body = function_source("delete_account")
        self.assertIn("if confirm != DELETE_CONFIRM_VALUE:", body)
        self.assertIn("admin_account_delete.html", body)
        self.assertLess(
            body.index("admin_account_delete.html"), body.index("accounts.delete(")
        )
        self.assertIn("accounts.delete(account_id, actor=\"admin\", ip=None)", body)
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertIn('DELETE_CONFIRM_VALUE = "delete"', source)
        self.assertIn('ACCOUNTS_PATH = "/admin/accounts"', source)
        # 账号删除：仍无恢复/伪造确认；批量与 query 参数只允许出现在图片库路由
        for forbidden in ("restore", "confirm=1"):
            self.assertNotIn(forbidden, source)
        for name in ("delete_account", "accounts_page", "_status_change"):
            body = function_source(name)
            self.assertNotIn("bulk", body)
            self.assertNotIn("query_params", body)

    def test_account_status_routes_reuse_service_and_fixed_redirects(self) -> None:
        body = function_source("_status_change")
        self.assertIn('accounts.enable(account_id, actor="admin", ip=None)', body)
        self.assertIn('accounts.disable(account_id, actor="admin", ip=None)', body)
        self.assertIn('return _fixed(404, "未找到")', body)
        self.assertIn('return _fixed(400, "请求无效")', body)
        self.assertIn("_redirect_accounts(return_to", body)
        self.assertNotIn("_redirect(account_id", body)
        for name in ("enable_account", "disable_account"):
            handler = function_source(name)
            self.assertIn("_status_change(request, account_id, csrf", handler)
        page = function_source("accounts_page")
        self.assertIn("_parse_page(page)", page)
        self.assertIn('return _fixed(400, "请求无效")', page)
        self.assertIn("_parse_page", ROUTES_SOURCE.read_text(encoding="utf-8"))

    def test_account_route_and_template_action_suffixes_are_exact(self) -> None:
        suffixes = {
            path.rsplit("/", 1)[-1]
            for _method, path in EXPECTED_ROUTES
            if path.startswith("/admin/accounts/{account_id}/")
        }
        self.assertEqual(suffixes, {"enable", "disable", "refresh", "credentials", "password-login", "delete"})
        listing = (TEMPLATES / "admin_accounts.html").read_text(encoding="utf-8")
        confirm = (TEMPLATES / "admin_account_delete.html").read_text(encoding="utf-8")
        used = set(
            re.findall(
                r"/admin/accounts/\{\{ account\.id \}\}/([a-z-]+)", listing + confirm
            )
        )
        self.assertEqual(used, {"enable", "disable", "refresh", "credentials", "password-login", "delete"})
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        for forbidden in ("unexpected", "restore", "/{account_id}/{action}"):
            self.assertNotIn(forbidden, source + listing + confirm)
        self.assertNotIn("bulk", function_source("delete_account") + listing + confirm)

    def test_delete_first_step_rejects_malformed_id_as_fixed_400(self) -> None:
        body = function_source("delete_account")
        first_step = body[: body.index("accounts.delete(")]
        self.assertIn("except ValidationError:", first_step)
        self.assertIn('return _fixed(400, "请求无效")', first_step)
        self.assertIn('return _fixed(404, "未找到")', first_step)
        # 畸形本地 ID 固定 400，且必须先于通用 AccountError 分支
        self.assertLess(
            first_step.index("except ValidationError:"),
            first_step.index("except AccountError:"),
        )
        # 第一步仍只渲染确认页、绝不删除
        self.assertIn("admin_account_delete.html", first_step)
        self.assertNotIn("restore", first_step)
        self.assertNotIn("bulk", first_step)

    def test_static_js_has_no_sensitive_storage_or_network_logic(self) -> None:
        source = (STATIC / "app.js").read_text(encoding="utf-8")
        for forbidden in (
            "localStorage",
            "document.cookie",
            "XMLHttpRequest",
            "csrf",
            "token",
        ):
            self.assertNotIn(forbidden, source)
        # 只允许同源进度轮询：URL 来自服务端渲染的 data 属性。
        self.assertIn('fetch(progressUrl', source)
        self.assertIn('credentials: "same-origin"', source)

    def test_package_data_includes_templates_and_static(self) -> None:
        source = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"templates/*.html"', source)
        self.assertIn('"static/*"', source)



class AdminImageStaticTests(unittest.TestCase):
    """图片库（Phase 5C）：路由/模板/令牌边界静态约束。"""

    def setUp(self) -> None:
        self.source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.listing = (TEMPLATES / "admin_images.html").read_text(encoding="utf-8")
        self.confirm = self.listing
        self.batch = self.listing

    def test_image_routes_are_exactly_five(self) -> None:
        image_routes = {
            (method, path)
            for method, path in EXPECTED_ROUTES
            if path.startswith("/admin/images")
        }
        self.assertEqual(
            image_routes,
            {
                ("get", "/admin/images"),
                ("get", "/admin/images/{image_id}/content"),
                ("post", "/admin/images/{image_id}/download"),
                ("post", "/admin/images/{image_id}/delete"),
                ("post", "/admin/images/batch-delete"),
            ("get", "/admin/images/{image_id}/thumbnail"),
            ("post", "/admin/images/zip"),
            ("post", "/admin/images/compress"),
                    },
        )
        self.assertEqual(len(EXPECTED_ROUTES), 50)
        self.assertIn('IMAGES_PATH = "/admin/images"', self.source)

    def test_content_route_accepts_no_query_and_is_session_only(self) -> None:
        body = function_source("image_content")
        self.assertIn("request.query_params", body)
        self.assertIn("_content_not_found()", body)
        self.assertNotIn("multi_items", body)
        self.assertNotIn("download", body)
        # 已无令牌分支：预览分支只接受会话 cookie。
        preview = function_source("_image_content_preview")
        self.assertIn("admin.authenticate(token)", preview)
        self.assertIn("media.open_active_image(image_id)", preview)
        self.assertNotIn("query_params", preview)
        self.assertNotIn("tokens.", preview)
        self.assertNotIn("verify_media_path", preview)
        self.assertNotIn("_image_content_download", self.source)
        self.assertNotIn("DownloadTokenService", self.source)
        self.assertNotIn("download_content_url", self.source)

    def test_content_404_is_generic_and_headers_are_fixed(self) -> None:
        helper = function_source("_content_not_found")
        self.assertIn("status_code=404", helper)
        self.assertIn('response.headers["Cache-Control"] = "no-store"', helper)
        self.assertIn(
            'response.headers["X-Content-Type-Options"] = "nosniff"', helper
        )
        self.assertIn('response.headers["Referrer-Policy"] = "no-referrer"', helper)
        self.assertNotIn("detail", helper)
        self.assertNotIn("error", helper)
        file_helper = function_source("_file_response")
        self.assertIn("FileResponse(target, media_type=media_type", file_helper)
        self.assertIn("Referrer-Policy", file_helper)
        download = function_source("download_image")
        self.assertIn("filename=filename", download)
        self.assertIn("EXTENSIONS[record.format]", download)

    def test_download_returns_attachment_without_tokens(self) -> None:
        body = function_source("download_image")
        self.assertIn("admin.authenticate_csrf(token, csrf)", body)
        self.assertIn("media.open_active_image(image_id)", body)
        self.assertIn("filename=filename", body)
        self.assertIn("auth.must_change", body)
        # 不再签发一次性令牌，也不再重定向到 /content?download=…。
        self.assertNotIn("tokens.issue", body)
        self.assertNotIn("download_content_url", body)
        self.assertNotIn("_redirect(location)", body)
        # 明文令牌绝不进 HTML/模板/日志
        for template in (self.listing, self.confirm, self.batch):
            self.assertNotIn("?download=", template)
            self.assertNotIn("token_hash", template)
            self.assertNotIn("raw_token", template)
            self.assertNotIn("{{ token", template)
        self.assertNotIn("logger", self.source)
        self.assertNotIn("print(", self.source)

    def test_single_delete_is_immediate_after_fixed_confirmation(self) -> None:
        body = function_source("delete_image")
        self.assertIn('if confirm != DELETE_CONFIRM_VALUE:', body)
        self.assertIn('return _fixed(400, "请求无效")', body)
        self.assertIn("media.delete_result(image_id)", body)
        self.assertIn('_redirect(IMAGES_PATH)', body)
        self.assertNotIn("admin_image_delete.html", body)
        self.assertNotIn("media.image_summary(image_id)", body)

    def test_batch_prevalidates_before_delete_and_requires_fixed_confirmation(self) -> None:
        body = function_source("batch_delete_images")
        self.assertIn("require_batch_ids(selected)", body)
        self.assertLess(
            body.index("require_batch_ids(selected)"),
            body.index("media.batch_delete_results(clean_ids)"),
        )
        self.assertIn('if confirm != DELETE_CONFIRM_VALUE:', body)
        self.assertIn('return _fixed(400, "请求无效")', body)
        self.assertIn("media.batch_delete_results(clean_ids)", body)
        self.assertNotIn("admin_image_batch_delete.html", body)

    def test_image_delete_modal_is_in_listing_with_hidden_confirmation(self) -> None:
        self.assertIn('<dialog id="delete-dialog"', self.listing)
        self.assertIn('data-confirm-delete', self.listing)
        self.assertIn('name="confirm" value="delete"', self.listing)
        self.assertIn('data-batch-form', self.listing)
        script = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("form.requestSubmit()", script)
        self.assertIn('input.name = "selected"', script)
        self.assertNotIn("admin_image_delete.html", self.source)
        self.assertNotIn("admin_image_batch_delete.html", self.source)

    def test_image_templates_show_only_masked_safe_fields(self) -> None:
        forbidden = (
            "account_id",
            "sha256",
            "token_hash",
            "|safe",
            "<script",
            "onclick=",
            "javascript:",
        )
        for name, text in (
            ("images", self.listing),
            ("delete", self.confirm),
            ("batch", self.batch),
        ):
            for marker in forbidden:
                with self.subTest(template=name, marker=marker):
                    self.assertNotIn(marker, text)
            self.assertIn("masked_id", text)
            self.assertIn('name="csrf"', text)
        self.assertIn('name="confirm" value="delete"', self.listing)
        # Selected IDs are injected by app.js after confirmation; hidden batch form remains.
        self.assertIn('id="batch-delete-form"', self.listing)
        self.assertIn('action="/admin/images/{{ image.id }}/delete"', self.listing)
        self.assertIn('action="/admin/images/{{ image.id }}/download"', self.listing)
        self.assertIn('/admin/images/{{ image.id }}/content', self.listing)
        self.assertIn("筛选", self.listing)
        toolbar = self.listing[self.listing.index('class="toolbar toolbar--images"'):]
        for label in ("批量删除", "下载选中", "压缩 PNG"):
            self.assertIn(label, toolbar)
        self.assertNotIn("标签", self.listing)
        script = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("最多只能下载 20 张图片", script)
        self.assertNotIn('name="tag"', self.listing)

    def test_listing_actions_are_state_gated(self) -> None:
        """仅 active 显示预览/下载；expired 只留删除；deleted 无操作、无 checkbox。"""
        self.assertNotIn('image.state.value != "deleted"', self.listing)
        active_start = self.listing.index('{% if image.state.value == "active" %}')
        block_end = self.listing.index("{% endif %}", active_start)
        active_block = self.listing[active_start:block_end]

        # 只有 active：预览 + 下载 + 删除
        self.assertIn('/admin/images/{{ image.id }}/content', self.listing)
        self.assertIn('action="/admin/images/{{ image.id }}/download"', self.listing)
        self.assertIn('action="/admin/images/{{ image.id }}/delete"', self.listing)

        # deleted：没有任何操作分支
        self.assertNotIn('{% elif image.state.value', self.listing)
        self.assertNotIn('image.state.value == "deleted"', self.listing)

    def test_listing_checkbox_is_state_gated(self) -> None:
        """只给 active 渲染批量勾选框；deleted 行不可选中。"""
        # 模板中仅一处可见勾选框，且只包在 active 条件里
        self.assertEqual(self.listing.count('batch-select image-select'), 1)
        self.assertEqual(self.listing.count('type="checkbox"'), 2)  # select-all + active-row checkbox
        self.assertIn(
            '{% if image.state.value == "active" %}', self.listing
        )
        select_start = self.listing.index(
            '{% if image.state.value == "active" %}'
        )
        select_end = self.listing.index("{% endif %}", select_start)
        select_block = self.listing[select_start:select_end]
        self.assertIn('class="batch-select image-select"', select_block)
        self.assertIn('value="{{ image.id }}"', select_block)
        # 该条件块必须位于行内（先于操作列），且不是 deleted 的反向判断
        self.assertLess(
            select_start,
            self.listing.index('class="row-actions"'),
        )
        self.assertNotIn('"deleted"', select_block)
        # batch 表单本身仍合法：固定 action + csrf；勾选值由静态 JS 注入。
        self.assertIn('id="batch-delete-form"', self.listing)
        self.assertIn('action="/admin/images/batch-delete"', self.listing)
        self.assertIn('data-batch-form', self.listing)
        self.assertIn('id="batch-delete-form"', self.batch)

    def test_batch_submit_button_is_gated_by_has_selectable_images(self) -> None:
        """提交按钮只在 ``has_selectable_images`` 为真时渲染。"""
        self.assertEqual(self.listing.count('form="batch-delete-form"'), 1)
        button_index = self.listing.index('form="batch-delete-form"')
        gate_index = self.listing.index("{% if has_selectable_images %}")
        self.assertLess(gate_index, button_index)
        end_index = self.listing.index("{% endif %}", gate_index)
        self.assertLess(button_index, end_index)

    def test_images_page_maps_media_errors_like_other_media_routes(self) -> None:
        """图片库列表错误分流：ValidationError 固定 400，MediaStorageError 走统一映射。"""
        body = function_source("images_page")
        self.assertIn("_media_error_response(exc)", body)
        self.assertIn("except MediaStorageError as exc:", body)
        validation_start = body.index("except ValidationError:")
        validation_block = body[validation_start:body.index("except MediaStorageError", validation_start)]
        self.assertIn('return _fixed(400, "请求无效")', validation_block)
        # 不再把两类错误合并成一律 400
        self.assertNotIn("except (MediaStorageError, ValidationError)", body)

    def test_settings_navigation_has_images_entry(self) -> None:
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        self.assertIn('href="/admin/images"', base)
        # 设置页不再重复导航入口（统一由 base 提供），也没有磁盘水位字段。
        settings = (TEMPLATES / "admin_settings.html").read_text(encoding="utf-8")
        self.assertNotIn('href="/admin/images"', settings)
        self.assertNotIn("media_min_free_bytes", settings)
        self.assertNotIn("磁盘最小可用字节", settings)

    def test_image_routes_do_not_call_store_result_or_purge(self) -> None:
        for name in (
            "images_page",
            "image_content",
            "_image_content_preview",
            "download_image",
            "delete_image",
            "batch_delete_images",
        ):
            body = function_source(name)
            self.assertNotIn("store_result(", body)
            if name != "images_page":
                self.assertNotIn("purge_expired", body)
            self.assertNotIn("cleanup_orphan", body)


class AdminPageParserTests(unittest.TestCase):
    """不依赖 FastAPI：执行 ``routes.py`` 中 ``_parse_page`` 的真实源码。"""

    @staticmethod
    def _load() -> tuple[object, type[Exception]]:
        import ast

        class _InvalidPage(Exception):
            pass

        namespace: dict[str, object] = {"ValidationError": _InvalidPage}
        tree = ast.parse(function_source("_parse_page"))
        exec(compile(tree, "<_parse_page>", "exec"), namespace)  # noqa: S102
        return namespace["_parse_page"], _InvalidPage

    def test_absent_page_defaults_to_first_page(self) -> None:
        parse, _invalid = self._load()
        self.assertEqual(parse(""), 1)
        self.assertEqual(parse("1"), 1)
        self.assertEqual(parse("123456789"), 123456789)

    def test_whitespace_symbol_and_non_ascii_pages_are_rejected(self) -> None:
        parse, invalid = self._load()
        for raw in (
            " ",
            "   ",
            " 1",
            "1 ",
            "1" + chr(9),
            chr(9) + "1",
            chr(10) + "1",
            "+1",
            "-1",
            "1.0",
            "0x10",
            "1e3",
            "1_0",
            "1,0",
            "²",  # 上标 2：isdigit 为真但非 ASCII
            "١٢",  # 阿拉伯-印度数字
            "１",  # 全角 1
            "1234567890",  # 超长（10 位）
            "9" * 20,
            None,
            1,
            b"1",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(invalid):
                    parse(raw)

    def test_parse_page_no_longer_strips_input(self) -> None:
        body = function_source("_parse_page")
        self.assertNotIn("strip()", body)
        self.assertNotIn("strip(", body)
        self.assertNotIn("raw.strip", body)
        self.assertIn('if raw == "":', body)

class AdminTemplateRenderTests(unittest.TestCase):
    """不依赖 FastAPI 的模板渲染：确认账号页只输出掩码与安全字段。"""

    STATUS_LABELS = {"active": "可用", "disabled": "已禁用"}
    SOURCE_LABELS = {"cpa": "CPA", "txt": "TXT"}

    def _render(
        self, name: str, path: str = "/admin/settings", **context: object
    ) -> str:
        try:
            from jinja2 import Environment, FileSystemLoader, select_autoescape
        except ImportError:  # pragma: no cover - 依赖缺失时如实 skip
            self.skipTest("本机未安装 jinja2（禁止联网安装）")
        environment = Environment(
            loader=FileSystemLoader(str(TEMPLATES)),
            autoescape=select_autoescape(("html",)),
        )
        from app.admin.routes import templates as admin_templates

        environment.filters.update(admin_templates.env.filters)
        # base.html 需要 request.url.path 计算导航高亮；提供最小假请求。
        context.setdefault(
            "request", SimpleNamespace(url=SimpleNamespace(path=path))
        )
        return environment.get_template(name).render(**context)

    def _item(self):
        from app.accounts.models import AccountStatus, AdminAccountListItem, SourceType

        return AdminAccountListItem(
            id="a" * 32,
            source_type=SourceType.CPA,
            status=AccountStatus.ACTIVE,
            plan_type="plus",
            quota_reset_at=None,
            last_refresh_at=None,
            created_at="2025-01-01T00:00:00.000000Z",
            has_quota_snapshot=True,
            email_hint="u********@example.test",
        )

    def test_account_list_renders_masked_id_and_actions(self) -> None:
        html = self._render(
            "admin_accounts.html",
            csrf_token="c" * 64,
            accounts=[self._item()],
            page=1,
            page_size=25,
            total=1,
            total_pages=1,
            has_previous=False,
            has_next=False,
            status_value="",
            source_value="",
            status_labels=self.STATUS_LABELS,
            source_labels=self.SOURCE_LABELS,
        )
        self.assertIn("<code>aaaaaa…aaaaaa</code>", html)
        self.assertIn("可用", html)
        self.assertIn("CPA", html)
        self.assertIn("plus", html)
        self.assertIn("u********@example.test", html)
        self.assertIn('href="/admin/settings"', html)
        self.assertIn("/admin/accounts/" + "a" * 32 + "/disable", html)
        self.assertIn("/admin/accounts/" + "a" * 32 + "/delete", html)
        self.assertNotIn("上一页", html)
        self.assertNotIn("下一页", html)
        self.assertNotIn("&lt;", html)
        for match in re.finditer("a" * 32, html):
            prefix = html[: match.start()]
            self.assertTrue(
                prefix.endswith("/admin/accounts/") or prefix.endswith('value="')
            )
        # 空列表分支
        empty = self._render(
            "admin_accounts.html",
            csrf_token="c" * 64,
            accounts=[],
            page=1,
            page_size=25,
            total=0,
            total_pages=1,
            has_previous=False,
            has_next=False,
            status_value="active",
            source_value="",
            status_labels=self.STATUS_LABELS,
            source_labels=self.SOURCE_LABELS,
        )
        self.assertIn("暂无账号", empty)
        self.assertIn('value="active" selected', empty)

    def test_account_list_renders_pager_links_with_filters(self) -> None:
        html = self._render(
            "admin_accounts.html",
            csrf_token="c" * 64,
            accounts=[self._item()],
            page=2,
            page_size=25,
            total=26,
            total_pages=2,
            has_previous=True,
            has_next=False,
            status_value="active",
            source_value="txt",
            status_labels=self.STATUS_LABELS,
            source_labels=self.SOURCE_LABELS,
        )
        self.assertIn("第 2 / 2 页，共 26 个账号", html)
        self.assertIn(
            "/admin/accounts?page=1&amp;status=active&amp;source=txt", html
        )
        self.assertNotIn("?page=3", html)
        self.assertIn('value="active" selected', html)
        self.assertIn('value="txt" selected', html)

    def test_delete_confirm_template_renders_fixed_confirm_field(self) -> None:
        html = self._render(
            "admin_account_delete.html",
            csrf_token="c" * 64,
            account=self._item(),
            confirm_value="delete",
            status_labels=self.STATUS_LABELS,
            source_labels=self.SOURCE_LABELS,
        )
        self.assertIn("<code>aaaaaa…aaaaaa</code>", html)
        self.assertIn('name="confirm" value="delete"', html)
        self.assertIn('name="csrf"', html)
        self.assertIn("/admin/accounts/" + "a" * 32 + "/delete", html)
        for match in re.finditer("a" * 32, html):
            prefix = html[: match.start()]
            self.assertTrue(
                prefix.endswith("/admin/accounts/") or prefix.endswith('value="')
            )

    def test_settings_template_renders_runtime_inputs(self) -> None:
        from app.runtime_settings.models import (
            RUNTIME_SETTING_SPECS,
            decode_runtime_settings,
            format_runtime_values,
        )

        snapshot = decode_runtime_settings({"queue.max_wait_seconds": "42"})
        html = self._render(
            "admin_settings.html",
            csrf_token="c" * 64,
            keys=[],
            created_token=None,
            error="",
            runtime_text=format_runtime_values(snapshot.values),
            saved_fields=frozenset(
                spec.form_name
                for spec in RUNTIME_SETTING_SPECS
                if spec.key in snapshot.saved_keys
            ),
        )
        for spec in RUNTIME_SETTING_SPECS:
            self.assertIn(f'name="{spec.form_name}"', html)
        self.assertIn('value="42"', html)
        self.assertIn('value="3"', html)
        self.assertIn('value="7"', html)
        self.assertIn('value="360"', html)
        self.assertNotIn("media_min_free_bytes", html)
        self.assertNotIn("磁盘最小可用字节", html)
        self.assertIn("已保存", html)
        self.assertIn("默认", html)
        self.assertIn('action="/admin/settings/runtime"', html)
        self.assertNotIn("|safe", html)

    def test_login_template_still_renders_without_nav(self) -> None:
        html = self._render("login.html", csrf_token="c" * 64, error="")
        self.assertIn('name="csrf"', html)
        self.assertNotIn("/admin/accounts", html)

    def test_image_list_hides_checkbox_and_actions_for_deleted_rows(self) -> None:
        """已删除图片行：无勾选框、无预览/下载/删除；active/expired 仍可勾选。"""
        from app.media.admin import AdminImageListItem, ImageState

        def item(image_id: str, state: ImageState, *, expires: str | None, deleted: str | None):
            return AdminImageListItem(
                id=image_id,
                format="png",
                bytes=16,
                created_at="2025-01-01T00:00:00.000000Z",
                expires_at=expires,
                deleted_at=deleted,
                state=state,
            )

        active = item("a" * 32, ImageState.ACTIVE, expires=None, deleted=None)
        deleted = item(
            "c" * 32,
            ImageState.DELETED,
            expires=None,
            deleted="2025-02-01T00:00:00.000000Z",
        )
        html = self._render(
            "admin_images.html",
            csrf_token="f" * 64,
            images=[active, deleted],
            page=1,
            page_size=25,
            total=3,
            total_pages=1,
            has_previous=False,
            has_next=False,
            state_value="",
            format_value="",
            created_from="",
            created_to="",
            stats={},
            state_labels={
                "active": "可用",
                "deleted": "已删除",
            },
            format_labels={"png": "PNG", "jpeg": "JPEG", "webp": "WebP"},
            has_selectable_images=True,
        )

        # 批量表单本身仍合法：固定 action + csrf；只有 active 行可勾选
        self.assertIn('id="batch-delete-form"', html)
        self.assertIn('action="/admin/images/batch-delete"', html)
        self.assertIn('name="csrf"', html)
        self.assertEqual(html.count('type="checkbox"'), 2)  # select-all + active row
        # 1 个勾选框 + 1 个批量删除按钮都通过 form 属性归属 batch 表单
        self.assertEqual(html.count('form="batch-delete-form"'), 1)
        self.assertEqual(html.count('batch-select image-select'), 1)
        self.assertIn('type="submit" form="batch-delete-form"', html)

        rows = {}
        for chunk in html.split("<tr>")[1:]:
            row = chunk.split("</tr>")[0]
            for label, image in (
                ("active", active),
                ("deleted", deleted),
            ):
                if f"<code>{image.masked_id}</code>" in row:
                    rows[label] = row
        self.assertEqual(set(rows), {"active", "deleted"})

        self.assertIn('type="checkbox"', rows["active"])
        self.assertIn(f'/admin/images/{active.id}/content', rows["active"])
        self.assertIn(f'action="/admin/images/{active.id}/download"', rows["active"])
        self.assertIn(f'action="/admin/images/{active.id}/delete"', rows["active"])

        self.assertNotIn("checkbox", rows["deleted"])
        self.assertNotIn("selected", rows["deleted"])
        self.assertNotIn("/admin/images/", rows["deleted"])
        self.assertNotIn("预览", rows["deleted"])
        self.assertNotIn("下载", rows["deleted"])
        # 状态文案“已删除”仍会渲染，但行内不得有任何按钮或链接
        self.assertNotIn("<button", rows["deleted"])
        self.assertNotIn("<a ", rows["deleted"])

    def test_batch_submit_button_visibility_tracks_selectable_rows(self) -> None:
        """真渲染：仅 deleted 时无提交按钮（表单/CSRF 保留），active/expired 有。"""
        from app.media.admin import AdminImageListItem, ImageState

        def item(image_id: str, state: ImageState, *, expires: str | None, deleted: str | None):
            return AdminImageListItem(
                id=image_id,
                format="png",
                bytes=16,
                created_at="2025-01-01T00:00:00.000000Z",
                expires_at=expires,
                deleted_at=deleted,
                state=state,
            )

        active = item("a" * 32, ImageState.ACTIVE, expires=None, deleted=None)
        deleted = item(
            "c" * 32,
            ImageState.DELETED,
            expires=None,
            deleted="2025-02-01T00:00:00.000000Z",
        )
        common = dict(
            csrf_token="f" * 64,
            page=1,
            page_size=25,
            total_pages=1,
            has_previous=False,
            has_next=False,
            state_value="",
            format_value="",
            created_from="",
            created_to="",
            stats={},
            state_labels={
                "active": "可用",
                "deleted": "已删除",
            },
            format_labels={"png": "PNG", "jpeg": "JPEG", "webp": "WebP"},
        )
        submit = 'type="submit" form="batch-delete-form"'

        for label, images in (
            ("active", [active]),
        ):
            with self.subTest(case=label):
                html = self._render(
                    "admin_images.html",
                    images=images,
                    total=len(images),
                    has_selectable_images=True,
                    **common,
                )
                self.assertIn(submit, html)

        deleted_only = self._render(
            "admin_images.html",
            images=[deleted],
            total=1,
            has_selectable_images=False,
            **common,
        )
        # 无可勾选行：不可见“批量删除”提交按钮
        self.assertNotIn(submit, deleted_only)
        self.assertNotIn("批量删除", deleted_only)
        self.assertEqual(deleted_only.count('type="checkbox"'), 1)  # select-all only
        # batch 表单与 CSRF 仍保留（不引入新的隐藏提交入口）
        self.assertIn('id="batch-delete-form"', deleted_only)
        self.assertIn('action="/admin/images/batch-delete"', deleted_only)
        self.assertIn('name="csrf"', deleted_only)


if HAS_FASTAPI:
    import functools
    import os
    from unittest import mock

    from fastapi.testclient import TestClient

    from app.admin import initial
    from app.admin import routes as admin_routes
    from app.admin.routes import (
        PRELOGIN_COOKIE,
        SESSION_COOKIE,
    )
    from app.admin.models import DEFAULT_ADMIN_PASSWORD
    from app.db import connect
    from app.main import create_app
    from app.security.aead import FieldCipher
    from tests.support import bootstrap_for_tests
    from tests.test_accounts_support import insert_account_row, insert_secret_row

    NEW_PASSWORD = "changed-password-0123456789"
    NEW_USERNAME = "ops-admin"
    CSRF_RE = re.compile(r'name="csrf" value="([0-9a-f]{64})"')
    TOKEN_RE = re.compile(r"sk-lite-[A-Za-z0-9_-]{32,}")
    KEY_ID_RE = re.compile(r'/admin/settings/api-keys/([0-9a-f]{32})/revoke')


@unittest.skipUnless(HAS_FASTAPI, "本机未安装 fastapi/httpx（禁止联网安装）")
class AdminHttpFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = settings_for(Path(self._tmp.name))
        bootstrap_patcher = mock.patch(
            "app.main.bootstrap", lambda paths: bootstrap_for_tests(paths)
        )
        bootstrap_patcher.start()
        self.addCleanup(bootstrap_patcher.stop)
        cipher_patcher = mock.patch.object(
            admin_routes,
            "_open_cipher",
            lambda paths: FieldCipher.from_secrets_dir(
                paths.secrets_dir, allow_non_posix=os.name != "posix"
            ),
        )
        cipher_patcher.start()
        self.addCleanup(cipher_patcher.stop)
        self.app = create_app(self.settings)
        self.client = TestClient(
            self.app, base_url="https://testserver", follow_redirects=False
        )
        self.client.__enter__()
        self.addCleanup(self._close_client)
        self.initial_password = initial.read_initial_password(
            self.settings.paths.admin_initial_password_path,
            allow_non_posix=os.name != "posix",
        )

    def _close_client(self) -> None:
        self.client.__exit__(None, None, None)

    def _csrf(self, response) -> str:
        match = CSRF_RE.search(response.text)
        self.assertIsNotNone(match, msg=response.text)
        return match.group(1)

    def _login(self, password: str, username: str = "admin"):
        page = self.client.get("/admin/login")
        self.assertEqual(page.status_code, 200)
        csrf = self._csrf(page)
        return self.client.post(
            "/admin/login",
            data={"username": username, "password": password, "csrf": csrf},
        )

    def _current_csrf(self, path: str = "/admin/settings") -> str:
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200, msg=page.text)
        return self._csrf(page)

    def _session_cookie_headers(self, response) -> list[str]:
        return [
            value
            for value in response.headers.get_list("set-cookie")
            if value.startswith(f"{SESSION_COOKIE}=")
        ]

    def _assert_slide_cookie(self, response, token: str) -> None:
        headers = self._session_cookie_headers(response)
        self.assertEqual(len(headers), 1, msg=str(response.headers))
        header = headers[0]
        self.assertIn(f"{SESSION_COOKIE}={token}", header)
        for attr in ("Secure", "HttpOnly", "SameSite=lax", "Path=/", "Max-Age=2592000"):
            self.assertIn(attr, header)
        # 服务端 token 只出现在 Set-Cookie，绝不进 HTML。
        self.assertNotIn(token, response.text)

    def _assert_no_session_cookie(self, response) -> None:
        # 只允许“清除”会话 cookie（Max-Age=0），绝不允许重发滑动 cookie。
        for header in self._session_cookie_headers(response):
            self.assertIn("Max-Age=0", header, msg=str(response.headers))

    def test_sliding_session_cookie_on_authenticated_paths(self) -> None:
        # 未认证请求：跳转登录页，不重发会话 cookie。
        unauth = self.client.get("/admin/settings")
        self.assertEqual(unauth.status_code, 303)
        self._assert_no_session_cookie(unauth)

        login = self._login(self.initial_password)
        self.assertEqual(login.status_code, 303)
        token = self.client.cookies.get(SESSION_COOKIE)
        self.assertTrue(token)
        self.assertNotIn(token, login.text)

        # 强制改密 GET 重定向：认证成功后重发滑动 cookie（Max-Age 重置）。
        forced = self.client.get("/admin/settings")
        self.assertEqual(forced.status_code, 303)
        self.assertEqual(forced.headers["location"], "/admin/password")
        self._assert_slide_cookie(forced, token)

        # 改密页 GET：重发。
        password_page = self.client.get("/admin/password")
        self.assertEqual(password_page.status_code, 200)
        self._assert_slide_cookie(password_page, token)

        # 改密成功：清 cookie，绝不重发。
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": "admin",
                "new_password": NEW_PASSWORD,
                "csrf": self._csrf(password_page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        cleared = self._session_cookie_headers(changed)
        self.assertEqual(len(cleared), 1)
        self.assertIn("Max-Age=0", cleared[0])
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))

        # 重新登录后设置页 GET：重发。
        self.assertEqual(self._login(NEW_PASSWORD).status_code, 303)
        token = self.client.cookies.get(SESSION_COOKIE)
        self.assertTrue(token)
        settings_page = self.client.get("/admin/settings")
        self.assertEqual(settings_page.status_code, 200)
        self._assert_slide_cookie(settings_page, token)
        csrf = self._csrf(settings_page)

        # 认证/CSRF 失败：固定 403，不重发。
        denied = self.client.post(
            "/admin/settings/api-keys", data={"name": "slide-key", "csrf": "0" * 64}
        )
        self.assertEqual(denied.status_code, 403)
        self._assert_no_session_cookie(denied)

        # 创建成功与创建校验错误（400）：都重发滑动 cookie。
        created = self.client.post(
            "/admin/settings/api-keys", data={"name": "slide-key", "csrf": csrf}
        )
        self.assertEqual(created.status_code, 200)
        self._assert_slide_cookie(created, token)
        invalid = self.client.post(
            "/admin/settings/api-keys", data={"name": "", "csrf": csrf}
        )
        self.assertEqual(invalid.status_code, 400)
        self._assert_slide_cookie(invalid, token)

        # 吊销成功（303）：重发。
        key_id_match = KEY_ID_RE.search(created.text)
        self.assertIsNotNone(key_id_match, msg=created.text)
        revoked = self.client.post(
            f"/admin/settings/api-keys/{key_id_match.group(1)}/revoke",
            data={"csrf": csrf},
        )
        self.assertEqual(revoked.status_code, 303)
        self.assertEqual(revoked.headers["location"], "/admin/settings")
        self._assert_slide_cookie(revoked, token)

        # 登出：清 cookie，不重发。
        page = self.client.get("/admin/settings")
        self.assertEqual(page.status_code, 200)
        logged_out = self.client.post(
            "/admin/logout", data={"csrf": self._csrf(page)}
        )
        self.assertEqual(logged_out.status_code, 303)
        self._assert_no_session_cookie(logged_out)
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))

    def test_login_initial_force_change_create_list_revoke_and_logout(self) -> None:
        # 初始密码固定为短口令 admin（首次登录强制改密）。
        self.assertEqual(self.initial_password, DEFAULT_ADMIN_PASSWORD)
        # 登录页：预登录 cookie + 隐藏 CSRF。
        page = self.client.get("/admin/login")
        self.assertEqual(page.status_code, 200)
        self.assertIn(PRELOGIN_COOKIE, page.headers["set-cookie"])
        self.assertIn("Secure", page.headers["set-cookie"])
        self.assertIn("HttpOnly", page.headers["set-cookie"])
        self.assertIn("SameSite=lax", page.headers["set-cookie"])
        self.assertIn("Path=/", page.headers["set-cookie"])
        self.assertIn("Max-Age=600", page.headers["set-cookie"])
        self.assertEqual(page.headers["cache-control"], "no-store")
        csrf = self._csrf(page)

        # 缺少/错误 CSRF 固定 403，且不建立会话。
        missing = self.client.post(
            "/admin/login", data={"username": "admin", "password": self.initial_password}
        )
        self.assertEqual(missing.status_code, 403)
        self.assertEqual(missing.headers["cache-control"], "no-store")
        wrong = self.client.post(
            "/admin/login",
            data={"username": "admin", "password": self.initial_password, "csrf": "0" * 64},
        )
        self.assertEqual(wrong.status_code, 403)
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))

        # 初始密码登录：强制改密跳转 + __Host- 会话 cookie 属性。
        self.client.get("/admin/login")
        csrf = self._csrf(self.client.get("/admin/login"))
        success = self.client.post(
            "/admin/login",
            data={"username": "admin", "password": self.initial_password, "csrf": csrf},
        )
        self.assertEqual(success.status_code, 303)
        self.assertEqual(success.headers["location"], "/admin/password")
        session_cookie = success.headers.get("set-cookie", "")
        self.assertIn(SESSION_COOKIE, session_cookie)
        self.assertIn("Secure", session_cookie)
        self.assertIn("HttpOnly", session_cookie)
        self.assertIn("SameSite=lax", session_cookie)
        self.assertIn("Path=/", session_cookie)
        self.assertIn("Max-Age=2592000", session_cookie)

        # 强制改密期间禁止设置页与写操作。
        self.assertEqual(
            self.client.get("/admin/settings").headers["location"],
            "/admin/password",
        )
        password_page = self.client.get("/admin/password")
        self.assertEqual(password_page.status_code, 200)
        csrf = self._csrf(password_page)
        missing_csrf = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_password": NEW_PASSWORD,
            },
        )
        self.assertEqual(missing_csrf.status_code, 403)
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": "admin",
                "new_password": NEW_PASSWORD,
                "csrf": csrf,
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(changed.headers["location"], "/admin/login")
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))

        # 改密后新密码登录直接进入设置页。
        relogin = self._login(NEW_PASSWORD)
        self.assertEqual(relogin.status_code, 303)
        self.assertEqual(relogin.headers["location"], "/admin/accounts")

        # 设置页：创建前无 token，列表为空。
        settings_page = self.client.get("/admin/settings")
        self.assertEqual(settings_page.status_code, 200)
        self.assertNotIn("sk-lite-", settings_page.text)
        csrf = self._csrf(settings_page)

        # 创建：同一 no-store 响应展示 raw token 一次。
        created = self.client.post(
            "/admin/settings/api-keys",
            data={"name": "test-key", "csrf": csrf},
        )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.headers["cache-control"], "no-store")
        self.assertEqual(created.headers["referrer-policy"], "no-referrer")
        self.assertEqual(created.headers["x-frame-options"], "DENY")
        token_match = TOKEN_RE.search(created.text)
        self.assertIsNotNone(token_match, msg=created.text)
        raw_token = token_match.group(0)

        # 刷新（GET）后不再展示 token；列表只有安全字段。
        listed = self.client.get("/admin/settings")
        self.assertEqual(listed.status_code, 200)
        self.assertNotIn(raw_token, listed.text)
        self.assertIn("test-key", listed.text)
        key_id_match = KEY_ID_RE.search(listed.text)
        self.assertIsNotNone(key_id_match, msg=listed.text)
        key_id = key_id_match.group(1)

        # 吊销幂等；再次操作仍 303 回设置页。
        csrf = self._csrf(listed)
        revoked = self.client.post(
            f"/admin/settings/api-keys/{key_id}/revoke", data={"csrf": csrf}
        )
        self.assertEqual(revoked.status_code, 303)
        self.assertEqual(revoked.headers["location"], "/admin/settings")
        again = self.client.post(
            f"/admin/settings/api-keys/{key_id}/revoke", data={"csrf": csrf}
        )
        self.assertEqual(again.status_code, 303)
        revoked_page = self.client.get("/admin/settings")
        self.assertIn("已吊销", revoked_page.text)
        self.assertNotIn(raw_token, revoked_page.text)

        # 登出必须 CSRF；成功后会话清除并回到登录页。
        csrf = self._csrf(revoked_page)
        self.assertEqual(self.client.post("/admin/logout").status_code, 403)
        logged_out = self.client.post("/admin/logout", data={"csrf": csrf})
        self.assertEqual(logged_out.status_code, 303)
        self.assertEqual(logged_out.headers["location"], "/admin/login")
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))
        self.assertEqual(self.client.get("/admin/settings").status_code, 303)

    def test_login_failure_is_fixed_400_and_does_not_leak(self) -> None:
        page = self.client.get("/admin/login")
        csrf = self._csrf(page)
        failed = self.client.post(
            "/admin/login",
            data={"username": "admin", "password": "wrong-password-0123456789", "csrf": csrf},
        )
        self.assertEqual(failed.status_code, 400)
        self.assertEqual(failed.headers["cache-control"], "no-store")
        self.assertNotIn("wrong-password-0123456789", failed.text)
        # 错误登录页仍带预登录 cookie（固定 400 语义），但绝不下发会话 cookie。
        self.assertIn(PRELOGIN_COOKIE, failed.headers["set-cookie"])
        self.assertIn("Max-Age=600", failed.headers["set-cookie"])
        self._assert_no_session_cookie(failed)
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))

    def test_unknown_key_revoke_is_fixed_404(self) -> None:
        login = self._login(self.initial_password)
        self.assertEqual(login.status_code, 303)
        page = self.client.get("/admin/password")
        csrf = self._csrf(page)
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": "admin",
                "new_password": NEW_PASSWORD,
                "csrf": csrf,
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(self._login(NEW_PASSWORD).status_code, 303)
        csrf = self._current_csrf()
        missing = self.client.post(
            "/admin/settings/api-keys/" + "0" * 32 + "/revoke",
            data={"csrf": csrf},
        )
        self.assertEqual(missing.status_code, 404)
        self.assertNotIn("0" * 32, missing.text)

    def test_password_change_updates_username(self) -> None:
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        page = self.client.get("/admin/password")
        self.assertEqual(page.status_code, 200)
        # 改密页同时提供新用户名输入，并回填当前用户名。
        self.assertIn('name="new_username"', page.text)
        self.assertIn('value="admin"', page.text)
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": NEW_USERNAME,
                "new_password": NEW_PASSWORD,
                "csrf": self._csrf(page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(changed.headers["location"], "/admin/login")
        conn = connect(self.settings.paths.db_path)
        try:
            row = conn.execute(
                "SELECT username, must_change FROM admin_credentials WHERE id = 1"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual((row["username"], row["must_change"]), (NEW_USERNAME, 0))
        # 旧用户名不再可用；新用户名 + 新密码直接进设置页。
        self.assertEqual(self._login(NEW_PASSWORD).status_code, 400)
        relogin = self._login(NEW_PASSWORD, NEW_USERNAME)
        self.assertEqual(relogin.status_code, 303)
        self.assertEqual(relogin.headers["location"], "/admin/accounts")

    def _runtime_form(self, csrf: str, **overrides: str) -> dict[str, str]:
        data = {
            "queue_max_concurrency": "3",
            "queue_max_wait_seconds": "300",
            "queue_retry_after_seconds": "5",
            "media_retention_days": "7",
            "refresh_interval_minutes": "360",
            "routing_strategy": "fill",
            "csrf": csrf,
        }
        data.update(overrides)
        return data

    def test_runtime_settings_page_and_update_are_fixed(self) -> None:
        # 强制改密期间禁止写运行参数，跳转改密页。
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        password_page = self.client.get("/admin/password")
        blocked = self.client.post(
            "/admin/settings/runtime",
            data=self._runtime_form(self._csrf(password_page)),
        )
        self.assertEqual(blocked.status_code, 303)
        self.assertEqual(blocked.headers["location"], "/admin/password")
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": "admin",
                "new_password": NEW_PASSWORD,
                "csrf": self._csrf(password_page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(self._login(NEW_PASSWORD).status_code, 303)

        # 设置页渲染运行参数 + CSRF。
        settings_page = self.client.get("/admin/settings")
        self.assertEqual(settings_page.status_code, 200)
        self.assertIn('name="csrf"', settings_page.text)
        for name in RUNTIME_FIELDS:
            self.assertIn(f'name="{name}"', settings_page.text)
        self.assertIn('<option value="round_robin">轮询</option>', settings_page.text)
        self.assertIn('<option value="fill" selected>填充</option>', settings_page.text)
        self.assertIn('name="queue_max_concurrency" type="text" value="3"', settings_page.text)
        self.assertIn('name="media_retention_days" type="text" value="7"', settings_page.text)
        self.assertIn('name="refresh_interval_minutes" type="text" value="360"', settings_page.text)
        csrf = self._csrf(settings_page)

        # CSRF 失败固定 403，不写入。
        denied = self.client.post(
            "/admin/settings/runtime",
            data=self._runtime_form("0" * 64, queue_max_wait_seconds="42"),
        )
        self.assertEqual(denied.status_code, 403)

        # 合法更新：303 固定回设置页 + 滑动 cookie + 落库。
        updated = self.client.post(
            "/admin/settings/runtime",
            data=self._runtime_form(csrf, queue_max_wait_seconds="42", refresh_interval_minutes="0"),
        )
        self.assertEqual(updated.status_code, 303)
        self.assertEqual(updated.headers["location"], "/admin/settings")
        token = self.client.cookies.get(SESSION_COOKIE)
        self.assertTrue(token)
        self._assert_slide_cookie(updated, token)
        page = self.client.get("/admin/settings")
        self.assertIn('value="42"', page.text)
        self.assertIn('value="0"', page.text)
        self.assertIn("已保存", page.text)
        self.assertEqual(self._audit_actions(), [])

        # 非法输入固定 400 设置页，不回显提交值，且不落库。
        invalid = self.client.post(
            "/admin/settings/runtime",
            data=self._runtime_form(self._csrf(page), queue_max_wait_seconds="86401"),
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("设置值无效", invalid.text)
        self.assertNotIn("86401", invalid.text)
        self._assert_slide_cookie(invalid, token)
        after = self.client.get("/admin/settings")
        self.assertIn('value="42"', after.text)
        self.assertNotIn('value="86401"', after.text)

        # 已存在的非法已保存值 fail-closed 为固定 500，不渲染原始值。
        conn = connect(self.settings.paths.db_path)
        try:
            conn.execute(
                "UPDATE settings SET value_json = ? WHERE key = ?",
                ("{broken", "queue.max_wait_seconds"),
            )
            conn.commit()
        finally:
            conn.close()
        broken = self.client.get("/admin/settings")
        self.assertEqual(broken.status_code, 500)
        self.assertEqual(broken.headers["cache-control"], "no-store")
        self.assertNotIn("{broken", broken.text)


    # ------------------------------------------------------------ 账号页
    def _insert_account(self, local_id: str, **overrides: object) -> None:
        conn = connect(self.settings.paths.db_path)
        try:
            insert_account_row(conn, id=local_id, **overrides)
            conn.commit()
        finally:
            conn.close()

    def _insert_secret(self, local_id: str, field: str = "access_token") -> None:
        conn = connect(self.settings.paths.db_path)
        try:
            insert_secret_row(conn, local_id, field=field)
            conn.commit()
        finally:
            conn.close()

    def _account_row(self, local_id: str):
        conn = connect(self.settings.paths.db_path)
        try:
            return conn.execute(
                "SELECT status, disabled FROM accounts WHERE id = ?", (local_id,)
            ).fetchone()
        finally:
            conn.close()

    def _secret_count(self, local_id: str) -> int:
        conn = connect(self.settings.paths.db_path)
        try:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM account_secrets WHERE account_id = ?",
                    (local_id,),
                ).fetchone()[0]
            )
        finally:
            conn.close()

    def _audit_actions(self) -> list[str]:
        conn = connect(self.settings.paths.db_path)
        try:
            return [
                str(row[0])
                for row in conn.execute("SELECT action FROM audit_log ORDER BY id")
            ]
        finally:
            conn.close()

    def _unlock_accounts(self) -> str:
        """登录 → 强制改密 → 新密码重登，返回账号页 CSRF。"""
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        page = self.client.get("/admin/password")
        self.assertEqual(page.status_code, 200)
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": "admin",
                "new_password": NEW_PASSWORD,
                "csrf": self._csrf(page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(self._login(NEW_PASSWORD).status_code, 303)
        return self._current_csrf("/admin/accounts")

    def _assert_id_only_in_action_paths(self, text: str, local_id: str) -> None:
        occurrences = [match.start() for match in re.finditer(local_id, text)]
        self.assertTrue(occurrences, msg="表单 action 应包含本地 ID 以执行已批准操作")
        for index in occurrences:
            prefix = text[:index]
            self.assertTrue(
                prefix.endswith("/admin/accounts/") or prefix.endswith('value="'),
                msg="完整本地 ID 只允许出现在 action 路径或复选框值中",
            )

    def test_accounts_page_requires_authentication(self) -> None:
        unauth = self.client.get("/admin/accounts")
        self.assertEqual(unauth.status_code, 303)
        self.assertEqual(unauth.headers["location"], "/admin/login")
        self._assert_no_session_cookie(unauth)
        post = self.client.post("/admin/accounts/" + "a" * 32 + "/enable")
        self.assertEqual(post.status_code, 303)
        self.assertEqual(post.headers["location"], "/admin/login")
        self._assert_no_session_cookie(post)

    def test_accounts_page_is_masked_and_slides_session_cookie(self) -> None:
        local_id = "a" * 32
        self._insert_account(
            local_id,
            account_id="ext-visible-no",
            jwt_sub="sub-visible-no",
            email_hash="c" * 64,
            plan_type="plus",
            quota_snapshot='{"plan":"fake"}',
            quota_reset_at="2025-04-01T00:00:00.000000Z",
            last_refresh_at="2025-03-30T00:00:00.000000Z",
            created_at="2025-03-01T00:00:00.000000Z",
        )
        self._insert_secret(local_id)
        csrf = self._unlock_accounts()
        token = self.client.cookies.get(SESSION_COOKIE)
        page = self.client.get("/admin/accounts")
        self.assertEqual(page.status_code, 200, msg=page.text)
        self._assert_slide_cookie(page, token)
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertEqual(page.headers["referrer-policy"], "no-referrer")
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        self.assertIn("第 1 / 1 页", page.text)
        self.assertIn("共 1 个账号", page.text)
        self.assertIn("<code>aaaaaa\u2026aaaaaa</code>", page.text)
        self.assertIn("可用", page.text)
        self.assertIn("plus", page.text)
        self.assertIn("不限", page.text)
        # 敏感元数据绝不渲染
        for forbidden in (
            "ext-visible-no",
            "sub-visible-no",
            "c" * 64,
            '{"plan":"fake"}',
            "Bearer",
            "access_token",
        ):
            self.assertNotIn(forbidden, page.text)
        self._assert_id_only_in_action_paths(page.text, local_id)
        self.assertIn(f'name="csrf" value="{csrf}"', page.text)
        # 登录后 GET 不写审计
        self.assertEqual(self._audit_actions(), [])

    def test_accounts_filters_and_page_errors_are_fixed(self) -> None:
        self._insert_account("a" * 32, status="active")
        self._insert_account("b" * 32, status="disabled", disabled=1)
        self._insert_account("c" * 32, source_type="txt", status="active")
        self._unlock_accounts()

        active = self.client.get("/admin/accounts?status=active")
        self.assertEqual(active.status_code, 200)
        self.assertNotIn("bbbbbb\u2026bbbbbb", active.text)
        disabled = self.client.get("/admin/accounts?status=disabled")
        self.assertEqual(disabled.status_code, 200)
        self.assertIn("bbbbbb\u2026bbbbbb", disabled.text)
        self.assertNotIn("aaaaaa\u2026aaaaaa", disabled.text)
        txt = self.client.get("/admin/accounts?source=txt")
        self.assertEqual(txt.status_code, 200)
        self.assertIn("cccccc\u2026cccccc", txt.text)
        self.assertNotIn("aaaaaa\u2026aaaaaa", txt.text)
        combined = self.client.get("/admin/accounts?status=active&source=txt")
        self.assertEqual(combined.status_code, 200)
        self.assertIn("cccccc\u2026cccccc", combined.text)
        self.assertNotIn("aaaaaa\u2026aaaaaa", combined.text)
        # 上一页/下一页链接只在需要时出现，且回带已校验的筛选值
        many = self.client.get("/admin/accounts?status=active")
        self.assertNotIn("?page=2", many.text)

        for query in (
            "?status=bogus",
            "?source=bogus",
            "?page=0",
            "?page=2",
            "?page=abc",
            "?page=-1",
            "?page=99999999999999999999",
            "?page=%20",
            "?page=1%20",
            "?page=%2B1",
            "?page=%EF%BC%91",
            "?page=%C2%B2",
            "?page=1234567890",
        ):
            with self.subTest(query=query):
                failed = self.client.get("/admin/accounts" + query)
                self.assertEqual(failed.status_code, 400)
                self.assertNotIn("bogus", failed.text)
                self.assertNotIn("99999999999999999999", failed.text)

    def test_pagination_shows_next_and_previous_links(self) -> None:
        for index in range(26):
            self._insert_account(
                f"{index:032x}", created_at=f"2025-01-01T00:00:{index:02d}.000000Z"
            )
        self._unlock_accounts()
        first = self.client.get("/admin/accounts?status=active")
        self.assertEqual(first.status_code, 200)
        self.assertIn("第 1 / 2 页，共 26 个账号", first.text)
        self.assertIn("?page=2", first.text)
        self.assertNotIn("?page=0", first.text)
        second = self.client.get("/admin/accounts?page=2")
        self.assertEqual(second.status_code, 200)
        self.assertIn("第 2 / 2 页，共 26 个账号", second.text)
        self.assertIn("?page=1", second.text)
        self.assertNotIn("?page=3", second.text)

    def test_enable_and_disable_use_service_audit_and_fixed_errors(self) -> None:
        local_id = "d" * 32
        self._insert_account(local_id, status="active")
        csrf = self._unlock_accounts()

        missing_csrf = self.client.post(f"/admin/accounts/{local_id}/disable")
        self.assertEqual(missing_csrf.status_code, 403)
        self._assert_no_session_cookie(missing_csrf)
        self.assertEqual(self._account_row(local_id)["status"], "active")

        disabled = self.client.post(
            f"/admin/accounts/{local_id}/disable", data={"csrf": csrf}
        )
        self.assertEqual(disabled.status_code, 303)
        self.assertEqual(disabled.headers["location"], "/admin/accounts")
        self._assert_slide_cookie(disabled, self.client.cookies.get(SESSION_COOKIE))
        row = self._account_row(local_id)
        self.assertEqual((row["status"], row["disabled"]), ("disabled", 1))
        self.assertEqual(self._audit_actions(), ["account.status.change"])

        # 同态禁用：零写入/零审计，仍 303 回账号页
        noop = self.client.post(
            f"/admin/accounts/{local_id}/disable", data={"csrf": csrf}
        )
        self.assertEqual(noop.status_code, 303)
        self.assertEqual(self._audit_actions(), ["account.status.change"])

        enabled = self.client.post(
            f"/admin/accounts/{local_id}/enable", data={"csrf": csrf}
        )
        self.assertEqual(enabled.status_code, 303)
        self.assertEqual(enabled.headers["location"], "/admin/accounts")
        row = self._account_row(local_id)
        self.assertEqual((row["status"], row["disabled"]), ("active", 0))
        self.assertEqual(
            self._audit_actions(), ["account.status.change", "account.status.change"]
        )

        unknown = self.client.post(
            "/admin/accounts/" + "0" * 32 + "/enable", data={"csrf": csrf}
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertNotIn("0" * 32, unknown.text)
        malformed = self.client.post(
            "/admin/accounts/not-a-local-id/disable", data={"csrf": csrf}
        )
        self.assertEqual(malformed.status_code, 400)
        self.assertNotIn("not-a-local-id", malformed.text)

    def test_delete_requires_second_step_with_fixed_confirm(self) -> None:
        local_id = "e" * 32
        self._insert_account(local_id, plan_type="plus")
        self._insert_secret(local_id)
        self._insert_secret(local_id, field="password")
        csrf = self._unlock_accounts()

        # 第一步：无 confirm 只渲染确认页，绝不删除
        first = self.client.post(f"/admin/accounts/{local_id}/delete", data={"csrf": csrf})
        self.assertEqual(first.status_code, 200, msg=first.text)
        self.assertEqual(first.headers["cache-control"], "no-store")
        self._assert_slide_cookie(first, self.client.cookies.get(SESSION_COOKIE))
        self.assertIn("删除后不可恢复", first.text)
        self.assertIn("<code>eeeeee\u2026eeeeee</code>", first.text)
        self.assertIn('name="confirm" value="delete"', first.text)
        self.assertIn('name="csrf"', first.text)
        self._assert_id_only_in_action_paths(first.text, local_id)
        self.assertIsNotNone(self._account_row(local_id))
        self.assertEqual(self._secret_count(local_id), 2)
        self.assertEqual(self._audit_actions(), [])

        # 缺少/错误 CSRF、错误 confirm 都不删除
        no_csrf = self.client.post(f"/admin/accounts/{local_id}/delete")
        self.assertEqual(no_csrf.status_code, 403)
        bad_csrf = self.client.post(
            f"/admin/accounts/{local_id}/delete",
            data={"csrf": "0" * 64, "confirm": "delete"},
        )
        self.assertEqual(bad_csrf.status_code, 403)
        wrong_confirm = self.client.post(
            f"/admin/accounts/{local_id}/delete",
            data={"csrf": csrf, "confirm": "yes"},
        )
        self.assertEqual(wrong_confirm.status_code, 200)
        self.assertEqual(wrong_confirm.headers["cache-control"], "no-store")
        self.assertIsNotNone(self._account_row(local_id))
        self.assertEqual(self._audit_actions(), [])

        # 第二步：固定 confirm + CSRF 才删除（密文级联 + 删除审计）
        deleted = self.client.post(
            f"/admin/accounts/{local_id}/delete",
            data={"csrf": csrf, "confirm": "delete"},
        )
        self.assertEqual(deleted.status_code, 303)
        self.assertEqual(deleted.headers["location"], "/admin/accounts")
        self.assertIsNone(self._account_row(local_id))
        self.assertEqual(self._secret_count(local_id), 0)
        self.assertEqual(self._audit_actions(), ["account.delete"])
        self.assertEqual(self.client.post(
            f"/admin/accounts/{local_id}/delete",
            data={"csrf": csrf, "confirm": "delete"},
        ).status_code, 404)
        listed = self.client.get("/admin/accounts")
        self.assertEqual(listed.status_code, 200)
        self.assertIn("暂无账号", listed.text)
        self.assertNotIn("eeeeee\u2026eeeeee", listed.text)

    def test_delete_and_status_routes_reject_malformed_ids_as_fixed_400(self) -> None:
        csrf = self._unlock_accounts()
        malformed = "not-a-local-id"
        for suffix, data in (
            ("delete", {"csrf": csrf}),
            ("delete", {"csrf": csrf, "confirm": "delete"}),
            ("enable", {"csrf": csrf}),
            ("disable", {"csrf": csrf}),
        ):
            with self.subTest(suffix=suffix, data=sorted(data)):
                response = self.client.post(
                    f"/admin/accounts/{malformed}/{suffix}", data=data
                )
                self.assertEqual(response.status_code, 400, msg=response.text)
                self.assertNotIn(malformed, response.text)
        # 超长十六进制 ID 同样为畸形输入
        too_long = self.client.post(
            "/admin/accounts/" + "a" * 64 + "/delete", data={"csrf": csrf}
        )
        self.assertEqual(too_long.status_code, 400)
        self.assertNotIn("a" * 64, too_long.text)
        # 格式合法但不存在：两个步骤都固定 404
        for data in ({"csrf": csrf}, {"csrf": csrf, "confirm": "delete"}):
            with self.subTest(step=sorted(data)):
                unknown = self.client.post(
                    "/admin/accounts/" + "0" * 32 + "/delete", data=data
                )
                self.assertEqual(unknown.status_code, 404)
                self.assertNotIn("0" * 32, unknown.text)
        self.assertEqual(self._audit_actions(), [])

    def test_unregistered_accounts_subpath_is_404(self) -> None:
        local_id = "a" * 32
        self._insert_account(local_id)
        self._unlock_accounts()
        token = self.client.cookies.get(SESSION_COOKIE)
        self.assertTrue(token)
        for method in ("get", "post"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    f"/admin/accounts/{local_id}/unexpected"
                )
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(token, response.text)
                self.assertNotIn(local_id, response.text)
        # 已注册路径仍正常，证明 404 只来自未注册集合
        self.assertEqual(self.client.get("/admin/accounts").status_code, 200)

    def test_accounts_routes_respect_must_change(self) -> None:
        local_id = "f" * 32
        self._insert_account(local_id, status="disabled", disabled=1)
        # 初始密码登录：must_change 仍为真
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        token = self.client.cookies.get(SESSION_COOKIE)
        page = self.client.get("/admin/accounts")
        self.assertEqual(page.status_code, 303)
        self.assertEqual(page.headers["location"], "/admin/password")
        self._assert_slide_cookie(page, token)
        password_page = self.client.get("/admin/password")
        csrf = self._csrf(password_page)
        blocked = self.client.post(
            f"/admin/accounts/{local_id}/enable", data={"csrf": csrf}
        )
        self.assertEqual(blocked.status_code, 303)
        self.assertEqual(blocked.headers["location"], "/admin/password")
        blocked_delete = self.client.post(
            f"/admin/accounts/{local_id}/delete",
            data={"csrf": csrf, "confirm": "delete"},
        )
        self.assertEqual(blocked_delete.status_code, 303)
        self.assertEqual(blocked_delete.headers["location"], "/admin/password")
        row = self._account_row(local_id)
        self.assertEqual((row["status"], row["disabled"]), ("disabled", 1))
        self.assertEqual(self._audit_actions(), [])

    def test_batch_delete_and_safe_return_to(self) -> None:
        local_id = "d" * 32
        self._insert_account(local_id)
        csrf = self._unlock_accounts()
        response = self.client.post(
            "/admin/accounts/batch-delete",
            data={"csrf": csrf, "selected": [local_id], "return_to": "/admin/accounts?status=error&source=totp&q=abc&sort=fail_desc&page=2&notice=bad"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/admin/accounts?status=error&source=totp&q=abc&sort=fail_desc&page=2&notice=batch_deleted")
        for unsafe in ("https://evil.test", "//evil.test"):
            redirected = admin_routes._redirect_accounts(unsafe, notice="deleted")
            self.assertEqual(redirected.headers["location"], "/admin/accounts?notice=deleted")

    def test_only_error_refresh_uses_error_ids(self) -> None:
        from unittest import mock
        from app.accounts.service import AccountService

        csrf = self._unlock_accounts()
        captured = []
        with mock.patch.object(AccountService, "list_error_ids", return_value=("e" * 32,)), mock.patch.object(
            admin_routes.REFRESH_JOB, "start", side_effect=lambda _paths, _settings, ids: captured.extend(ids) or True
        ):
            response = self.client.post("/admin/accounts/refresh", data={"csrf": csrf, "only_error": "1"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(captured, ["e" * 32])

    def test_accounts_query_context_includes_query_sort_and_health(self) -> None:
        from unittest import mock
        from starlette.responses import Response

        self._unlock_accounts()
        contexts = []
        with mock.patch.object(admin_routes, "_html", side_effect=lambda _request, _template, context: contexts.append(context) or Response("ok")):
            response = self.client.get("/admin/accounts?q=alice&sort=quota_desc&page=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(contexts[0]["q"], "alice")
        self.assertEqual(contexts[0]["sort_value"], "quota_desc")
        self.assertIsInstance(contexts[0]["health"], dict)
        self.assertNotIn("notice=", contexts[0]["current_accounts_url"])

    def test_logs_filters_and_analytics_context(self) -> None:
        from unittest import mock
        from starlette.responses import Response

        self._unlock_accounts()
        contexts = []
        with mock.patch.object(admin_routes, "list_calls", return_value=((), 0)) as calls, mock.patch.object(
            admin_routes, "_html", side_effect=lambda _request, _template, context: contexts.append(context) or Response("ok")
        ):
            response = self.client.get("/admin/logs?model=gpt-test&error_code=bad&key_name=blue&window=7d")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls.call_args.kwargs["model"], "gpt-test")
        self.assertEqual(calls.call_args.kwargs["error_code"], "bad")
        self.assertEqual(calls.call_args.kwargs["key_name"], "blue")
        self.assertIn("summary_24h", contexts[0])
        self.assertIn("summary_7d", contexts[0])
        self.assertIn("filter_options", contexts[0])

@unittest.skipUnless(HAS_FASTAPI, "本机未安装 fastapi/httpx（禁止联网安装）")
class AdminImageHttpTests(unittest.TestCase):
    """图片库 HTTP 流程：登录/预览/一次性下载/双步删除/批量预校验。"""

    NEW_PASSWORD = "changed-password-0123456789"
    NEW_USERNAME = "ops-admin"
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

    def setUp(self) -> None:
        from app import admin as admin_package  # noqa: F401  (确保包可导入)
        from app.admin import initial
        from app.admin import routes as admin_routes
        from app.main import create_app
        from app.security.aead import FieldCipher
        from tests.support import bootstrap_for_tests

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = settings_for(Path(self._tmp.name))
        bootstrap_patcher = mock.patch(
            "app.main.bootstrap", lambda paths: bootstrap_for_tests(paths)
        )
        bootstrap_patcher.start()
        self.addCleanup(bootstrap_patcher.stop)
        cipher_patcher = mock.patch.object(
            admin_routes,
            "_open_cipher",
            lambda paths: FieldCipher.from_secrets_dir(
                paths.secrets_dir, allow_non_posix=os.name != "posix"
            ),
        )
        cipher_patcher.start()
        self.addCleanup(cipher_patcher.stop)
        self.app = create_app(self.settings)
        self.client = TestClient(
            self.app, base_url="https://testserver", follow_redirects=False
        )
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.paths = self.settings.paths
        self.initial_password = initial.read_initial_password(
            self.paths.admin_initial_password_path,
            allow_non_posix=os.name != "posix",
        )

    # ------------------------------------------------------------ 辅助
    def _csrf(self, response) -> str:
        match = CSRF_RE.search(response.text)
        self.assertIsNotNone(match, msg=response.text)
        return match.group(1)

    def _login(self, password: str, username: str = "admin"):
        page = self.client.get("/admin/login")
        csrf = self._csrf(page)
        return self.client.post(
            "/admin/login",
            data={"username": username, "password": password, "csrf": csrf},
        )

    def _sign_in(self) -> str:
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        page = self.client.get("/admin/password")
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": "admin",
                "new_password": self.NEW_PASSWORD,
                "csrf": self._csrf(page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(self._login(self.NEW_PASSWORD).status_code, 303)
        page = self.client.get("/admin/images")
        self.assertEqual(page.status_code, 200, msg=page.text)
        return self._csrf(page)

    def _seed(
        self,
        image_id: str,
        *,
        expires_in_days: int = 10,
        deleted: bool = False,
    ) -> None:
        from datetime import datetime, timedelta, timezone

        from app import db
        from app.media import repository, storage
        from app.media.models import format_utc

        storage.write_image(
            self.paths.media_dir, image_id=image_id, format="png", data=self.PNG
        )
        now = datetime.now(timezone.utc)
        conn = db.connect(self.paths.db_path)
        try:
            repository.insert_image(
                conn,
                image_id=image_id,
                account_id=None,
                format="png",
                size_bytes=len(self.PNG),
                sha256="a" * 64,
                path=f"images/{image_id}.png",
                created_at=format_utc(now - timedelta(days=2)),
                expires_at=format_utc(now + timedelta(days=expires_in_days)),
            )
            if deleted:
                repository.mark_deleted(
                    conn, image_id, deleted_at=format_utc(now)
                )
        finally:
            conn.close()

    def _deleted_at(self, image_id: str) -> str | None:
        from app import db

        conn = db.connect(self.paths.db_path)
        try:
            row = conn.execute(
                "SELECT deleted_at FROM images WHERE id = ?", (image_id,)
            ).fetchone()
            return None if row is None else row[0]
        finally:
            conn.close()

    def _file(self, image_id: str) -> Path:
        return self.paths.media_dir / "images" / f"{image_id}.png"

    # ------------------------------------------------------------ 用例
    def test_unauthenticated_paths_are_redirect_or_generic_404(self) -> None:
        listing = self.client.get("/admin/images")
        self.assertEqual(listing.status_code, 303)
        self.assertEqual(listing.headers["location"], "/admin/login")
        self.assertEqual(listing.headers["cache-control"], "no-store")
        content = self.client.get(f"/admin/images/{'1' * 32}/content")
        self.assertEqual(content.status_code, 404)
        self.assertEqual(content.content, b"")
        self.assertEqual(content.headers["cache-control"], "no-store")
        self.assertEqual(content.headers["x-content-type-options"], "nosniff")
        self.assertEqual(content.headers["referrer-policy"], "no-referrer")

    def test_list_media_errors_use_fixed_status_without_leaking(self) -> None:
        """图片库列表：MediaStorageError 按 code 分流，响应体不回显内部细节。"""
        from app.media.models import DB_FAILED, INVALID_INPUT, NOT_FOUND, media_error

        self._sign_in()
        cases = (
            (media_error(INVALID_INPUT), 400),
            (media_error(NOT_FOUND), 404),
            (media_error(DB_FAILED), 500),
        )
        with mock.patch.object(
            admin_routes.MediaService, "list_images", autospec=True
        ) as list_images:
            for exc, status in cases:
                with self.subTest(code=exc.code, status=status):
                    list_images.side_effect = exc
                    response = self.client.get("/admin/images")
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    for secret in (
                        exc.code,
                        "sqlite",
                        "Traceback",
                        "SELECT",
                    ):
                        self.assertNotIn(secret, response.text)
        # ValidationError 仍固定 400（非法页码）
        self.assertEqual(
            self.client.get("/admin/images?page=-1").status_code, 400
        )

    def test_list_preview_and_no_raw_token_in_html(self) -> None:
        image_id = "1" * 32
        self._seed(image_id)
        self._sign_in()
        listing = self.client.get("/admin/images")
        self.assertIn("111111...111111", listing.text)
        self.assertIn(f"/admin/images/{image_id}/content", listing.text)
        self.assertIn('class="dialog dialog--lightbox"', listing.text)
        self.assertNotIn("a" * 64, listing.text)
        preview = self.client.get(f"/admin/images/{image_id}/content")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers["content-type"], "image/png")
        self.assertEqual(preview.content, self.PNG)
        self.assertEqual(preview.headers["cache-control"], "no-store")
        self.assertEqual(preview.headers["x-content-type-options"], "nosniff")
        self.assertEqual(preview.headers["referrer-policy"], "no-referrer")
        for bad in (
            f"/admin/images/{image_id}/content?x=1",
            f"/admin/images/{image_id}/content?download=bad",
            f"/admin/images/{image_id}/content?download=a&download=b",
            f"/admin/images/{image_id}/content?download=a&x=1",
        ):
            with self.subTest(path=bad):
                self.assertEqual(self.client.get(bad).status_code, 404)

    def test_download_returns_attachment_directly(self) -> None:
        image_id = "2" * 32
        self._seed(image_id)
        csrf = self._sign_in()
        missing_csrf = self.client.post(
            f"/admin/images/{image_id}/download", data={}
        )
        self.assertEqual(missing_csrf.status_code, 403)
        downloaded = self.client.post(
            f"/admin/images/{image_id}/download", data={"csrf": csrf}
        )
        # 不再签发一次性令牌：直接 200 返回附件，无 303/Location。
        self.assertEqual(downloaded.status_code, 200)
        self.assertNotIn("location", downloaded.headers)
        self.assertEqual(downloaded.content, self.PNG)
        disposition = downloaded.headers["content-disposition"]
        self.assertIn("attachment", disposition)
        self.assertIn(f"{image_id}.png", disposition)
        self.assertEqual(downloaded.headers["cache-control"], "no-store")
        self.assertEqual(downloaded.headers["x-content-type-options"], "nosniff")
        self.assertEqual(downloaded.headers["referrer-policy"], "no-referrer")

    def test_content_query_never_substitutes_session_preview(self) -> None:
        image_id = "3" * 32
        self._seed(image_id)
        csrf = self._sign_in()
        self.assertTrue(csrf)
        # 携带任何 query 的预览一律 404，带会话也一样。
        for query in ("?download=bad", "?download=" + "a" * 43, "?x=1"):
            with self.subTest(query=query):
                self.assertEqual(
                    self.client.get(
                        f"/admin/images/{image_id}/content{query}"
                    ).status_code,
                    404,
                )
        # 无会话时无 query 的预览仍为 404（不泄露图片存在性）。
        self.client.cookies.clear()
        self.assertEqual(
            self.client.get(f"/admin/images/{image_id}/content").status_code, 404
        )
        # 无会话时下载入口仍要求登录（303 登录页）。
        anonymous = self.client.post(
            f"/admin/images/{image_id}/download", data={"csrf": "0" * 64}
        )
        self.assertEqual(anonymous.status_code, 303)
        self.assertEqual(anonymous.headers["location"], "/admin/login")

    def test_single_delete_requires_confirmation_and_soft_deletes_immediately(self) -> None:
        image_id = "4" * 32
        self._seed(image_id)
        csrf = self._sign_in()
        first = self.client.post(
            f"/admin/images/{image_id}/delete", data={"csrf": csrf}
        )
        self.assertEqual(first.status_code, 400)
        self.assertTrue(self._file(image_id).is_file())
        self.assertIsNone(self._deleted_at(image_id))
        second = self.client.post(
            f"/admin/images/{image_id}/delete",
            data={"csrf": csrf, "confirm": "delete"},
        )
        self.assertEqual(second.status_code, 303)
        self.assertEqual(second.headers["location"], "/admin/images")
        self.assertFalse(self._file(image_id).exists())
        self.assertIsNotNone(self._deleted_at(image_id))
        self.assertEqual(
            self.client.get(f"/admin/images/{image_id}/content").status_code, 404
        )

    def test_batch_delete_requires_confirmation_and_prevalidates(self) -> None:
        first_id = "5" * 32
        second_id = "6" * 32
        self._seed(first_id)
        self._seed(second_id)
        csrf = self._sign_in()
        payload = {"csrf": csrf, "selected": [first_id, second_id]}
        preview = self.client.post("/admin/images/batch-delete", data=payload)
        self.assertEqual(preview.status_code, 400)
        self.assertTrue(self._file(first_id).is_file())
        self.assertTrue(self._file(second_id).is_file())
        confirmed = self.client.post(
            "/admin/images/batch-delete",
            data={**payload, "confirm": "delete"},
        )
        self.assertEqual(confirmed.status_code, 303)
        self.assertFalse(self._file(first_id).exists())
        self.assertFalse(self._file(second_id).exists())
        self.assertIsNotNone(self._deleted_at(first_id))
        self.assertIsNotNone(self._deleted_at(second_id))
        # 任一缺失：固定 404 且不删已有图片
        third_id = "7" * 32
        self._seed(third_id)
        missing = self.client.post(
            "/admin/images/batch-delete",
            data={
                "csrf": csrf,
                "selected": [third_id, "f" * 32],
                "confirm": "delete",
            },
        )
        self.assertEqual(missing.status_code, 404)
        self.assertTrue(self._file(third_id).is_file())
        self.assertIsNone(self._deleted_at(third_id))
        malformed = self.client.post(
            "/admin/images/batch-delete",
            data={"csrf": csrf, "selected": ["bad"], "confirm": "delete"},
        )
        self.assertEqual(malformed.status_code, 400)

    def test_must_change_redirects_before_image_pages(self) -> None:
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        page = self.client.get("/admin/images")
        self.assertEqual(page.status_code, 303)
        self.assertEqual(page.headers["location"], "/admin/password")
        content = self.client.get(f"/admin/images/{'1' * 32}/content")
        self.assertEqual(content.status_code, 303)
        self.assertEqual(content.headers["location"], "/admin/password")


if __name__ == "__main__":
    unittest.main()
