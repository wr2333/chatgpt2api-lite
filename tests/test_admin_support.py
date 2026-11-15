"""管理员测试辅助：临时迁移库、低迭代假 hasher、假时钟。

只使用构造的假值；不读取/列出任何真实凭据目录。
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app import db, migrate
from app.admin import initial, models
from app.admin.passwords import PasswordHasher
from app.admin.service import AdminService
from tests.test_accounts_support import make_cipher

FIXED_NOW = "2025-01-01T00:00:00.000000Z"
TEST_ITERATIONS = 64
INITIAL_PASSWORD = "initial-password-0123456789"
NEW_PASSWORD = "changed-password-0123456789"
NEW_USERNAME = "ops-admin"


@dataclass
class FakeClock:
    value: str = FIXED_NOW

    def __call__(self) -> str:
        return self.value

    def advance(self, seconds: int) -> str:
        self.value = models.add_seconds(seconds, base=self.value)
        return self.value

    def set(self, value: str) -> None:
        self.value = value


def open_migrated_db(directory: Path) -> sqlite3.Connection:
    directory.mkdir(parents=True, exist_ok=True)
    conn = db.connect(directory / "app.sqlite3")
    migrate.run_migrations(conn)
    return conn


def open_admin(
    directory: Path,
    *,
    clock: FakeClock | None = None,
    hasher: PasswordHasher | None = None,
    password: str = INITIAL_PASSWORD,
    initial_path: Path | None = None,
) -> tuple[sqlite3.Connection, AdminService, FakeClock, Path]:
    """建立迁移库、写入假初始管理员并返回 service。"""
    conn = open_migrated_db(directory)
    resolved_clock = clock if clock is not None else FakeClock()
    resolved_hasher = hasher if hasher is not None else PasswordHasher(
        iterations=TEST_ITERATIONS
    )
    path = initial_path if initial_path is not None else directory / "secrets" / initial.INITIAL_PASSWORD_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    initial.ensure_initial_admin(
        conn,
        path=path,
        hasher=resolved_hasher,
        allow_non_posix=os.name != "posix",
        now=resolved_clock.value,
    )
    # ensure 生成的初始密码固定为 admin（首次登录强制改密）；测试改为已知假密码
    # 以稳定断言，并使用与初始化相同的 hash_initial（不受 12 字节新密码下限约束）。
    verifier = resolved_hasher.hash_initial(password)
    conn.execute("UPDATE admin_credentials SET password_verifier = ? WHERE id = 1", (verifier,))
    path.write_text(password + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(path, 0o400)
    service = AdminService(
        conn,
        make_cipher(),
        hasher=resolved_hasher,
        initial_password_path=path,
        now=resolved_clock,
        allow_non_posix=os.name != "posix",
    )
    return conn, service, resolved_clock, path


def credential_row(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute("SELECT * FROM admin_credentials WHERE id = 1").fetchone()


def session_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM admin_sessions ORDER BY created_at, id"))


def audit_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM audit_log ORDER BY id"))


def row_text(row: sqlite3.Row | None) -> str:
    if row is None:
        return ""
    return "|".join("" if value is None else str(value) for value in tuple(row))
