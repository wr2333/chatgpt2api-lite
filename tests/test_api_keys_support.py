"""API Key 测试辅助：临时库、假数据插入与审计读取。

只使用构造的假值；不读取/列出/访问任何真实凭据样本目录。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app import db, migrate
from app.api_keys.service import ApiKeyService
from app.api_keys.models import API_KEY_DIGEST_LABEL
from tests.test_accounts_support import make_cipher

FIXED_CREATED_AT = "2025-01-01T00:00:00.000000Z"


def open_migrated_db(directory: Path) -> sqlite3.Connection:
    directory.mkdir(parents=True, exist_ok=True)
    conn = db.connect(directory / "app.sqlite3")
    migrate.run_migrations(conn)
    return conn


def open_service(directory: Path, *, cipher=None) -> tuple[sqlite3.Connection, ApiKeyService]:
    conn = open_migrated_db(directory)
    return conn, ApiKeyService(conn, cipher if cipher is not None else make_cipher())


def digest_of(cipher, token: str) -> str:
    return cipher.sealed_digest(token, API_KEY_DIGEST_LABEL)


def insert_api_key_row(conn: sqlite3.Connection, **overrides) -> str:
    values = {
        "id": "a" * 32,
        "key_hash": "b" * 64,
        "prefix": "sk-lite-abcd",
        "name": "fixture-key",
        "created_at": FIXED_CREATED_AT,
        "last_used_at": None,
        "revoked_at": None,
    }
    values.update(overrides)
    conn.execute(
        """
        INSERT INTO api_keys (id, key_hash, prefix, name, created_at, last_used_at, revoked_at)
        VALUES (:id, :key_hash, :prefix, :name, :created_at, :last_used_at, :revoked_at)
        """,
        values,
    )
    return str(values["id"])


def api_key_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM api_keys ORDER BY id"))


def audit_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM audit_log ORDER BY id"))


def audit_actions(conn: sqlite3.Connection) -> list[str]:
    return [str(row["action"]) for row in audit_rows(conn)]


def audit_text(conn: sqlite3.Connection) -> str:
    return "\n".join(
        "|".join("" if value is None else str(value) for value in row)
        for row in audit_rows(conn)
    )
