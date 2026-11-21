"""运行参数服务层：解析既有 ``settings`` 行 + 全字段原子更新。

边界：
* 复用 Phase 0 的 ``settings`` 表，**不改表结构、不新增迁移**；
* ``resolve``/``snapshot`` 只读，不写库、不写审计；
* ``update`` 先对全部 7 个字段完成校验（任何非法输入在开启事务前就失败，
  绝不产生部分写入），再用**单个事务/SAVEPOINT**写入全部 7 个固定键；
* 顶层用 ``BEGIN IMMEDIATE``，调用方已在事务内时用唯一 ``SAVEPOINT``，
  与账号/API Key 服务保持同一嵌套风格；SQL 或校验错误一律回滚，无部分行；
* 不新增 audit action、不写审计表、不记日志、不联网、不读凭据。
"""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from app.runtime_settings import repository
from app.runtime_settings.models import (
    RUNTIME_SETTING_KEYS,
    RuntimeSettings,
    RuntimeSettingsSnapshot,
    decode_runtime_settings,
    encode_runtime_settings,
    parse_form_settings,
    utc_now,
)

__all__ = ["RuntimeSettingsService"]

_SAVEPOINT_SEQ = itertools.count(1)


class RuntimeSettingsService:
    """固定白名单运行参数的读/写入口（每请求构造一次）。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        if conn is None:
            raise ValueError("conn 不能为空")
        self._conn = conn

    # ---------------------------------------------------------------- 事务
    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """外层无事务时 ``BEGIN IMMEDIATE``；已有事务时用唯一 SAVEPOINT 嵌套。"""
        if self._conn.in_transaction:
            name = f"runtime_settings_sp_{next(_SAVEPOINT_SEQ)}"
            self._conn.execute(f"SAVEPOINT {name}")
            try:
                yield
            except BaseException:
                try:
                    self._conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                except sqlite3.Error:
                    pass
                try:
                    self._conn.execute(f"RELEASE SAVEPOINT {name}")
                except sqlite3.Error:
                    pass
                raise
            else:
                self._conn.execute(f"RELEASE SAVEPOINT {name}")
            return

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            try:
                self._conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        else:
            self._conn.execute("COMMIT")

    # ---------------------------------------------------------------- 读取
    def snapshot(self) -> RuntimeSettingsSnapshot:
        """只读解析：缺失键用默认，已有非法值 fail-closed（固定错误）。"""
        return decode_runtime_settings(repository.read_runtime_rows(self._conn))

    def resolve(self) -> RuntimeSettings:
        """只读解析出的 7 个值（不含来源信息）。"""
        return self.snapshot().values

    # ---------------------------------------------------------------- 写入
    def update(self, payload: Mapping[str, object]) -> RuntimeSettings:
        """先全字段校验，再单事务写入全部 7 键；失败不产生部分写入。"""
        values = parse_form_settings(payload)
        encoded = encode_runtime_settings(values)
        timestamp = utc_now()
        with self._transaction():
            for key in RUNTIME_SETTING_KEYS:
                repository.upsert_runtime_row(
                    self._conn,
                    key=key,
                    value_json=encoded[key],
                    updated_at=timestamp,
                )
        return values
