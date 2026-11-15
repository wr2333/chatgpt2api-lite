"""Forward-only SQL 迁移执行器。

* 迁移文件为 ``app/migrations/NNNN_name.sql``，按 NNNN 升序；
* 版本记录写入 ``schema_migrations``（version 主键），不重复执行；
* 每个迁移在单个事务内执行，SQL 与版本记录一起提交/回滚；
* 数据库中已有的版本若在文件集合中不存在 → 视为阻塞错误（forward-only，缺文件不可静默跳过）；
* **只读模式**（``read_only=True``）用于就绪检查：绝不执行任何 DDL，
  ``schema_migrations`` 缺失时抛明确错误而不是泛化异常。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "Migration",
    "MigrationError",
    "MigrationState",
    "MIGRATIONS_DIR",
    "RETIRED_VERSIONS",
    "applied_versions",
    "discover_migrations",
    "latest_version",
    "run_migrations",
    "state",
]

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_FILENAME_RE = re.compile(r"^(\d{4,})_([A-Za-z0-9_]+)\.sql$")
# 已退役的历史版本：旧库的 schema_migrations 仍可能有记录，但文件已删除。
RETIRED_VERSIONS: dict[int, str] = {7: "image_download_tokens"}

SCHEMA_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
"""


class MigrationError(RuntimeError):
    """迁移失败或迁移状态不一致。消息不含数据内容。"""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    path: Path

    @property
    def sql(self) -> str:
        return self.path.read_text(encoding="utf-8")


@dataclass(frozen=True, slots=True)
class MigrationState:
    current_version: int
    applied: tuple[int, ...]
    pending: tuple[Migration, ...]

    @property
    def up_to_date(self) -> bool:
        return not self.pending


def discover_migrations(migrations_dir: str | Path | None = None) -> tuple[Migration, ...]:
    directory = Path(migrations_dir) if migrations_dir is not None else MIGRATIONS_DIR
    if not directory.is_dir():
        raise MigrationError(f"迁移目录不存在：{directory.name}")

    found: dict[int, Migration] = {}
    for path in sorted(directory.glob("*.sql")):
        match = _FILENAME_RE.match(path.name)
        if match is None:
            raise MigrationError(f"迁移文件名非法：{path.name}")
        version = int(match.group(1))
        if version in found:
            raise MigrationError(f"迁移版本重复：{version:04d}")
        found[version] = Migration(version=version, name=match.group(2), path=path)
    return tuple(found[v] for v in sorted(found))


def latest_version(migrations_dir: str | Path | None = None) -> int:
    migrations = discover_migrations(migrations_dir)
    return migrations[-1].version if migrations else 0


def _ensure_schema_table(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_TABLE_SQL)


def schema_table_exists(conn: sqlite3.Connection) -> bool:
    """只读判断迁移表是否已存在（不创建任何对象）。"""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    return row is not None


def applied_versions(conn: sqlite3.Connection, *, read_only: bool = False) -> tuple[int, ...]:
    """读取已应用版本。

    ``read_only=True`` 时：不执行 ``CREATE TABLE IF NOT EXISTS``，表缺失即抛
    :class:`MigrationError`（数据库尚未迁移），避免只读连接上产生任何写副作用。
    """
    if read_only:
        if not schema_table_exists(conn):
            raise MigrationError("schema_migrations 表不存在：数据库尚未迁移")
    else:
        _ensure_schema_table(conn)
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    return tuple(int(row[0]) for row in rows)


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _apply_one(conn: sqlite3.Connection, migration: Migration, applied_at: str) -> None:
    body = migration.sql.strip().rstrip(";")
    insert = (
        "INSERT INTO schema_migrations (version, name, applied_at) VALUES ("
        f"{migration.version}, {_sql_literal(migration.name)}, {_sql_literal(applied_at)}"
        ");"
    )
    # executescript 本身会在已开启事务时先 COMMIT，因此把 BEGIN/COMMIT 写进脚本，
    # 保证「DDL + 版本记录」在同一次事务内提交。
    script = "BEGIN IMMEDIATE;\n" + body + ";\n" + insert + "\nCOMMIT;\n"
    try:
        conn.executescript(script)
    except sqlite3.Error as exc:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise MigrationError(f"迁移 {migration.version:04d}_{migration.name} 执行失败：{exc}") from exc


def run_migrations(
    conn: sqlite3.Connection, migrations_dir: str | Path | None = None
) -> tuple[int, ...]:
    """按顺序执行未应用的迁移，返回本次实际应用的版本号。"""
    migrations = discover_migrations(migrations_dir)
    known = {m.version for m in migrations}
    already = applied_versions(conn)

    missing = [v for v in already if v not in known and v not in RETIRED_VERSIONS]
    if missing:
        raise MigrationError("数据库中的迁移版本在文件集合中缺失，拒绝继续")

    applied_now: list[int] = []
    for migration in migrations:
        if migration.version in already:
            continue
        _apply_one(conn, migration, datetime.now(timezone.utc).isoformat(timespec="seconds"))
        applied_now.append(migration.version)
    return tuple(applied_now)


def state(
    conn: sqlite3.Connection,
    migrations_dir: str | Path | None = None,
    *,
    read_only: bool = False,
) -> MigrationState:
    """返回迁移状态；``read_only=True`` 时绝不执行 DDL（就绪检查专用）。"""
    migrations = discover_migrations(migrations_dir)
    applied = applied_versions(conn, read_only=read_only)
    pending = tuple(m for m in migrations if m.version not in applied)
    current = applied[-1] if applied else 0
    return MigrationState(current_version=current, applied=applied, pending=pending)
