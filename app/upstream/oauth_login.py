"""OAuth 授权码登录（ChatGPT platform PKCE），供管理面人工粘贴回调。

与参考项目一致：

1. 生成 authorize URL（含 PKCE/state/nonce/audience/auth0Client）；
2. 管理员在浏览器完成登录后，把 callback URL 或 raw code 粘贴回来；
3. 用 code + verifier 在 ``/api/accounts/oauth/token`` 兑换 token。

会话只保存在进程内（TTL 10 分钟、最多 8 个），不落库；token 由调用方立即加密入库。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlparse

from app.upstream.http import HttpSession

__all__ = ["OAuthLoginError", "OAuthLoginSessions"]

AUTH_BASE = "https://auth.openai.com"
PLATFORM_CLIENT_ID = "app_2SKx67EdpoN0G6j64rFvigXD"
PLATFORM_REDIRECT_URI = "https://platform.openai.com/auth/callback"
PLATFORM_AUDIENCE = "https://api.openai.com/v1"
AUTH0_CLIENT = "eyJuYW1lIjoiYXV0aDAtc3BhLmpzIiwidmVyc2lvbiI6IjEuMjEuMCJ9"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)
_SESSION_TTL = 600.0
_MAX_SESSIONS = 8


class OAuthLoginError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


class OAuthLoginSessions:
    """进程内 OAuth 会话（单进程；不持久化 verifier/state）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, object]] = {}

    def _purge_locked(self) -> None:
        now = time.time()
        for key in [
            key
            for key, value in self._sessions.items()
            if now - float(value.get("created_at") or 0) > _SESSION_TTL
        ]:
            self._sessions.pop(key, None)
        if len(self._sessions) >= _MAX_SESSIONS:
            oldest = sorted(
                self._sessions.items(),
                key=lambda item: float(item[1].get("created_at") or 0),
            )
            for key, _ in oldest[: len(self._sessions) - _MAX_SESSIONS + 1]:
                self._sessions.pop(key, None)

    def start(self, email_hint: str = "") -> dict[str, str]:
        verifier, challenge = _pkce()
        session_id = uuid.uuid4().hex
        nonce = secrets.token_urlsafe(32)
        state = f"{session_id}.{secrets.token_urlsafe(16)}"
        params = {
            "issuer": AUTH_BASE,
            "client_id": PLATFORM_CLIENT_ID,
            "audience": PLATFORM_AUDIENCE,
            "redirect_uri": PLATFORM_REDIRECT_URI,
            "device_id": str(uuid.uuid4()),
            "screen_hint": "login_or_signup",
            "max_age": "0",
            "scope": "openid profile email offline_access",
            "response_type": "code",
            "response_mode": "query",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "auth0Client": AUTH0_CLIENT,
        }
        hint = str(email_hint or "").strip()
        if hint:
            params["login_hint"] = hint
        with self._lock:
            self._purge_locked()
            self._sessions[session_id] = {
                "verifier": verifier,
                "state": state,
                "created_at": time.time(),
            }
        return {
            "session_id": session_id,
            "authorize_url": f"{AUTH_BASE}/api/accounts/authorize?{urlencode(params)}",
            "expires_in": str(int(_SESSION_TTL)),
        }

    def finish(
        self,
        session_id: str,
        pasted: str,
        *,
        proxy: str | None = None,
        impersonate: str = "chrome110",
        verify_tls: bool = True,
    ) -> dict[str, str]:
        clean_id = str(session_id or "").strip()
        with self._lock:
            self._purge_locked()
            session = self._sessions.get(clean_id)
            if session is None:
                raise OAuthLoginError("session_not_found")
            verifier = str(session.get("verifier") or "")
            expected_state = str(session.get("state") or "")
            created = float(session.get("created_at") or 0)
        if time.time() - created > _SESSION_TTL:
            with self._lock:
                self._sessions.pop(clean_id, None)
            raise OAuthLoginError("session_expired")

        text = str(pasted or "").strip()
        if not text:
            raise OAuthLoginError("callback_required")
        code = ""
        state = ""
        if text.startswith(("http://", "https://")):
            query = parse_qs(urlparse(text).query)
            code = str((query.get("code") or [""])[0]).strip()
            state = str((query.get("state") or [""])[0]).strip()
            if not code:
                raise OAuthLoginError("callback_invalid")
            if state and state != expected_state:
                raise OAuthLoginError("state_mismatch")
        else:
            code = text
        if not code or len(code) > 4096:
            raise OAuthLoginError("callback_invalid")

        session_http = HttpSession(
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            proxy=proxy,
            impersonate=impersonate,
            verify=verify_tls,
        )
        try:
            response = session_http.post(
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
                    "user-agent": USER_AGENT,
                },
                json={
                    "client_id": PLATFORM_CLIENT_ID,
                    "code_verifier": verifier,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": PLATFORM_REDIRECT_URI,
                },
                timeout=60,
            )
            try:
                payload = response.json() if response.text else {}
            except Exception:
                payload = {}
            access = str(payload.get("access_token") or "").strip()
            if response.status_code != 200 or not access:
                raise OAuthLoginError("exchange_failed")
            with self._lock:
                self._sessions.pop(clean_id, None)
            return {
                "access_token": access,
                "refresh_token": str(payload.get("refresh_token") or "").strip(),
                "id_token": str(payload.get("id_token") or "").strip(),
            }
        except OAuthLoginError:
            raise
        except Exception:
            raise OAuthLoginError("exchange_failed") from None
        finally:
            session_http.close()


def id_token_email(id_token: str) -> str:
    """只解析 id_token payload 的 email（不验签；用于账号标识）。"""
    parts = str(id_token or "").split(".")
    if len(parts) != 3:
        return ""
    segment = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(segment))
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    email = payload.get("email")
    if not email:
        profile = payload.get("https://api.openai.com/profile")
        if isinstance(profile, dict):
            email = profile.get("email")
    return str(email or "").strip()
