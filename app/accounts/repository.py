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
from collections.abc import Mapping, Sequence
from typing import Any

from app.accounts.models import (
    ACCOUNT_LIST_PAGE_SIZE,
    SECRET_FIELDS,
    AccountStatus,
    AccountView,
    AdminAccountListItem,
    SourceType,
)
from app.security.aead import EncryptedField

__all__ = [
    "ACCOUNT_SORT_OPTIONS",
    "count_accounts",
    "delete_accounts",
    "delete_account",
    "find_by",
    "find_duplicate",
    "get_account",
    "get_account_summary",
    "insert_account",
    "insert_audit",
    "list_account_ids",
    "list_error_ids",
    "health_summary",
    "list_accounts",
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
        "email_hint",
        "source_type",
        "plan_type",
        "quota_snapshot",
        "quota_reset_at",
        "last_refresh_at",
        "consecutive_failures",
        "success_count",
        "fail_count",
        "last_used_at",
        "last_error",
    }
)

_COLUMNS = (
    "id, account_id, jwt_sub, email_hash, email_hint, source_type, "
    "status, disabled, plan_type, quota_snapshot, quota_reset_at, "
    "last_refresh_at, consecutive_failures, success_count, fail_count, "
    "last_used_at, last_error, created_at, updated_at"
)

# 只读列表列：绝不包含 account_id/jwt_sub/email_hash/quota 快照 JSON，
# 也不从 account_secrets 取任何列（不解密、不读凭据）。
_LIST_COLUMNS = (
    "id",
    "source_type",
    "status",
    "plan_type",
    "quota_reset_at",
    "last_refresh_at",
    "created_at",
    "email_hint",
    "success_count",
    "fail_count",
    "last_used_at",
    "last_error",
    "CASE WHEN quota_snapshot IS NULL THEN 0 ELSE 1 END AS has_quota_snapshot",
    (
        "CASE WHEN quota_snapshot IS NULL OR NOT json_valid(quota_snapshot) THEN NULL "
        "WHEN json_type(quota_snapshot, '$.quota') IN ('integer', 'real') "
        "THEN CAST(json_extract(quota_snapshot, '$.quota') AS INTEGER) "
        "ELSE NULL END AS quota_remaining"
    ),
)
_LIST_SELECT = ", ".join(_LIST_COLUMNS)

ACCOUNT_SORT_OPTIONS = frozenset(
    {"created_desc", "quota_desc", "quota_asc", "fail_desc", "last_used_desc"}
)
_SORT_ORDERS = {
    "created_desc": "created_at DESC, id DESC",
    "quota_desc": "quota_remaining IS NULL ASC, quota_remaining DESC, created_at DESC, id DESC",
    "quota_asc": "quota_remaining IS NULL ASC, quota_remaining ASC, created_at DESC, id DESC",
    "fail_desc": "fail_count DESC, created_at DESC, id DESC",
    "last_used_desc": "last_used_at IS NULL ASC, last_used_at DESC, created_at DESC, id DESC",
}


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
        email_hint=row["email_hint"],
        success_count=int(row["success_count"]),
        fail_count=int(row["fail_count"]),
        last_used_at=row["last_used_at"],
        last_error=row["last_error"],
    )


def get_account(conn: sqlite3.Connection, account_id: str) -> AccountView | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM accounts WHERE id = ?", (account_id,)
    ).fetchone()
    return None if row is None else _row_to_view(row)


def _row_to_list_item(row: sqlite3.Row) -> AdminAccountListItem:
    return AdminAccountListItem(
        id=str(row["id"]),
        source_type=SourceType.parse(row["source_type"]),
        status=AccountStatus.parse(row["status"]),
        plan_type=row["plan_type"],
        quota_reset_at=row["quota_reset_at"],
        last_refresh_at=row["last_refresh_at"],
        created_at=str(row["created_at"]),
        has_quota_snapshot=bool(row["has_quota_snapshot"]),
        quota_remaining=(
            None if row["quota_remaining"] is None else int(row["quota_remaining"])
        ),
        email_hint=row["email_hint"],
        success_count=int(row["success_count"]),
        fail_count=int(row["fail_count"]),
        last_used_at=row["last_used_at"],
        last_error=row["last_error"],
    )


def _list_where(
    status: AccountStatus | str | None,
    source_type: SourceType | str | None,
) -> tuple[str, list[object]]:
    """静态列名 + 参数绑定的可选筛选（值只来自枚举白名单）。"""
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(AccountStatus.parse(status).value)
    if source_type is not None:
        clauses.append("source_type = ?")
        params.append(SourceType.parse(source_type).value)
    if not clauses:
        return "", params
    return " WHERE " + " AND ".join(clauses), params


def _query_clause(query: str | None) -> tuple[str, list[object]]:
    value = "" if query is None else query.strip().lower()
    if not value:
        return "", []
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    return (
        " AND (LOWER(id) LIKE ? ESCAPE '\\' OR "
        "LOWER(COALESCE(email_hint, '')) LIKE ? ESCAPE '\\' OR "
        "LOWER(COALESCE(last_error, '')) LIKE ? ESCAPE '\\' OR "
        "LOWER(COALESCE(plan_type, '')) LIKE ? ESCAPE '\\')",
        [pattern] * 4,
    )


def count_accounts(
    conn: sqlite3.Connection,
    *,
    status: AccountStatus | str | None = None,
    source_type: SourceType | str | None = None,
    query: str | None = None,
) -> int:
    """只读计数：只碰 ``accounts`` 元数据，不取凭据列。"""
    where, params = _list_where(status, source_type)
    query_sql, query_params = _query_clause(query)
    if query_sql:
        where += (" AND " if where else " WHERE ") + query_sql.removeprefix(" AND ")
        params.extend(query_params)
    row = conn.execute(f"SELECT COUNT(*) FROM accounts{where}", params).fetchone()
    return 0 if row is None else int(row[0])


def list_account_ids(
    conn: sqlite3.Connection, *, limit: int | None = None, only_enabled: bool = False
) -> tuple[str, ...]:
    """只读账号 ID 列表（批量刷新/导出用）；不读凭据、不解密。"""
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit 必须是正整数或 None")
    where = " WHERE disabled = 0" if only_enabled else ""
    sql = f"SELECT id FROM accounts{where} ORDER BY created_at DESC, id DESC"
    params: tuple[int, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    rows = conn.execute(sql, params).fetchall()
    return tuple(str(row[0]) for row in rows)


def list_error_ids(conn: sqlite3.Connection, *, limit: int | None = None) -> tuple[str, ...]:
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit 必须是正整数或 None")
    sql = "SELECT id FROM accounts WHERE status IN ('error', 'pending_manual_oauth') ORDER BY created_at DESC, id DESC"
    params: tuple[int, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    return tuple(str(row[0]) for row in conn.execute(sql, params).fetchall())


def health_summary(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) AS active,
               SUM(CASE WHEN status = 'quota_exhausted' THEN 1 ELSE 0 END) AS quota_exhausted,
               SUM(CASE WHEN status IN ('error', 'pending_manual_oauth') THEN 1 ELSE 0 END) AS error,
               SUM(CASE WHEN status = 'disabled' THEN 1 ELSE 0 END) AS disabled,
               SUM(CASE WHEN status = 'active' AND json_valid(quota_snapshot)
                   AND json_type(quota_snapshot, '$.quota') IN ('integer', 'real')
                   AND CAST(json_extract(quota_snapshot, '$.quota') AS INTEGER) > 0
                   THEN CAST(json_extract(quota_snapshot, '$.quota') AS INTEGER) ELSE 0 END) AS total_quota_remaining
        FROM accounts
        """
    ).fetchone()
    keys = ("total", "active", "quota_exhausted", "error", "disabled", "total_quota_remaining")
    return {key: int(row[key] or 0) for key in keys}


def list_accounts(
    conn: sqlite3.Connection,
    *,
    status: AccountStatus | str | None = None,
    source_type: SourceType | str | None = None,
    limit: int = ACCOUNT_LIST_PAGE_SIZE,
    offset: int = 0,
    query: str | None = None,
    sort: str | None = None,
) -> tuple[AdminAccountListItem, ...]:
    """只读安全列表：不解密/不读凭据密文表。"""
    if type(limit) is not int or limit < 1 or limit > ACCOUNT_LIST_PAGE_SIZE:
        raise ValueError("limit 必须是 1..固定页面大小的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    where, params = _list_where(status, source_type)
    query_sql, query_params = _query_clause(query)
    if query_sql:
        where += (" AND " if where else " WHERE ") + query_sql.removeprefix(" AND ")
        params.extend(query_params)
    order = _SORT_ORDERS.get(sort or "created_desc", _SORT_ORDERS["created_desc"])
    rows = conn.execute(
        f"SELECT {_LIST_SELECT} FROM accounts{where} "
        f"ORDER BY {order} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return tuple(_row_to_list_item(row) for row in rows)


def get_account_summary(
    conn: sqlite3.Connection, account_id: str
) -> AdminAccountListItem | None:
    """单条只读安全视图（删除确认页用）；不含凭据列、不解密。"""
    row = conn.execute(
        f"SELECT {_LIST_SELECT} FROM accounts WHERE id = ?", (account_id,)
    ).fetchone()
    return None if row is None else _row_to_list_item(row)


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
    email_hint: str | None = None,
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
            id, account_id, jwt_sub, email_hash, email_hint, source_type,
            status, disabled, plan_type, quota_snapshot, quota_reset_at,
            last_refresh_at, consecutive_failures, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?)
        """,
        (
            local_id,
            account_id,
            jwt_sub,
            email_hash,
            email_hint,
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


def delete_accounts(conn: sqlite3.Connection, account_ids: Sequence[str]) -> int:
    if not account_ids:
        return 0
    placeholders = ", ".join("?" for _ in account_ids)
    cursor = conn.execute(f"DELETE FROM accounts WHERE id IN ({placeholders})", account_ids)
    return int(cursor.rowcount)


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
