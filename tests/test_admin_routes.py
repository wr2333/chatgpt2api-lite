"""管理面路由/模板静态白名单，以及依赖可用时的完整 HTTP 流程。

本机缺少 fastapi/httpx 时只运行静态检查并如实 skip HTTP 测试；绝不把 skip
当作通过，也不读取/列出任何真实凭据目录。
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from tests.support import HAS_FASTAPI, settings_for

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
ROUTES_SOURCE = APP / "admin" / "routes.py"
MAIN_SOURCE = APP / "main.py"
TEMPLATES = APP / "templates"
STATIC = APP / "static"

ROUTE_DECORATOR_RE = re.compile(r'^@router\.(get|post)\("([^"]+)"\)$', re.MULTILINE)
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
}

FORBIDDEN_IN_UI = (
    "/v1",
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
    "urllib",
    "socket",
)

SLIDING_FUNCTIONS = ("password_form", "settings_page", "create_api_key", "revoke_api_key")
NO_SLIDING_FUNCTIONS = ("root", "login_form", "login_submit", "logout", "password_submit")
AUTH_CALLS = {
    "password_form": "admin.authenticate(token)",
    "settings_page": "admin.authenticate(token)",
    "create_api_key": "admin.authenticate_csrf(token, csrf)",
    "revoke_api_key": "admin.authenticate_csrf(token, csrf)",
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
        # Phase 4D：main 只 include 管理面与对外 API 两个 router。
        self.assertEqual(source.count("include_router("), 2)
        self.assertIn("application.include_router(admin_router)", source)
        self.assertIn("application.include_router(api_router)", source)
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
        self.assertIn("SESSION_COOKIE_MAX_AGE_SECONDS = 1_800", source)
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
        # 绝对 12 小时上限只由数据库拒绝；路由层绝不写入/延长。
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
        # 强制改密的三个跳转（设置页/创建/吊销）也按认证成功滑动。
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            source.count('_slide_session(_redirect("/admin/password"), token)'), 3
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
        # 400 / 预登录 cookie / 固定文案语义不变。
        self.assertRegex(body, r"\n    if failed:\n")
        self.assertIn(
            'return _begin_login(request, error="登录失败", status_code=400)', body
        )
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
        self.assertNotIn('name="username"', login)
        self.assertNotIn("password_verifier", login + password + settings)
        self.assertNotIn("key_hash", login + password + settings)
        self.assertNotIn("token_hash", login + password + settings)
        self.assertIn("created_token", settings)
        self.assertIn("key.prefix", settings)
        self.assertIn("key.revoked_at", settings)
        self.assertIn("/admin/settings/api-keys", settings)

    def test_static_js_has_no_sensitive_storage_or_network_logic(self) -> None:
        source = (STATIC / "app.js").read_text(encoding="utf-8")
        for forbidden in (
            "localStorage",
            "sessionStorage",
            "document.cookie",
            "fetch(",
            "XMLHttpRequest",
            "csrf",
            "token",
        ):
            self.assertNotIn(forbidden, source)

    def test_package_data_includes_templates_and_static(self) -> None:
        source = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"templates/*.html"', source)
        self.assertIn('"static/*"', source)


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
    from app.main import create_app
    from app.security.aead import FieldCipher
    from tests.support import bootstrap_for_tests

    NEW_PASSWORD = "changed-password-0123456789"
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

    def _login(self, password: str):
        page = self.client.get("/admin/login")
        self.assertEqual(page.status_code, 200)
        csrf = self._csrf(page)
        return self.client.post(
            "/admin/login", data={"password": password, "csrf": csrf}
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
        for attr in ("Secure", "HttpOnly", "SameSite=lax", "Path=/", "Max-Age=1800"):
            self.assertIn(attr, header)
        # 服务端 token 只出现在 Set-Cookie，绝不进 HTML。
        self.assertNotIn(token, response.text)

    def _assert_no_session_cookie(self, response) -> None:
        self.assertEqual(
            self._session_cookie_headers(response), [], msg=str(response.headers)
        )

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
                "new_password": NEW_PASSWORD,
                "csrf": self._csrf(password_page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        self._assert_no_session_cookie(changed)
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
            "/admin/login", data={"password": self.initial_password}
        )
        self.assertEqual(missing.status_code, 403)
        self.assertEqual(missing.headers["cache-control"], "no-store")
        wrong = self.client.post(
            "/admin/login",
            data={"password": self.initial_password, "csrf": "0" * 64},
        )
        self.assertEqual(wrong.status_code, 403)
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))

        # 初始密码登录：强制改密跳转 + __Host- 会话 cookie 属性。
        self.client.get("/admin/login")
        csrf = self._csrf(self.client.get("/admin/login"))
        success = self.client.post(
            "/admin/login", data={"password": self.initial_password, "csrf": csrf}
        )
        self.assertEqual(success.status_code, 303)
        self.assertEqual(success.headers["location"], "/admin/password")
        session_cookie = success.headers.get("set-cookie", "")
        self.assertIn(SESSION_COOKIE, session_cookie)
        self.assertIn("Secure", session_cookie)
        self.assertIn("HttpOnly", session_cookie)
        self.assertIn("SameSite=lax", session_cookie)
        self.assertIn("Path=/", session_cookie)
        self.assertIn("Max-Age=1800", session_cookie)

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
        self.assertEqual(relogin.headers["location"], "/admin/settings")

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
            data={"password": "wrong-password-0123456789", "csrf": csrf},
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


if __name__ == "__main__":
    unittest.main()
