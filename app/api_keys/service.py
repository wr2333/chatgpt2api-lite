"""API Key 服务层：安全生成、恒时验证、条件吊销与固定审计。

边界（Phase 4A 首个切片）：
* **零网络**：不发起任何 HTTP/上游请求，不注册路由；
* 明文密钥由 ``secrets`` 生成，只在 ``create`` 的返回值中出现一次；
* 库中只存 ``FieldCipher.sealed_digest(token, label)`` 与固定长度展示前缀；
* ``verify`` 只以 hash 查表 + ``hmac.compare_digest`` 恒时比较，未命中/吊销/
  格式错误只给出固定安全码，绝不回显输入；
* 有效验证只按固定间隔（60s）用**单条条件 UPDATE** 更新 ``last_used_at``；
* 顶层业务写由 ``BEGIN IMMEDIATE`` 包裹；调用方已在事务内时改用唯一
  ``SAVEPOINT``，与账号服务保持同一嵌套/重入风格；
* ``verify`` 的授权结论只取自**事务/``SAVEPOINT`` 内一条无值变更的条件
  ``UPDATE ... WHERE id=? AND key_hash=? AND revoked_at IS NULL`` 之后**的
  权威重读（见 ``verify`` 文档）：顶层由 ``BEGIN IMMEDIATE`` 建立写锁事务，
  嵌套时同一条件写强制取得/确认写锁；外层旧只读快照无法升级
  （``SQLITE_BUSY_SNAPSHOT`` 等）时 fail-closed，绝不返回过期的 active view。
"""

from __future__ import annotations

import hmac
import itertools
import secrets
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from app.accounts.models import AUDIT_ACTORS, MAX_IP_LENGTH, utc_now
from app.api_keys import repository
from app.api_keys.models import (
    API_KEY_CREATE,
    API_KEY_DIGEST_LABEL,
    API_KEY_PREFIX,
    API_KEY_PREFIX_LENGTH,
    API_KEY_RANDOM_BYTES,
    API_KEY_REVOKE,
    LAST_USED_MIN_INTERVAL_SECONDS,
    LIST_DEFAULT_LIMIT,
    REVOKED_KEY,
    UNKNOWN_KEY,
    ApiKeyError,
    ApiKeyNotFound,
    ApiKeyRejected,
    ApiKeyValidationError,
    ApiKeyView,
    CreatedApiKey,
    is_digest,
    require_local_id,
    require_name,
    require_presented_token,
    utc_ago,
)

__all__ = ["ApiKeyService", "DigestCipherLike", "TOKEN_GENERATION_ATTEMPTS"]

TOKEN_GENERATION_ATTEMPTS = 3

# 未命中时也做一次恒时比较，避免明显的“先返回”时序差异。
_DUMMY_DIGEST = "0" * 64

_SAVEPOINT_SEQ = itertools.count(1)


class DigestCipherLike(Protocol):
    """结构类型（运行时只检查 ``sealed_digest``）。"""

    def sealed_digest(self, value: str, label: str) -> str: ...


def _is_hash_collision(exc: sqlite3.IntegrityError) -> bool:
    """只识别 api_keys.key_hash 的 UNIQUE 冲突；不返回/记录任何值。"""
    return "UNIQUE constraint failed: api_keys.key_hash" in str(exc)


class ApiKeyService:
    def __init__(self, conn: sqlite3.Connection, cipher: DigestCipherLike) -> None:
        if conn is None:
            raise ValueError("conn 不能为空")
        if not hasattr(cipher, "sealed_digest"):
            raise ValueError("cipher 必须提供 sealed_digest")
        try:
            foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()
        except sqlite3.Error:
            raise ApiKeyError("无法确认数据库外键约束状态") from None
        if foreign_keys is None or int(foreign_keys[0]) != 1:
            raise ApiKeyError("数据库连接未启用外键约束（PRAGMA foreign_keys=ON）")
        self._conn = conn
        self._cipher = cipher

    # ---------------------------------------------------------------- 事务
    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """外层无事务时 ``BEGIN IMMEDIATE``；已有事务时用唯一 SAVEPOINT 嵌套。"""
        if self._conn.in_transaction:
            name = f"api_key_service_sp_{next(_SAVEPOINT_SEQ)}"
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

    # ---------------------------------------------------------------- 创建
    def create(
        self,
        name: object,
        *,
        actor: str = "admin",
        ip: str | None = None,
    ) -> CreatedApiKey:
        """创建密钥：明文只在本返回值中出现一次；库中只有 hash + 展示前缀。"""
        validated_name = require_name(name)
        self._check_actor(actor)
        self._check_ip(ip)

        key_id = uuid.uuid4().hex
        now = utc_now()
        token: str | None = None
        try:
            with self._transaction():
                for _ in range(TOKEN_GENERATION_ATTEMPTS):
                    candidate = self._new_token()
                    candidate_hash = self._digest(candidate)
                    try:
                        repository.insert_api_key(
                            self._conn,
                            key_id=key_id,
                            key_hash=candidate_hash,
                            prefix=candidate[:API_KEY_PREFIX_LENGTH],
                            name=validated_name,
                            created_at=now,
                        )
                    except sqlite3.IntegrityError as exc:
                        if _is_hash_collision(exc):
                            # 随机碰撞：换新 nonce 重试；不暴露任何值。
                            continue
                        raise ApiKeyError("API Key 写入违反数据库约束") from None
                    token = candidate
                    break
                if token is None:
                    raise ApiKeyError("API Key 生成冲突，请重试")
                self._audit(API_KEY_CREATE, key_id, actor, ip, now)
                view = repository.get_api_key(self._conn, key_id)
        except ApiKeyError:
            raise
        except sqlite3.Error:
            # 不转发 SQLite 原始文本（可能含参数/列值）。
            raise ApiKeyError("API Key 写入失败") from None
        if view is None:  # pragma: no cover - 插入成功后不应发生
            raise ApiKeyError("API Key 写入后读取失败")
        return CreatedApiKey(token=token, key=view)

    # ---------------------------------------------------------------- 验证
    def verify(self, presented: object) -> ApiKeyView:
        """验证 API Key 并节流更新 ``last_used_at``；不记录密钥。

        授权结论的线性化点在事务内的**受限无值变更条件写**之后：先在事务/
        ``SAVEPOINT`` 内执行一条 ``UPDATE ... WHERE id=? AND key_hash=? AND
        revoked_at IS NULL``（``revoked_at = revoked_at``，不改任何值），强制
        取得或确认写锁；只有该条件写命中后，同一持锁期间的权威重读才给出结论
        并返回有效视图。

        * 顶层调用：事务本身就是 ``BEGIN IMMEDIATE``；条件写再次确认该 key
          在写锁下仍未吊销。因此另一连接的 ``revoke`` 要么在本事务开始前提交
          （条件写不命中 → 固定拒绝），要么只能在本事务提交之后插入，不存在
          “判定为有效、返回前被吊销”的窗口。
        * 调用方已在外层事务：用唯一 ``SAVEPOINT``，同一条件写在外层事务内
          确认写锁；若外层是只读 ``deferred`` 快照且已被并发写者改旧，写锁
          升级失败（``SQLITE_BUSY_SNAPSHOT`` 等）或条件写不命中，一律
          fail-closed 报错，绝不因 ``last_used_at`` 处于 60s 节流而返回旧
          active view。

        无锁的第一遍查表只用于让垃圾/未知 token 快速失败（不产生任何有效视图，
        也不为这类请求抢写锁），不作为授权结论；它的本地 id 只用于条件写的
        定位（id 不可变）。条件写未命中但持锁重读仍为 active 属矛盾状态，同样
        fail-closed。节流语义不变：只在 60s 窗口外用单条条件 UPDATE 写
        ``last_used_at``，不写审计、不记录 token。
        """
        token = require_presented_token(presented)
        digest = self._digest(token)
        # 无锁快筛：未知/已吊销/摘要异常在这里固定拒绝，不进入事务、不抢写锁。
        candidate = self._authorized_row(digest)
        try:
            with self._transaction():
                # 受限条件写：取/确认写锁并确认“该 id+hash 仍未吊销”。旧只读
                # 快照无法升级时在此抛错；不改变任何列值、不碰 last_used。
                try:
                    confirmed = repository.confirm_active_key(
                        self._conn, key_id=candidate.id, key_hash=digest
                    )
                except sqlite3.Error:
                    raise ApiKeyError("API Key 校验失败") from None
                # 持锁后的权威重读：吊销/未知在此固定拒绝，不交出视图。
                stored = self._authorized_row(digest)
                if not confirmed:
                    # 条件写未命中但重读仍为 active：矛盾/过期状态，fail-closed。
                    raise ApiKeyError("API Key 校验失败")
                now = utc_now()
                try:
                    updated = repository.touch_last_used(
                        self._conn,
                        key_id=stored.id,
                        now=now,
                        stale_before=utc_ago(LAST_USED_MIN_INTERVAL_SECONDS),
                    )
                except sqlite3.Error:
                    raise ApiKeyError("API Key 使用时间更新失败") from None
                if updated:
                    last_used_at = now
                else:
                    # 条件更新未命中：安全重读确认吊销状态后才交出有效视图。
                    current = self._authorized_row(digest)
                    if current.id != stored.id:  # pragma: no cover - UNIQUE(key_hash)
                        raise ApiKeyRejected(UNKNOWN_KEY)
                    last_used_at = current.last_used_at
                view = ApiKeyView(
                    id=stored.id,
                    prefix=stored.prefix,
                    name=stored.name,
                    created_at=stored.created_at,
                    last_used_at=last_used_at,
                    revoked_at=None,
                )
        except ApiKeyError:
            raise
        except sqlite3.Error:
            # 含拿锁失败（如 SQLITE_BUSY_SNAPSHOT）：不返回视图，固定报错。
            raise ApiKeyError("API Key 校验失败") from None
        return view

    def _authorized_row(self, digest: str) -> repository.StoredApiKey:
        """按摘要查表并做恒时比较/吊销判定；拒绝时只给固定安全码。"""
        try:
            stored = repository.find_api_key_by_hash(self._conn, digest)
        except sqlite3.Error:
            raise ApiKeyError("API Key 查询失败") from None
        if stored is None or not is_digest(stored.key_hash):
            hmac.compare_digest(_DUMMY_DIGEST, digest)
            raise ApiKeyRejected(UNKNOWN_KEY)
        if not hmac.compare_digest(stored.key_hash, digest):
            raise ApiKeyRejected(UNKNOWN_KEY)
        if stored.revoked_at is not None:
            raise ApiKeyRejected(REVOKED_KEY)
        return stored

    # ---------------------------------------------------------------- 只读列表
    def list_keys(self, limit: object = LIST_DEFAULT_LIMIT) -> tuple[ApiKeyView, ...]:
        """设置页只读列表；不写审计、不改 schema、绝不返回 hash/token。"""
        try:
            return repository.list_keys(self._conn, limit=limit)  # type: ignore[arg-type]
        except ValueError:
            raise ApiKeyValidationError("limit 必须是 1..100 的整数") from None
        except sqlite3.Error:
            raise ApiKeyError("API Key 查询失败") from None

    # ---------------------------------------------------------------- 吊销
    def revoke(
        self, key_id: object, *, actor: str = "admin", ip: str | None = None
    ) -> ApiKeyView:
        """按本地 32hex ID 吊销；重复调用幂等且不重复写审计。"""
        local_id = require_local_id(key_id)
        self._check_actor(actor)
        self._check_ip(ip)
        now = utc_now()
        try:
            with self._transaction():
                current = repository.get_api_key(self._conn, local_id)
                if current is None:
                    raise ApiKeyNotFound("API Key 不存在")
                if current.revoked_at is None:
                    changed = repository.revoke_api_key(
                        self._conn, key_id=local_id, revoked_at=now
                    )
                    if changed:
                        self._audit(API_KEY_REVOKE, local_id, actor, ip, now)
                view = repository.get_api_key(self._conn, local_id)
        except ApiKeyError:
            raise
        except sqlite3.Error:
            raise ApiKeyError("API Key 吊销失败") from None
        if view is None:  # pragma: no cover - 已存在行的条件更新
            raise ApiKeyError("API Key 吊销后读取失败")
        return view

    # ---------------------------------------------------------------- 内部
    @staticmethod
    def _new_token() -> str:
        token = API_KEY_PREFIX + secrets.token_urlsafe(API_KEY_RANDOM_BYTES)
        try:
            require_presented_token(token)
        except ApiKeyRejected:
            raise ApiKeyError("API Key 生成失败") from None
        return token

    def _digest(self, token: str) -> str:
        try:
            digest = self._cipher.sealed_digest(token, API_KEY_DIGEST_LABEL)
        except Exception:
            raise ApiKeyError("API Key 摘要失败") from None
        if not is_digest(digest):
            raise ApiKeyError("API Key 摘要失败")
        return digest

    def _audit(
        self,
        action: str,
        target_ref: str,
        actor: str,
        ip: str | None,
        now: str,
    ) -> None:
        repository.insert_audit(
            self._conn,
            actor=actor,
            action=action,
            target_ref=target_ref,
            ip=ip,
            created_at=now,
        )

    @staticmethod
    def _check_actor(actor: object) -> None:
        if not isinstance(actor, str) or actor not in AUDIT_ACTORS:
            raise ApiKeyValidationError("actor 只允许 admin/system")

    @staticmethod
    def _check_ip(ip: object) -> None:
        if ip is None:
            return
        if not isinstance(ip, str) or not ip or len(ip) > MAX_IP_LENGTH:
            raise ApiKeyValidationError("IP 长度非法")
        if any(ord(ch) < 32 or ord(ch) > 126 for ch in ip):
            raise ApiKeyValidationError("IP 含非法字符")
