"""邮箱 + 密码登录（Auth0 + sentinel），用于账号新增与重新登录。

流程与参考项目一致：authorize → 密码校验（带 sentinel 令牌）→ code 兑换 token。
邮箱 OTP/Arkose 等人工步骤不支持，遇到时返回固定 ``need_verification_code``。

安全边界：密码只在内存中使用，不写日志、不进错误消息；返回的 token 由调用方
立即加密入库。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import uuid
from urllib.parse import parse_qs, urlencode, urlparse

from app.upstream.http import HttpSession
from app.upstream.sentinel import (
    DEFAULT_SENTINEL_USER_AGENT,
    build_sentinel_token,
)

__all__ = ["PasswordLoginError", "login_with_password"]

AUTH_BASE = "https://auth.openai.com"
PLATFORM_CLIENT_ID = "app_2SKx67EdpoN0G6j64rFvigXD"
PLATFORM_REDIRECT_URI = "https://platform.openai.com/auth/callback"
PLATFORM_AUDIENCE = "https://api.openai.com/v1"
AUTH0_CLIENT = "eyJuYW1lIjoiYXV0aDAtc3BhLmpzIiwidmVyc2lvbiI6IjEuMjEuMCJ9"
LOGIN_USER_AGENT = DEFAULT_SENTINEL_USER_AGENT
_USER_AGENT = LOGIN_USER_AGENT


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
            message = str(error.get("message") or "")
        else:
            code = str(error or "")
            message = str(payload.get("message") or "")
        lowered = (code + " " + message).lower()
        if "invalid credentials" in lowered or "wrong password" in lowered:
            return "invalid_password"
        if "unsupported_country" in lowered:
            return "unsupported_region"
        if "rate_limit" in lowered:
            return "rate_limited"
        if code:
            return "login_failed"
    return fallback


def login_with_password(
    email: str,
    password: str,
    *,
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
        continue_url = str(verify_data.get("continue_url") or "").strip()
        auth_code = ""
        if continue_url:
            auth_code = (
                parse_qs(urlparse(continue_url).query).get("code", [""])[0] or ""
            ).strip()
        if not auth_code:
            page = verify_data.get("page")
            page_type = str(page.get("type") or "") if isinstance(page, dict) else ""
            if page_type in {
                "email_otp_verification",
                "mfa_challenge",
                "mfa",
                "totp_challenge",
            }:
                raise PasswordLoginError("need_verification_code")
            raise PasswordLoginError("login_failed")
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
        try:
            token_data = token_response.json() if token_response.text else {}
        except Exception:
            token_data = {}
        access_token = str(token_data.get("access_token") or "").strip()
        if trace is not None:
            trace.append(("token", token_response.status_code, bool(access_token)))
        if token_response.status_code != 200 or not access_token:
            raise PasswordLoginError("login_failed")
        return {
            "access_token": access_token,
            "refresh_token": str(token_data.get("refresh_token") or "").strip(),
            "id_token": str(token_data.get("id_token") or "").strip(),
            "email": email,
        }
    except PasswordLoginError:
        raise
    except Exception:
        raise PasswordLoginError("network_error") from None
    finally:
        session.close()
