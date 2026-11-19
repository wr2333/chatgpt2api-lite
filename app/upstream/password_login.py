"""邮箱 + 密码 + TOTP 登录（Auth0 + sentinel），用于账号新增与重新登录。

流程与参考项目一致：authorize → 密码校验（带 sentinel 令牌）→
（MFA 时）issue_challenge + TOTP verify → code 兑换 token。
邮箱 OTP/Arkose 等人工步骤不支持，遇到时返回固定 ``need_verification_code``；
TOTP 校验失败统一返回固定 ``invalid_totp``。

安全边界：密码、TOTP secret 与动态验证码只在内存中使用，不写日志、不进错误
消息、不进 trace；返回的 token 由调用方立即加密入库。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import uuid
from collections.abc import Iterable, Iterator
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from app.upstream.http import HttpSession
from app.upstream.sentinel import (
    DEFAULT_SENTINEL_USER_AGENT,
    build_sentinel_token,
)
from app.upstream.totp import generate_totp

__all__ = ["PasswordLoginError", "login_with_password"]

AUTH_BASE = "https://auth.openai.com"
PLATFORM_CLIENT_ID = "app_2SKx67EdpoN0G6j64rFvigXD"
PLATFORM_REDIRECT_URI = "https://platform.openai.com/auth/callback"
PLATFORM_AUDIENCE = "https://api.openai.com/v1"
AUTH0_CLIENT = "eyJuYW1lIjoiYXV0aDAtc3BhLmpzIiwidmVyc2lvbiI6IjEuMjEuMCJ9"
LOGIN_USER_AGENT = DEFAULT_SENTINEL_USER_AGENT
_USER_AGENT = LOGIN_USER_AGENT
# MFA 页面类型：需要 TOTP 才能继续；邮箱 OTP 仍不支持。
MFA_PAGE_TYPES = frozenset({"mfa_challenge", "mfa", "totp_challenge"})
SESSION_COOKIE_NAME = "oai-client-auth-session"


class PasswordLoginError(RuntimeError):
    """固定 code 的登录失败（不携带密码/上游原文）。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def __repr__(self) -> str:
        return f"PasswordLoginError(code={self.code!r})"


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


def _error_code(payload: object, fallback: str) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = str(error.get("code") or "")
        else:
            code = str(error or "")
        if code in {"invalid_credentials", "wrong_password"}:
            return "invalid_password"
        if code == "rate_limit_exceeded":
            return "rate_limited"
        if code.startswith("unsupported_country"):
            return "unsupported_region"
    return fallback


def _iter_mfa_factors(payload: object) -> Iterator[object]:
    """递归查找 ``mfa_factors`` 列表中的 factor（兼容任意嵌套）。"""
    stack: list[object] = [payload]
    seen = 0
    while stack and seen < 512:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            factors = node.get("mfa_factors")
            if isinstance(factors, list):
                yield from factors
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)


def _find_mfa_factor_id(payloads: Iterable[object]) -> str:
    """找出 ``factor_type == "totp"`` 的 factor id；找不到返回空串。"""
    for payload in payloads:
        if payload is None:
            continue
        for factor in _iter_mfa_factors(payload):
            if not isinstance(factor, dict):
                continue
            if str(factor.get("factor_type") or "").strip().lower() != "totp":
                continue
            factor_id = str(factor.get("id") or "").strip()
            if factor_id:
                return factor_id
    return ""


def _decode_session_cookie(value: str) -> object | None:
    """把 ``oai-client-auth-session`` cookie（base64 JSON）解成对象；失败返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    for candidate in (text, unquote(text)):
        padded = candidate + "=" * (-len(candidate) % 4)
        for decoder in (base64.urlsafe_b64decode, base64.b64decode):
            try:
                return json.loads(decoder(padded.encode("ascii")))
            except Exception:
                continue
    return None


def _session_cookie(session: object, name: str) -> str:
    """只读会话 cookie（值不写日志/不进异常）。"""
    getter = getattr(session, "cookie", None)
    if not callable(getter):
        return ""
    try:
        return str(getter(name) or "")
    except Exception:
        return ""


def _find_continue_url(payload: object) -> str:
    """递归查找 ``continue_url``；找不到返回空串。"""
    stack: list[object] = [payload]
    seen = 0
    while stack and seen < 512:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            url = str(node.get("continue_url") or "").strip()
            if url:
                return url
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return ""


def _has_errors(payload: object) -> bool:
    """递归判断响应中是否仍有非空 ``errors``。"""
    stack: list[object] = [payload]
    seen = 0
    while stack and seen < 512:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            errors = node.get("errors")
            if errors not in (None, [], {}, ""):
                return True
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def _code_from_continue_url(continue_url: str) -> str:
    if not continue_url:
        return ""
    return (
        parse_qs(urlparse(continue_url).query).get("code", [""])[0] or ""
    ).strip()


def _json_payload(response: object) -> object:
    try:
        return response.json() if getattr(response, "text", "") else {}
    except Exception:
        return {}


def _totp_auth_code(
    session: HttpSession,
    headers: dict[str, str],
    verify_data: object,
    totp_secret: str | None,
    *,
    trace: list | None = None,
) -> str:
    """按 OpenAI web flow 完成 issue_challenge + verify，返回 continue_url 中的 code。"""
    if not totp_secret:
        raise PasswordLoginError("need_verification_code")
    factor_id = _find_mfa_factor_id(
        (verify_data, _decode_session_cookie(_session_cookie(session, SESSION_COOKIE_NAME)))
    )
    if not factor_id:
        raise PasswordLoginError("need_verification_code")
    issue = session.post(
        f"{AUTH_BASE}/api/accounts/mfa/issue_challenge",
        headers=headers,
        json={"id": factor_id, "type": "totp", "force_fresh_challenge": False},
        timeout=30,
    )
    if trace is not None:
        trace.append(("mfa_issue", issue.status_code, bool(factor_id)))
    if not 200 <= issue.status_code < 300:
        raise PasswordLoginError("invalid_totp")
    try:
        code = generate_totp(totp_secret)
    except Exception:
        # secret 非法/无法生成：固定失败，不回显 secret。
        raise PasswordLoginError("invalid_totp") from None
    verified = session.post(
        f"{AUTH_BASE}/api/accounts/mfa/verify",
        headers=headers,
        json={
            "intent": "validate",
            "factor_id": factor_id,
            "factor_type": "totp",
            "code": code,
        },
        timeout=30,
    )
    if trace is not None:
        trace.append(("mfa_verify", verified.status_code, bool(code)))
    if not 200 <= verified.status_code < 300:
        raise PasswordLoginError("invalid_totp")
    payload = _json_payload(verified)
    if _has_errors(payload):
        raise PasswordLoginError("invalid_totp")
    auth_code = _code_from_continue_url(_find_continue_url(payload))
    if not auth_code:
        # 有些流程把状态写回 session cookie（base64 JSON），body 里没有 continue_url。
        cookie_state = _decode_session_cookie(
            _session_cookie(session, SESSION_COOKIE_NAME)
        )
        auth_code = _code_from_continue_url(_find_continue_url(cookie_state))
    if not auth_code:
        raise PasswordLoginError("invalid_totp")
    return auth_code


def _exchange_code(
    session: HttpSession,
    *,
    auth_code: str,
    verifier: str,
    email: str,
    trace: list | None = None,
) -> dict[str, str]:
    """用授权码兑换 token（无 MFA 与 TOTP 两条路径共用）。"""
    token_response = session.post(
        f"{AUTH_BASE}/api/accounts/oauth/token",
        headers={
            "accept": "*/*",
            "accept-language": "zh-CN,zh;q=0.9",
            "auth0-client": AUTH0_CLIENT,
            "cache-control": "no-cache",
            "content-type": "application/json",
            "origin": "https://platform.openai.com",
            "pragma": "no-cache",
            "priority": "u=1, i",
            "referer": "https://platform.openai.com/",
            "sec-ch-ua": (
                '"Chromium";v="145", "Google Chrome";v="145", '
                '"Not/A)Brand";v="99"'
            ),
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "user-agent": _USER_AGENT,
        },
        json={
            "client_id": PLATFORM_CLIENT_ID,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "code": auth_code,
            "redirect_uri": PLATFORM_REDIRECT_URI,
        },
        timeout=60,
    )
    token_data = _json_payload(token_response)
    access_token = ""
    if isinstance(token_data, dict):
        access_token = str(token_data.get("access_token") or "").strip()
    if trace is not None:
        trace.append(("token", token_response.status_code, bool(access_token)))
    if token_response.status_code != 200 or not access_token:
        raise PasswordLoginError("login_failed")
    assert isinstance(token_data, dict)
    return {
        "access_token": access_token,
        "refresh_token": str(token_data.get("refresh_token") or "").strip(),
        "id_token": str(token_data.get("id_token") or "").strip(),
        "email": email,
    }


def login_with_password(
    email: str,
    password: str,
    *,
    totp_secret: str | None = None,
    proxy: str | None = None,
    impersonate: str = "chrome110",
    verify_tls: bool = True,
    timeout: float = 60.0,
    trace: list | None = None,
) -> dict[str, str]:
    """执行密码登录；成功返回 access/refresh/id token 与 email。"""
    if not email or not password:
        raise PasswordLoginError("login_failed")
    device_id = str(uuid.uuid4())
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    session = HttpSession(
        headers={
            "User-Agent": _USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
        proxy=proxy,
        impersonate=impersonate,
        verify=verify_tls,
    )
    try:
        session.set_cookie("oai-did", device_id, domain=".auth.openai.com")
        session.set_cookie("oai-did", device_id, domain="auth.openai.com")
        params = {
            "issuer": AUTH_BASE,
            "client_id": PLATFORM_CLIENT_ID,
            "audience": PLATFORM_AUDIENCE,
            "redirect_uri": PLATFORM_REDIRECT_URI,
            "device_id": device_id,
            "screen_hint": "login_or_signup",
            "max_age": "0",
            "login_hint": email,
            "scope": "openid profile email offline_access",
            "response_type": "code",
            "response_mode": "query",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "auth0Client": AUTH0_CLIENT,
        }
        authorize_url = f"{AUTH_BASE}/api/accounts/authorize?{urlencode(params)}"
        response = session.get(
            authorize_url,
            headers={
                "accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,"
                    "image/avif,image/webp,*/*;q=0.8"
                ),
                "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
                "user-agent": _USER_AGENT,
                "sec-ch-ua": (
                    '"Chromium";v="145", "Google Chrome";v="145", '
                    '"Not/A)Brand";v="99"'
                ),
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"Windows"',
                "sec-fetch-dest": "document",
                "sec-fetch-mode": "navigate",
                "sec-fetch-site": "cross-site",
                "sec-fetch-user": "?1",
                "upgrade-insecure-requests": "1",
                "referer": "https://platform.openai.com/",
            },
            timeout=30,
        )
        if trace is not None:
            trace.append(("authorize", response.status_code, "/error" in response.url))
        if response.status_code not in (200, 302):
            raise PasswordLoginError("login_failed")
        final_url = response.url
        if "/error" in final_url and "payload=" in final_url:
            try:
                payload = parse_qs(urlparse(final_url).query).get("payload", [""])[0]
                payload += "=" * ((4 - len(payload) % 4) % 4)
                data = json.loads(base64.b64decode(payload))
            except Exception:
                raise PasswordLoginError("login_failed") from None
            code = str(data.get("errorCode") or "")
            if code == "rate_limit_exceeded":
                raise PasswordLoginError("rate_limited")
            raise PasswordLoginError("login_failed")

        try:
            sentinel_value, oai_sc = build_sentinel_token(
                session, device_id, "password_verify", user_agent=_USER_AGENT
            )
        except Exception:
            sentinel_value, oai_sc = "", ""
        if trace is not None:
            trace.append(("sentinel", bool(sentinel_value), bool(oai_sc)))
        if oai_sc:
            session.set_cookie("oai-sc", oai_sc, domain=".openai.com")
        login_headers = {
            "accept": "application/json",
            "accept-language": "zh-CN,zh;q=0.9",
            "content-type": "application/json",
            "origin": AUTH_BASE,
            "priority": "u=1, i",
            "user-agent": _USER_AGENT,
            "sec-ch-ua": (
                '"Chromium";v="145", "Google Chrome";v="145", '
                '"Not/A)Brand";v="99"'
            ),
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "referer": f"{AUTH_BASE}/email-verification",
            "oai-device-id": device_id,
        }
        if sentinel_value:
            login_headers["openai-sentinel-token"] = sentinel_value
        verify = session.post(
            f"{AUTH_BASE}/api/accounts/password/verify",
            headers=login_headers,
            json={"password": password},
            timeout=30,
        )
        try:
            verify_data = verify.json() if verify.text else {}
        except Exception:
            verify_data = {}
        if trace is not None:
            page = verify_data.get("page") if isinstance(verify_data, dict) else None
            trace.append(
                (
                    "verify",
                    verify.status_code,
                    page.get("type") if isinstance(page, dict) else "",
                    str((verify_data.get("error") or {}).get("code") if isinstance(verify_data.get("error"), dict) else ""),
                )
            )
        if verify.status_code != 200:
            raise PasswordLoginError(_error_code(verify_data, "invalid_password"))
        auth_code = _code_from_continue_url(
            str(verify_data.get("continue_url") or "").strip()
            if isinstance(verify_data, dict)
            else ""
        )
        if not auth_code:
            page = verify_data.get("page") if isinstance(verify_data, dict) else None
            page_type = str(page.get("type") or "") if isinstance(page, dict) else ""
            if page_type in MFA_PAGE_TYPES:
                auth_code = _totp_auth_code(
                    session,
                    login_headers,
                    verify_data,
                    totp_secret,
                    trace=trace,
                )
            elif page_type == "email_otp_verification":
                raise PasswordLoginError("need_verification_code")
            else:
                raise PasswordLoginError("login_failed")
        return _exchange_code(
            session,
            auth_code=auth_code,
            verifier=verifier,
            email=email,
            trace=trace,
        )
    except PasswordLoginError:
        raise
    except Exception:
        raise PasswordLoginError("network_error") from None
    finally:
        session.close()
