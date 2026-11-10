"""账号数据访问层：纯 sqlite3 SQL，不持有密钥、不接触明文凭据。

* 只读写 ``accounts`` 元数据、``account_secrets`` 密文封装与 ``audit_log``；
* 不接受/不返回明文凭据（密文封装为 :class:`EncryptedField`）；
* 本模块**不开启任何事务**：所有业务写必须由 service 用
  ``BEGIN IMMEDIATE``（或已有事务内的唯一 ``SAVEPOINT``）显式包裹，
  保证状态/密文/审计原子性；
* 动态 SQL 的列名一律来自固定白名单，不拼接外部输入。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Any

from app.accounts.models import (
    SECRET_FIELDS,
    AccountStatus,
    AccountView,
    SourceType,
)
from app.security.aead import EncryptedField

__all__ = [
    "delete_account",
    "find_by",
    "find_duplicate",
    "get_account",
    "insert_account",
    "insert_audit",
    "read_secret",
    "secret_fields",
    "update_metadata",
    "update_status",
    "upsert_secret",
]

_LOOKUP_COLUMNS = frozenset({"account_id", "jwt_sub", "email_hash"})
_METADATA_COLUMNS = frozenset(
    {
        "account_id",
        "jwt_sub",
        "email_hash",
        "plan_type",
        "quota_snapshot",
        "quota_reset_at",
        "last_refresh_at",
        "consecutive_failures",
    }
)

_COLUMNS = (
    "id, account_id, jwt_sub, email_hash, source_type, status, disabled, "
    "plan_type, quota_snapshot, quota_reset_at, last_refresh_at, "
    "consecutive_failures, created_at, updated_at"
)


def _parse_quota(text: object) -> Mapping[str, Any] | None:
    if text is None:
        return None
    if not isinstance(text, str):
        raise ValueError("quota_snapshot 存储值非法")
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("quota_snapshot 存储值不是 JSON object")
    return parsed


def _row_to_view(row: sqlite3.Row) -> AccountView:
    return AccountView(
        id=str(row["id"]),
        account_id=row["account_id"],
        jwt_sub=row["jwt_sub"],
        email_hash=row["email_hash"],
        source_type=SourceType.parse(row["source_type"]),
        status=AccountStatus.parse(row["status"]),
        disabled=bool(row["disabled"]),
        plan_type=row["plan_type"],
        quota_snapshot=_parse_quota(row["quota_snapshot"]),
        quota_reset_at=row["quota_reset_at"],
        last_refresh_at=row["last_refresh_at"],
        consecutive_failures=int(row["consecutive_failures"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def get_account(conn: sqlite3.Connection, account_id: str) -> AccountView | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM accounts WHERE id = ?", (account_id,)
    ).fetchone()
    return None if row is None else _row_to_view(row)


def find_by(conn: sqlite3.Connection, column: str, value: str) -> str | None:
    """按白名单列查本地 ID；不返回任何其它列。"""
    if column not in _LOOKUP_COLUMNS:
        raise ValueError("查询列不在白名单")
    row = conn.execute(
        f"SELECT id FROM accounts WHERE {column} = ?", (value,)
    ).fetchone()
    return None if row is None else str(row[0])


def find_duplicate(
    conn: sqlite3.Connection,
    *,
    account_id: str | None,
    jwt_sub: str | None,
    email_hash: str | None,
) -> tuple[str, str] | None:
    """按固定优先级 account_id → jwt_sub → email 查重，返回 (本地ID, 依据)。"""
    checks = (
        ("account_id", account_id, "account_id"),
        ("jwt_sub", jwt_sub, "jwt_sub"),
        ("email_hash", email_hash, "email"),
    )
    for column, value, reason in checks:
        if value is None:
            continue
        existing = find_by(conn, column, value)
        if existing is not None:
            return existing, reason
    return None


def insert_account(
    conn: sqlite3.Connection,
    *,
    local_id: str,
    source_type: SourceType,
    account_id: str | None = None,
    jwt_sub: str | None = None,
    email_hash: str | None = None,
    plan_type: str | None = None,
    quota_snapshot_json: str | None = None,
    quota_reset_at: str | None = None,
    disabled: bool = False,
    created_at: str,
    updated_at: str,
) -> None:
    """插入账号元数据（初始 status 由 ``disabled`` 决定）；不含任何凭据。"""
    status = "disabled" if disabled else "active"
    conn.execute(
        """
        INSERT INTO accounts (
            id, account_id, jwt_sub, email_hash, source_type, status, disabled,
            plan_type, quota_snapshot, quota_reset_at, last_refresh_at,
            consecutive_failures, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?)
        """,
        (
            local_id,
            account_id,
            jwt_sub,
            email_hash,
            source_type.value,
            status,
            1 if disabled else 0,
            plan_type,
            quota_snapshot_json,
            quota_reset_at,
            created_at,
            updated_at,
        ),
    )


def upsert_secret(
    conn: sqlite3.Connection,
    *,
    account_id: str,
    field: str,
    envelope: EncryptedField,
    updated_at: str,
) -> None:
    if field not in SECRET_FIELDS:
        raise ValueError("凭据字段不在白名单")
    if not isinstance(envelope, EncryptedField):
        raise ValueError("envelope 必须是 EncryptedField")
    conn.execute(
        """
        INSERT INTO account_secrets (account_id, field, key_version, nonce, ciphertext, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(account_id, field) DO UPDATE SET
            key_version = excluded.key_version,
            nonce = excluded.nonce,
            ciphertext = excluded.ciphertext,
            updated_at = excluded.updated_at
        """,
        (
            account_id,
            field,
            envelope.key_version,
            envelope.nonce,
            envelope.ciphertext,
            updated_at,
        ),
    )


def read_secret(
    conn: sqlite3.Connection, account_id: str, field: str
) -> EncryptedField | None:
    if field not in SECRET_FIELDS:
        raise ValueError("凭据字段不在白名单")
    row = conn.execute(
        "SELECT key_version, nonce, ciphertext FROM account_secrets "
        "WHERE account_id = ? AND field = ?",
        (account_id, field),
    ).fetchone()
    if row is None:
        return None
    return EncryptedField(
        key_version=row["key_version"],
        nonce=row["nonce"],
        ciphertext=row["ciphertext"],
    )


def secret_fields(conn: sqlite3.Connection, account_id: str) -> tuple[str, ...]:
    rows = conn.execute(
        "SELECT field FROM account_secrets WHERE account_id = ? ORDER BY field",
        (account_id,),
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


def update_status(
    conn: sqlite3.Connection,
    *,
    account_id: str,
    status: AccountStatus,
    disabled: bool,
    updated_at: str,
) -> bool:
    cursor = conn.execute(
        "UPDATE accounts SET status = ?, disabled = ?, updated_at = ? WHERE id = ?",
        (status.value, 1 if disabled else 0, updated_at, account_id),
    )
    return cursor.rowcount == 1


def update_metadata(
    conn: sqlite3.Connection,
    *,
    account_id: str,
    updates: Mapping[str, Any],
    updated_at: str,
) -> bool:
    """更新白名单元数据列（空 updates 只刷新 updated_at）。"""
    columns = tuple(updates)
    for column in columns:
        if column not in _METADATA_COLUMNS:
            raise ValueError("元数据列不在白名单")
    assignments = "".join(f"{column} = ?, " for column in columns)
    sql = f"UPDATE accounts SET {assignments}updated_at = ? WHERE id = ?"
    params = [updates[column] for column in columns]
    params.extend([updated_at, account_id])
    cursor = conn.execute(sql, params)
    return cursor.rowcount == 1


def delete_account(conn: sqlite3.Connection, account_id: str) -> bool:
    cursor = conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    return cursor.rowcount == 1


def insert_audit(
    conn: sqlite3.Connection,
    *,
    actor: str,
    action: str,
    target_ref: str | None,
    ip: str | None,
    created_at: str,
) -> None:
    """只写入固定字段；调用方负责白名单校验，DB CHECK 兜底。"""
    conn.execute(
        """
        INSERT INTO audit_log (actor, action, target_ref, ip, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (actor, action, target_ref, ip, created_at),
    )
