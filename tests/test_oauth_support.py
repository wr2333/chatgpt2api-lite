"""OAuth 测试辅助：全部为构造的假配置/假 URL/假 code（不访问真实端点）。

不读取/列出/访问任何凭据样本目录；不发起网络请求。
"""

from __future__ import annotations

import itertools
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from app import db, migrate
from app.config import OAuthSettings
from app.oauth.service import OAuthService
from app.oauth.models import add_seconds
from tests.test_accounts_support import make_cipher

FAKE_CLIENT_ID = "fake-client-id.apps.example.test"
FAKE_REDIRECT_URI = "https://app.example.test/oauth/callback"
FAKE_AUTHORIZATION_ENDPOINT = "https://auth.example.test/authorize"
FAKE_TOKEN_ENDPOINT = "https://auth.example.test/token"
FAKE_CLIENT_SECRET = "fake-client-secret-must-never-be-read"


def oauth_env(**overrides: str) -> dict[str, str]:
    env = {
        "OAUTH_CLIENT_ID": FAKE_CLIENT_ID,
        "OAUTH_REDIRECT_URI": FAKE_REDIRECT_URI,
        "OAUTH_AUTHORIZATION_ENDPOINT": FAKE_AUTHORIZATION_ENDPOINT,
        "OAUTH_TOKEN_ENDPOINT": FAKE_TOKEN_ENDPOINT,
        "OAUTH_SCOPE": "openid profile",
        "OAUTH_SESSION_TTL_SECONDS": "600",
        "OAUTH_MAX_SESSIONS": "8",
    }
    env.update(overrides)
    return env


def oauth_settings(**overrides) -> OAuthSettings:
    values = {
        "client_id": FAKE_CLIENT_ID,
        "redirect_uri": FAKE_REDIRECT_URI,
        "authorization_endpoint": FAKE_AUTHORIZATION_ENDPOINT,
        "token_endpoint": FAKE_TOKEN_ENDPOINT,
        "scope": "openid profile",
        "session_ttl_seconds": 600,
        "max_sessions": 8,
    }
    values.update(overrides)
    return OAuthSettings.enabled_for(**values)


def open_migrated_db(directory: Path) -> sqlite3.Connection:
    directory.mkdir(parents=True, exist_ok=True)
    conn = db.connect(directory / "app.sqlite3")
    migrate.run_migrations(conn)
    return conn


class FakeClock:
    def __init__(self, value: str = "2025-01-01T00:00:00.000000Z") -> None:
        self.value = value

    def now(self) -> str:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value = add_seconds(self.value, seconds)


class DeterministicValues:
    def __init__(self) -> None:
        self._seq = itertools.count(1)

    def session_id(self) -> str:
        return f"{next(self._seq):032x}"

    def state(self) -> str:
        return f"fake-state-{next(self._seq):08d}"

    def verifier(self) -> str:
        return f"fake-verifier-{next(self._seq):08d}-" + "v" * 48


def service_for(
    conn: sqlite3.Connection,
    *,
    settings: OAuthSettings | None = None,
    cipher=None,
    clock: FakeClock | None = None,
    **kwargs,
) -> OAuthService:
    clock = clock or FakeClock()
    values = DeterministicValues()
    kwargs.setdefault("now", clock.now)
    kwargs.setdefault("state_factory", values.state)
    kwargs.setdefault("verifier_factory", values.verifier)
    kwargs.setdefault("id_factory", values.session_id)
    return OAuthService(
        conn,
        cipher if cipher is not None else make_cipher(),
        settings if settings is not None else oauth_settings(),
        **kwargs,
    )


def state_from_authorization_url(url: str) -> str:
    values = parse_qs(urlsplit(url).query)
    return values["state"][0]


def callback_url(settings: OAuthSettings, state: str, code: str = "fake-auth-code") -> str:
    query = urlencode({"code": code, "state": state})
    return f"{settings.redirect_uri}?{query}"


def insert_oauth_session_row(conn: sqlite3.Connection, **overrides) -> str:
    values = {
        "id": "a" * 32,
        "state_hash": "1" * 64,
        "admin_subject_hash": "2" * 64,
        "redirect_uri_hash": "3" * 64,
        "verifier_key_version": 1,
        "verifier_nonce": b"\x01" * 12,
        "verifier_ciphertext": b"\x02" * 16,
        "created_at": "2025-01-01T00:00:00.000000Z",
        "expires_at": "2025-01-01T00:10:00.000000Z",
        "consumed_at": None,
        "consumed_mode": None,
        "outcome_code": None,
    }
    values.update(overrides)
    conn.execute(
        """
        INSERT INTO oauth_sessions (
            id, state_hash, admin_subject_hash, redirect_uri_hash,
            verifier_key_version, verifier_nonce, verifier_ciphertext,
            created_at, expires_at, consumed_at, consumed_mode, outcome_code
        ) VALUES (
            :id, :state_hash, :admin_subject_hash, :redirect_uri_hash,
            :verifier_key_version, :verifier_nonce, :verifier_ciphertext,
            :created_at, :expires_at, :consumed_at, :consumed_mode, :outcome_code
        )
        """,
        values,
    )
    return str(values["id"])


def session_row(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM oauth_sessions WHERE id = ?", (session_id,)).fetchone()


def row_bytes(row: sqlite3.Row) -> bytes:
    """把整行转成可搜索字节串，用于断言“库中无明文”。"""
    parts: list[bytes] = []
    for value in tuple(row):
        if isinstance(value, bytes):
            parts.append(value)
        elif value is not None:
            parts.append(str(value).encode("utf-8"))
    return b"|".join(parts)
