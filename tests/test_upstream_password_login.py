"""密码 + TOTP 登录（fake session）：无网络、无真实凭据。

覆盖：无 MFA 原路径、TOTP 成功（响应内 factor / session cookie 内 factor）、
无 secret、无 factor、issue/verify 失败、错误响应与 trace 不泄露 secret/code。
"""

from __future__ import annotations

import base64
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

from app.upstream import password_login as pl
from app.upstream.password_login import PasswordLoginError, login_with_password

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
TEMPLATES = APP / "templates"

FAKE_EMAIL = "user@example.test"
FAKE_PASSWORD = "fake-password-0123456789abcdef"
FAKE_TOTP_SECRET = "JBSWY3DPEHPK3PXP"
FAKE_CODE = "123456"
CALLBACK = "https://platform.openai.com/auth/callback"


class FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        payload: object = None,
        url: str = "",
        text: str | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.url = url
        if text is not None:
            self.text = text
        elif payload is None:
            self.text = ""
        else:
            self.text = json.dumps(payload)

    def json(self) -> object:
        return self._payload


class FakeSession:
    """按 (method, path) 返回预设响应；只记录请求，不保存任何真实凭据。"""

    def __init__(self, routes, cookies=None) -> None:
        self.routes = {
            key: list(value) if isinstance(value, list) else [value]
            for key, value in routes.items()
        }
        self.calls: list[tuple[str, str, object]] = []
        self.cookie_values = dict(cookies or {})
        self.closed = False

    def set_cookie(self, name: str, value: str, *, domain: str = "") -> None:
        self.cookie_values[name] = value

    def cookie(self, name: str) -> str:
        return self.cookie_values.get(name, "")

    def _respond(self, method: str, url: str, kwargs: dict):
        path = urlsplit(url).path
        self.calls.append((method, path, kwargs.get("json")))
        responses = self.routes.get((method, path))
        if not responses:
            raise AssertionError(f"unexpected request: {method} {path}")
        return responses.pop(0) if len(responses) > 1 else responses[0]

    def get(self, url: str, **kwargs):
        return self._respond("GET", url, kwargs)

    def post(self, url: str, **kwargs):
        return self._respond("POST", url, kwargs)

    def close(self) -> None:
        self.closed = True


def _authorize() -> FakeResponse:
    return FakeResponse(
        status_code=200, url="https://auth.openai.com/email-verification"
    )


def _token() -> FakeResponse:
    return FakeResponse(
        payload={
            "access_token": "fake-access-token",
            "refresh_token": "fake-refresh-token",
            "id_token": "fake-id-token",
        }
    )


def _base_routes() -> dict:
    return {
        ("GET", "/api/accounts/authorize"): _authorize(),
        ("POST", "/api/accounts/oauth/token"): _token(),
    }


def _run(
    routes: dict,
    *,
    totp_secret: str | None = None,
    cookies: dict | None = None,
    trace: list | None = None,
    code: str = FAKE_CODE,
):
    created: list[FakeSession] = []

    def factory(**_kwargs) -> FakeSession:
        session = FakeSession(routes, cookies)
        created.append(session)
        return session

    with mock.patch.object(pl, "HttpSession", factory), mock.patch.object(
        pl, "build_sentinel_token", lambda *a, **k: ("", "")
    ), mock.patch.object(pl, "generate_totp", lambda secret: code):
        result = login_with_password(
            FAKE_EMAIL, FAKE_PASSWORD, totp_secret=totp_secret, trace=trace
        )
    return result, created[0]


def _mfa_verify_response(factors: bool = True) -> FakeResponse:
    page: dict = {"type": "mfa_challenge"}
    if factors:
        page["payload"] = {
            "mfa_factors": [{"id": "factor-1", "factor_type": "totp"}]
        }
    return FakeResponse(payload={"page": page})


def _mfa_routes(verify_response: FakeResponse, overrides: dict | None = None) -> dict:
    routes = _base_routes()
    routes[("POST", "/api/accounts/password/verify")] = verify_response
    routes[("POST", "/api/accounts/mfa/issue_challenge")] = FakeResponse(payload={})
    routes[("POST", "/api/accounts/mfa/verify")] = FakeResponse(
        payload={"continue_url": f"{CALLBACK}?code=totp-auth-code&state=st"}
    )
    routes.update(overrides or {})
    return routes


class NoMfaTests(unittest.TestCase):
    def test_original_password_only_path_still_works(self) -> None:
        routes = _base_routes()
        routes[("POST", "/api/accounts/password/verify")] = FakeResponse(
            payload={"continue_url": f"{CALLBACK}?code=auth-code-1&state=st"}
        )
        trace: list = []
        result, session = _run(routes, trace=trace)
        self.assertEqual(result["access_token"], "fake-access-token")
        self.assertEqual(result["refresh_token"], "fake-refresh-token")
        self.assertEqual(result["id_token"], "fake-id-token")
        self.assertEqual(result["email"], FAKE_EMAIL)
        self.assertTrue(session.closed)
        paths = [path for _method, path, _json in session.calls]
        self.assertNotIn("/api/accounts/mfa/issue_challenge", paths)
        self.assertNotIn("/api/accounts/mfa/verify", paths)
        self.assertNotIn(FAKE_PASSWORD, repr(trace))
        token_call = [c for c in session.calls if c[1] == "/api/accounts/oauth/token"][0]
        self.assertEqual(token_call[2]["code"], "auth-code-1")

    def test_invalid_password_still_returns_fixed_code(self) -> None:
        routes = _base_routes()
        routes[("POST", "/api/accounts/password/verify")] = FakeResponse(
            status_code=401, payload={"error": {"code": "invalid_credentials"}}
        )
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes)
        self.assertEqual(ctx.exception.code, "invalid_password")

    def test_email_otp_page_is_unsupported(self) -> None:
        routes = _base_routes()
        routes[("POST", "/api/accounts/password/verify")] = FakeResponse(
            payload={"page": {"type": "email_otp_verification"}}
        )
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes)
        self.assertEqual(ctx.exception.code, "need_verification_code")


class TotpTests(unittest.TestCase):
    def test_totp_success_uses_issue_challenge_then_verify(self) -> None:
        routes = _mfa_routes(_mfa_verify_response())
        result, session = _run(routes, totp_secret=FAKE_TOTP_SECRET)
        self.assertEqual(result["access_token"], "fake-access-token")
        issue = [
            c for c in session.calls if c[1] == "/api/accounts/mfa/issue_challenge"
        ]
        self.assertEqual(len(issue), 1)
        self.assertEqual(
            issue[0][2],
            {"id": "factor-1", "type": "totp", "force_fresh_challenge": False},
        )
        verify = [c for c in session.calls if c[1] == "/api/accounts/mfa/verify"]
        self.assertEqual(len(verify), 1)
        self.assertEqual(
            verify[0][2],
            {
                "type": "totp",
                "id": "factor-1",
                "code": FAKE_CODE,
            },
        )
        # mfa_request_id 不传（遵循前端）。
        self.assertNotIn("mfa_request_id", verify[0][2])
        token_call = [c for c in session.calls if c[1] == "/api/accounts/oauth/token"][0]
        self.assertEqual(token_call[2]["code"], "totp-auth-code")

    def test_totp_factor_can_come_from_session_cookie(self) -> None:
        cookie_value = base64.urlsafe_b64encode(
            json.dumps(
                {
                    "mfa_factors": [
                        {"id": "factor-cookie", "factor_type": "totp"},
                    ]
                }
            ).encode("utf-8")
        ).decode("ascii")
        routes = _mfa_routes(_mfa_verify_response(factors=False))
        result, session = _run(
            routes,
            totp_secret=FAKE_TOTP_SECRET,
            cookies={"oai-client-auth-session": cookie_value},
        )
        self.assertEqual(result["access_token"], "fake-access-token")
        issue = [
            c for c in session.calls if c[1] == "/api/accounts/mfa/issue_challenge"
        ][0]
        self.assertEqual(issue[2]["id"], "factor-cookie")

    def test_missing_secret_requires_verification_code(self) -> None:
        routes = _mfa_routes(_mfa_verify_response())
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes, totp_secret=None)
        self.assertEqual(ctx.exception.code, "need_verification_code")

    def test_missing_totp_factor_requires_verification_code(self) -> None:
        routes = _mfa_routes(_mfa_verify_response(factors=False))
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes, totp_secret=FAKE_TOTP_SECRET)
        self.assertEqual(ctx.exception.code, "need_verification_code")

    def test_issue_challenge_failure_returns_invalid_totp(self) -> None:
        routes = _mfa_routes(
            _mfa_verify_response(),
            {("POST", "/api/accounts/mfa/issue_challenge"): FakeResponse(status_code=500)},
        )
        trace: list = []
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes, totp_secret=FAKE_TOTP_SECRET, trace=trace)
        self.assertEqual(ctx.exception.code, "invalid_totp")
        self._assert_no_leak(ctx.exception, trace)

    def test_verify_failure_returns_invalid_totp(self) -> None:
        routes = _mfa_routes(
            _mfa_verify_response(),
            {("POST", "/api/accounts/mfa/verify"): FakeResponse(status_code=401)},
        )
        trace: list = []
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes, totp_secret=FAKE_TOTP_SECRET, trace=trace)
        self.assertEqual(ctx.exception.code, "invalid_totp")
        self._assert_no_leak(ctx.exception, trace)

    def test_verify_response_with_errors_returns_invalid_totp(self) -> None:
        routes = _mfa_routes(
            _mfa_verify_response(),
            {
                ("POST", "/api/accounts/mfa/verify"): FakeResponse(
                    payload={"page": {"type": "mfa_challenge", "errors": [{"code": "x"}]}}
                )
            },
        )
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes, totp_secret=FAKE_TOTP_SECRET)
        self.assertEqual(ctx.exception.code, "invalid_totp")

    def test_verify_response_without_continue_url_falls_back_to_cookie(self) -> None:
        cookie_value = base64.urlsafe_b64encode(
            json.dumps(
                {"continue_url": f"{CALLBACK}?code=cookie-auth-code&state=st"}
            ).encode("utf-8")
        ).decode("ascii")
        routes = _mfa_routes(
            _mfa_verify_response(),
            {("POST", "/api/accounts/mfa/verify"): FakeResponse(payload={"page": {}})},
        )
        trace: list = []
        result, session = _run(
            routes,
            totp_secret=FAKE_TOTP_SECRET,
            cookies={"oai-client-auth-session": cookie_value},
            trace=trace,
        )
        self.assertEqual(result["access_token"], "fake-access-token")
        token_call = [c for c in session.calls if c[1] == "/api/accounts/oauth/token"][0]
        self.assertEqual(token_call[2]["code"], "cookie-auth-code")
        rendered = json.dumps(trace, default=str)
        for secret in (FAKE_TOTP_SECRET, FAKE_CODE, FAKE_PASSWORD, "cookie-auth-code"):
            self.assertNotIn(secret, rendered)

    def test_verify_without_continue_code_returns_invalid_totp(self) -> None:
        routes = _mfa_routes(
            _mfa_verify_response(),
            {("POST", "/api/accounts/mfa/verify"): FakeResponse(payload={"page": {}})},
        )
        with self.assertRaises(PasswordLoginError) as ctx:
            _run(routes, totp_secret=FAKE_TOTP_SECRET)
        self.assertEqual(ctx.exception.code, "invalid_totp")

    def test_invalid_secret_returns_invalid_totp_without_leaking(self) -> None:
        routes = _mfa_routes(_mfa_verify_response())
        trace: list = []
        created: list[FakeSession] = []

        def factory(**_kwargs) -> FakeSession:
            session = FakeSession(routes)
            created.append(session)
            return session

        def boom(_secret: str) -> str:
            raise ValueError("totp secret 必须是合法 Base32")

        with mock.patch.object(pl, "HttpSession", factory), mock.patch.object(
            pl, "build_sentinel_token", lambda *a, **k: ("", "")
        ), mock.patch.object(pl, "generate_totp", boom):
            with self.assertRaises(PasswordLoginError) as ctx:
                login_with_password(
                    FAKE_EMAIL,
                    FAKE_PASSWORD,
                    totp_secret="not-base32!",
                    trace=trace,
                )
        self.assertEqual(ctx.exception.code, "invalid_totp")
        self._assert_no_leak(ctx.exception, trace)
        verify_calls = [
            c for c in created[0].calls if c[1] == "/api/accounts/mfa/verify"
        ]
        self.assertEqual(verify_calls, [])

    def _assert_no_leak(self, exc: PasswordLoginError, trace: list) -> None:
        rendered = f"{exc!s}{exc!r}{exc.code}{json.dumps(trace, default=str)}"
        for secret in (FAKE_TOTP_SECRET, FAKE_CODE, FAKE_PASSWORD, "not-base32!"):
            self.assertNotIn(secret, rendered)


class LoginFormRenderTests(unittest.TestCase):
    """导入页/编辑页的登录表单渲染（不依赖 FastAPI）。"""

    CSRF = "c" * 64

    def _environment(self):
        try:
            from jinja2 import Environment, FileSystemLoader, select_autoescape
        except ImportError:  # pragma: no cover - 依赖缺失时如实 skip
            self.skipTest("本机未安装 jinja2（禁止联网安装）")
        return Environment(
            loader=FileSystemLoader(str(TEMPLATES)),
            autoescape=select_autoescape(("html",)),
        )

    def test_import_page_has_email_password_totp_form(self) -> None:
        environment = self._environment()
        html = environment.get_template("admin_import.html").render(
            request=SimpleNamespace(
                url=SimpleNamespace(path="/admin/accounts/import")
            ),
            csrf_token=self.CSRF,
            kind_labels={},
            mode_labels={},
            kind_value="",
            mode_value="",
            preview=None,
            staged_id="",
            confirmation_token="",
            duplicate_labels=(),
            invalid_labels=(),
            result=None,
        )
        self.assertIn("邮箱 + 密码 + TOTP", html)
        self.assertIn('action="/admin/accounts/password-login"', html)
        self.assertIn('id="password_login_content" name="content" rows="6"', html)
        self.assertIn("邮箱----密码----TOTP", html)
        self.assertIn("user@example.com----password----BASE32TOTPSECRET", html)
        self.assertIn("批量登录并导入", html)
        # OAuth 页仍然保留。
        self.assertIn('action="/admin/accounts/import/oauth/start"', html)
        # 不回显任何旧 TOTP 值。
        self.assertNotIn("JBSWY3DPEHPK3PXP", html)

    def test_account_edit_page_has_totp_field_without_echo(self) -> None:
        environment = self._environment()
        html = environment.get_template("admin_account_edit.html").render(
            request=SimpleNamespace(
                url=SimpleNamespace(path="/admin/accounts/aaaa/credentials")
            ),
            csrf_token=self.CSRF,
            account=SimpleNamespace(
                id="a" * 32,
                masked_id="aaaaaa…aaaaaa",
                email_hint="u***@example.test",
                source_type=SimpleNamespace(value="oauth"),
                status=SimpleNamespace(value="active"),
                plan_type="plus",
            ),
            status_labels={},
            source_labels={},
        )
        self.assertIn('name="totp_secret"', html)
        self.assertIn("留空不修改", html)
        self.assertIn(f'action="/admin/accounts/{"a" * 32}/credentials"', html)


if __name__ == "__main__":
    unittest.main()
