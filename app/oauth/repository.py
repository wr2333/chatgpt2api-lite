"""``oauth_sessions`` 数据访问层（纯 sqlite3，不持密钥、不解密）。

* 只存/取 hash 与 PKCE verifier 的 AEAD 密文；
* **不接收/不返回**明文 state、raw code、callback URL、token 或 secret；
* 不开启事务：写由 service 的 ``BEGIN IMMEDIATE``/``SAVEPOINT`` 包裹；
* 并发消费由条件 UPDATE 的 ``rowcount`` 保证只有一个成功者。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from app.oauth.models import (
    CONSUMED_MODE_CALLBACK,
    CONSUMED_MODE_RAW_CODE,
    OUTCOME_VALIDATED_NO_EXCHANGE,
)

__all__ = [
    "OAuthSessionRow",
    "claim_session",
    "count_active_sessions",
    "get_by_id",
    "get_by_state_hash",
    "insert_session",
    "purge_sessions",
]

_COLUMNS = (
    "id, state_hash, admin_subject_hash, redirect_uri_hash, "
    "verifier_key_version, verifier_nonce, verifier_ciphertext, "
    "created_at, expires_at, consumed_at, consumed_mode, outcome_code"
)


@dataclass(frozen=True, slots=True)
class OAuthSessionRow:
    """数据库行：只含 hash/密文，无任何明文凭据。"""

    id: str
    state_hash: str
    admin_subject_hash: str
    redirect_uri_hash: str
    verifier_key_version: int | None
    verifier_nonce: bytes | None = field(repr=False)
    verifier_ciphertext: bytes | None = field(repr=False)
    created_at: str
    expires_at: str
    consumed_at: str | None
    consumed_mode: str | None
    outcome_code: str | None

    def __repr__(self) -> str:
        return (
            f"OAuthSessionRow(id={self.id!r}, "
            f"created_at={self.created_at!r}, expires_at={self.expires_at!r}, "
            f"consumed_at={self.consumed_at!r}, "
            f"verifier=<hidden>)"
        )


def _row_to_model(row: sqlite3.Row) -> OAuthSessionRow:
    return OAuthSessionRow(
        id=str(row["id"]),
        state_hash=str(row["state_hash"]),
        admin_subject_hash=str(row["admin_subject_hash"]),
        redirect_uri_hash=str(row["redirect_uri_hash"]),
        verifier_key_version=row["verifier_key_version"],
        verifier_nonce=row["verifier_nonce"],
        verifier_ciphertext=row["verifier_ciphertext"],
        created_at=str(row["created_at"]),
        expires_at=str(row["expires_at"]),
        consumed_at=row["consumed_at"],
        consumed_mode=row["consumed_mode"],
        outcome_code=row["outcome_code"],
    )


def insert_session(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    state_hash: str,
    admin_subject_hash: str,
    redirect_uri_hash: str,
    verifier_key_version: int,
    verifier_nonce: bytes,
    verifier_ciphertext: bytes,
    created_at: str,
    expires_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO oauth_sessions (
            id, state_hash, admin_subject_hash, redirect_uri_hash,
            verifier_key_version, verifier_nonce, verifier_ciphertext,
            created_at, expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session_id,
            state_hash,
            admin_subject_hash,
            redirect_uri_hash,
            verifier_key_version,
            verifier_nonce,
            verifier_ciphertext,
            created_at,
            expires_at,
        ),
    )


def get_by_id(conn: sqlite3.Connection, session_id: str) -> OAuthSessionRow | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM oauth_sessions WHERE id = ?", (session_id,)
    ).fetchone()
    return None if row is None else _row_to_model(row)


def get_by_state_hash(conn: sqlite3.Connection, state_hash: str) -> OAuthSessionRow | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM oauth_sessions WHERE state_hash = ?", (state_hash,)
    ).fetchone()
    return None if row is None else _row_to_model(row)


def count_active_sessions(conn: sqlite3.Connection, *, now: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM oauth_sessions "
        "WHERE consumed_at IS NULL AND expires_at > ?",
        (now,),
    ).fetchone()
    return int(row[0])


def purge_sessions(conn: sqlite3.Connection, *, now: str) -> int:
    """删除已过期或已消费会话；返回删除行数。无需 OAuth 配置。"""
    cursor = conn.execute(
        "DELETE FROM oauth_sessions WHERE consumed_at IS NOT NULL OR expires_at <= ?",
        (now,),
    )
    return int(cursor.rowcount if cursor.rowcount is not None else 0)


def claim_session(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    admin_subject_hash: str,
    consumed_at: str,
    consumed_mode: str,
    outcome_code: str,
) -> int:
    """条件消费：只有未消费/未过期/管理员匹配的行会被更新并清空 verifier。"""
    if consumed_mode not in (CONSUMED_MODE_CALLBACK, CONSUMED_MODE_RAW_CODE):
        raise ValueError("consumed_mode 非法")
    if outcome_code != OUTCOME_VALIDATED_NO_EXCHANGE:
        raise ValueError("outcome_code 非法")
    cursor = conn.execute(
        """
        UPDATE oauth_sessions
        SET consumed_at = ?,
            consumed_mode = ?,
            outcome_code = ?,
            verifier_key_version = NULL,
            verifier_nonce = NULL,
            verifier_ciphertext = NULL
        WHERE id = ?
          AND admin_subject_hash = ?
          AND consumed_at IS NULL
          AND expires_at > ?
          AND verifier_key_version IS NOT NULL
        """,
        (
            consumed_at,
            consumed_mode,
            outcome_code,
            session_id,
            admin_subject_hash,
            consumed_at,
        ),
    )
    return int(cursor.rowcount if cursor.rowcount is not None else 0)
