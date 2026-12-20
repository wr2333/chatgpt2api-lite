"""账号服务层：加密入库、查重、状态机、刷新元数据与审计。

边界（Phase 1）：
* **零网络**：不发起任何上游刷新/OAuth/HTTP 请求；
* 所有业务写由 ``BEGIN IMMEDIATE`` 显式包裹（元数据 + 密文 + 审计原子）；
  调用方已在事务内时改用唯一 ``SAVEPOINT``，保证嵌套/重入安全；
* JWT ``sub`` 只从 ``access_token`` 本地无验签解析，作为 best-effort 去重提示，
  绝不接受导入候选提供的 ``jwt_sub`` 字段；
* 凭据只经 ``FieldCipher`` 加密后交给 repository，审计只写固定动作名与本地 UUID；
* 不提供批量明文导出/Token 复制；``read_temporary_credentials`` 仅供未来
  上游适配层按单个本地账号读取，调用方必须立即使用且不得记录返回值。
"""

from __future__ import annotations

import itertools
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final, Protocol

from app.accounts import repository
from app.accounts.jwt import extract_jwt_sub
from app.accounts.models import (
    ACCOUNT_CREATE,
    ACCOUNT_CREDENTIALS_UPDATE,
    ACCOUNT_DELETE,
    ACCOUNT_LIST_PAGE_SIZE,
    ACCOUNT_REFRESH_APPLY,
    ACCOUNT_REFRESH_REQUEST,
    ACCOUNT_STATUS_CHANGE,
    AUDIT_ACTORS,
    EMAIL_DIGEST_LABEL,
    MAX_IP_LENGTH,
    MAX_JWT_SUB_LENGTH,
    MANUAL_REFRESH_NOT_IMPLEMENTED,
    SECRET_FIELDS,
    AccountCandidate,
    AccountError,
    AccountNotFound,
    AccountStatus,
    AccountView,
    AdminAccountListItem,
    AdminAccountPage,
    DuplicateAccount,
    ManualRefreshResult,
    RefreshMetadata,
    SecretAccessError,
    SourceType,
    ValidationError,
    canonical_quota_snapshot,
    can_transition,
    ensure_transition,
    mask_email,
    normalize_email,
    normalize_totp_secret,
    require_local_id,
    require_secret_text,
    utc_now,
    validate_error_code,
    validate_utc_timestamp,
)
from app.security.aead import AEADError, EncryptedField

__all__ = ["AccountService", "FieldCipherLike", "RECORD_TYPE"]

RECORD_TYPE = "account"

# 每次 SAVEPOINT 使用进程内唯一名字，避免嵌套/重入时覆盖外层保存点。
_SAVEPOINT_SEQ = itertools.count(1)

# 只有 accounts 去重列的唯一约束才能映射为 DuplicateAccount；
# 其它 UNIQUE/CHECK/FK/NOT NULL 一律安全失败，不伪装成重复。
_DUPLICATE_COLUMNS: dict[str, str] = {
    "accounts.account_id": "account_id",
    "accounts.jwt_sub": "jwt_sub",
    "accounts.email_hash": "email",
}

# 去重依据固定优先级（不得调整）；对外只回固定 basis。
_IDENTITY_BASIS: Final[tuple[str, ...]] = ("account_id", "jwt_sub", "email")
_LOOKUP_COLUMNS: Final[dict[str, str]] = {
    "account_id": "account_id",
    "jwt_sub": "jwt_sub",
    "email": "email_hash",
}


@dataclass(frozen=True, slots=True)
class _CandidateIdentity:
    """私有去重身份：只在本模块内部使用，``repr`` 不输出任何值。"""

    account_id: str | None = None
    jwt_sub: str | None = None
    email_hash: str | None = None

    def pairs(self) -> tuple[tuple[str, str], ...]:
        values = (
            ("account_id", self.account_id),
            ("jwt_sub", self.jwt_sub),
            ("email", self.email_hash),
        )
        return tuple((basis, value) for basis, value in values if value is not None)

    def __repr__(self) -> str:
        return "_CandidateIdentity(<hidden>)"


def _empty_seen() -> dict[str, set[str]]:
    return {basis: set() for basis in _IDENTITY_BASIS}


def _duplicate_reason(exc: sqlite3.IntegrityError) -> str | None:
    """从 SQLite 错误文本识别 accounts 去重列；不返回/记录任何值。"""
    message = str(exc)
    if "UNIQUE constraint failed" not in message:
        return None
    for column, reason in _DUPLICATE_COLUMNS.items():
        if column in message:
            return reason
    return None


class FieldCipherLike(Protocol):
    def encrypt(
        self,
        plaintext: str | bytes,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> EncryptedField: ...

    def decrypt_text(
        self,
        envelope: EncryptedField,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> str: ...

    def sealed_digest(self, value: str, label: str) -> str: ...


class AccountService:
    def __init__(self, conn: sqlite3.Connection, cipher: FieldCipherLike) -> None:
        if conn is None:
            raise ValueError("conn 不能为空")
        if not all(
            hasattr(cipher, name)
            for name in ("encrypt", "decrypt_text", "sealed_digest")
        ):
            raise ValueError("cipher 不符合字段加密接口")
        try:
            foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()
        except sqlite3.Error:
            raise AccountError("无法确认数据库外键约束状态") from None
        if foreign_keys is None or int(foreign_keys[0]) != 1:
            raise AccountError("数据库连接未启用外键约束（PRAGMA foreign_keys=ON）")
        self._conn = conn
        self._cipher = cipher

    # ------------------------------------------------------------------ 事务
    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """外层无事务时 ``BEGIN IMMEDIATE``；已有事务时用唯一 SAVEPOINT 嵌套。"""
        if self._conn.in_transaction:
            name = f"account_service_sp_{next(_SAVEPOINT_SEQ)}"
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

    # ------------------------------------------------------------ 创建/查重
    def create_account(
        self,
        candidate: AccountCandidate,
        *,
        actor: str = "admin",
        ip: str | None = None,
    ) -> AccountView:
        self._check_actor(actor)
        self._check_ip(ip)
        if not isinstance(candidate, AccountCandidate):
            raise ValidationError("candidate 必须是 AccountCandidate")

        local_id = self._new_local_id()
        # JWT sub 只从 access_token 本地无验签解析，绝不接受候选输入。
        jwt_sub = self._sub_from_token(candidate.access_token)
        email_hash = self._email_hash(candidate.email)
        quota_json = canonical_quota_snapshot(candidate.quota_snapshot)
        now = utc_now()
        try:
            with self._transaction():
                duplicate = repository.find_duplicate(
                    self._conn,
                    account_id=candidate.account_id,
                    jwt_sub=jwt_sub,
                    email_hash=email_hash,
                )
                if duplicate is not None:
                    raise DuplicateAccount(duplicate[1])
                repository.insert_account(
                    self._conn,
                    local_id=local_id,
                    source_type=candidate.source_type,
                    account_id=candidate.account_id,
                    jwt_sub=jwt_sub,
                    email_hash=email_hash,
                    email_hint=mask_email(candidate.email) if candidate.email else None,
                    plan_type=candidate.plan_type,
                    quota_snapshot_json=quota_json,
                    quota_reset_at=candidate.quota_reset_at,
                    disabled=candidate.disabled,
                    created_at=now,
                    updated_at=now,
                )
                self._write_secrets(candidate, local_id, now)
                self._audit(ACCOUNT_CREATE, local_id, actor, ip, now)
                view = repository.get_account(self._conn, local_id)
        except sqlite3.IntegrityError as exc:
            # 事务内已先查重；此路径只可能是并发竞争或数据库兜底约束。
            # 只有 accounts 去重列的唯一约束可识别为 DuplicateAccount，
            # 其余 CHECK/FK/NOT NULL/其它 UNIQUE 一律安全失败，消息不含任何值。
            reason = _duplicate_reason(exc)
            if reason is not None:
                raise DuplicateAccount(reason) from None
            raise AccountError("账号写入违反数据库约束") from None
        if view is None:  # pragma: no cover - 插入成功后不应发生
            raise AccountError("账号写入后读取失败")
        return view

    # ------------------------------------- 只读查重（供 imports 调用）
    def find_duplicate_basis(self, candidate: AccountCandidate) -> str | None:
        """只读单候选查重：返回固定 basis（account_id/jwt_sub/email）或 None。

        优先级固定为 account_id → （从 ``access_token`` 本地无验签解析的）
        jwt_sub → email HMAC；**绝不**返回数据库 ID、email 明文/hash 或 token。
        本方法只读，不写入/不审计。
        """
        identity = self._identity_of(self._require_candidate(candidate))
        return self._first_duplicate_basis(identity, _empty_seen(), {})

    def preview_duplicate_bases(
        self, candidates: Iterable[AccountCandidate]
    ) -> tuple[str | None, ...]:
        """只读批量查重（供预览）：逐个返回固定 basis 或 None。

        DB 重复与批内重复都按同一优先级 account_id → jwt_sub → email
        首次命中；批内按首次出现判断（已出现过的身份全部登记）。
        """
        items = self._candidate_tuple(candidates)
        identities = tuple(self._identity_of(item) for item in items)
        seen = _empty_seen()
        cache: dict[tuple[str, str], bool] = {}
        bases: list[str | None] = []
        for identity in identities:
            bases.append(self._first_duplicate_basis(identity, seen, cache))
            self._remember_identity(identity, seen)
        return tuple(bases)

    # ------------------------------------------------------------ 整批原子创建
    def create_accounts(
        self,
        candidates: Iterable[AccountCandidate],
        *,
        actor: str = "admin",
        ip: str | None = None,
    ) -> tuple[str, ...]:
        """整批原子创建：同一事务内先预检全部重复，再创建；失败全部回滚。

        * 外层 ``BEGIN IMMEDIATE``；若调用方已在事务内则退化为唯一 ``SAVEPOINT``；
        * 预检覆盖 DB 现有重复与**批内重复**（account_id → jwt_sub → email）；
        * 任一重复/约束/加密失败都整批回滚，绝不部分入库；
        * 不把 access token 作为任何持久/去重键；返回本地 ID（不含凭据）。
        """
        self._check_actor(actor)
        self._check_ip(ip)
        items = self._candidate_tuple(candidates)
        if not items:
            raise ValidationError("candidate 序列不能为空")
        local_ids = tuple(self._new_local_id() for _ in items)
        identities = tuple(self._identity_of(item) for item in items)
        quota_jsons = tuple(
            canonical_quota_snapshot(item.quota_snapshot) for item in items
        )
        now = utc_now()
        try:
            with self._transaction():
                # 第一遍：只读预检（DB + 批内），全部通过前不写任何行。
                seen = _empty_seen()
                cache: dict[tuple[str, str], bool] = {}
                for identity in identities:
                    basis = self._first_duplicate_basis(identity, seen, cache)
                    if basis is not None:
                        raise DuplicateAccount(basis)
                    self._remember_identity(identity, seen)
                # 第二遍：元数据 + 密文 + 审计（同一事务，任一失败全回滚）。
                for candidate, local_id, identity, quota_json in zip(
                    items, local_ids, identities, quota_jsons
                ):
                    repository.insert_account(
                        self._conn,
                        local_id=local_id,
                        source_type=candidate.source_type,
                        account_id=identity.account_id,
                        jwt_sub=identity.jwt_sub,
                        email_hash=identity.email_hash,
                        email_hint=mask_email(candidate.email) if candidate.email else None,
                        plan_type=candidate.plan_type,
                        quota_snapshot_json=quota_json,
                        quota_reset_at=candidate.quota_reset_at,
                        disabled=candidate.disabled,
                        created_at=now,
                        updated_at=now,
                    )
                    self._write_secrets(candidate, local_id, now)
                    self._audit(ACCOUNT_CREATE, local_id, actor, ip, now)
        except sqlite3.IntegrityError as exc:
            reason = _duplicate_reason(exc)
            if reason is not None:
                raise DuplicateAccount(reason) from None
            raise AccountError("账号批量写入违反数据库约束") from None
        return local_ids

    # ---------------------------------------------------------------- 读取
    def find_id_by_email(self, email: object) -> str | None:
        """按 email 查找本地 ID（只返回 ID，不返回其它列/明文）。"""
        digest = self._email_hash(normalize_email(email))
        if digest is None:
            return None
        return repository.find_by(self._conn, "email_hash", digest)

    def list_ids(self, *, limit: int | None = None, only_enabled: bool = False) -> tuple[str, ...]:
        """只读本地账号 ID 列表（批量刷新/导出）；不读凭据、不解密。"""
        return repository.list_account_ids(
            self._conn, limit=limit, only_enabled=only_enabled
        )

    def list_error_ids(self, *, limit: int | None = None) -> tuple[str, ...]:
        """只读错误/待手动 OAuth 账号 ID，供管理员批量刷新。"""
        return repository.list_error_ids(self._conn, limit=limit)

    def health_summary(self) -> dict[str, int]:
        return repository.health_summary(self._conn)

    def get_account(self, account_id: str) -> AccountView | None:
        return repository.get_account(self._conn, require_local_id(account_id))

    def get_account_summary(self, account_id: str) -> AdminAccountListItem | None:
        """只读安全单项视图（管理面删除确认页）；不解密、不读凭据。"""
        return repository.get_account_summary(
            self._conn, require_local_id(account_id)
        )

    def list_accounts(
        self,
        *,
        page: int = 1,
        status: AccountStatus | str | None = None,
        source_type: SourceType | str | None = None,
        query: str | None = None,
        sort: str | None = None,
    ) -> AdminAccountPage:
        """只读安全分页列表（管理面）：零解密、零凭据密文表读取、零写入/审计。

        * ``page`` 必须是正整数；固定页面大小 ``ACCOUNT_LIST_PAGE_SIZE``（25）；
        * 超出最大页（含空结果时的第 1 页之外）一律 :class:`ValidationError`，
          不会在 SQL 里出现负 ``OFFSET``／巨大页号；
        * 排序固定 ``created_at DESC, id DESC``，同时间戳也有稳定顺序。
        """
        page_number = self._require_page(page)
        status_filter = None if status is None else AccountStatus.parse(status)
        source_filter = None if source_type is None else SourceType.parse(source_type)
        total = repository.count_accounts(
            self._conn, status=status_filter, source_type=source_filter, query=query
        )
        total_pages = max(1, (total + ACCOUNT_LIST_PAGE_SIZE - 1) // ACCOUNT_LIST_PAGE_SIZE)
        if page_number > total_pages:
            raise ValidationError("页码超出范围")
        items = repository.list_accounts(
            self._conn,
            status=status_filter,
            source_type=source_filter,
            limit=ACCOUNT_LIST_PAGE_SIZE,
            offset=(page_number - 1) * ACCOUNT_LIST_PAGE_SIZE,
            query=query,
            sort=sort,
        )
        return AdminAccountPage(
            items=items,
            page=page_number,
            page_size=ACCOUNT_LIST_PAGE_SIZE,
            total=total,
        )

    def read_temporary_credentials(
        self, account_id: str, *, fields: Iterable[str] | None = None
    ) -> dict[str, str]:
        """按单个账号读取临时明文凭据（仅供未来上游适配层，不得记录）。"""
        local_id = require_local_id(account_id)
        selected = self._select_secret_fields(fields)
        if repository.get_account(self._conn, local_id) is None:
            raise AccountNotFound("账号不存在")
        result: dict[str, str] = {}
        for name in selected:
            try:
                envelope = repository.read_secret(self._conn, local_id, name)
            except AEADError:
                raise SecretAccessError("凭据读取失败") from None
            if envelope is None:
                continue
            try:
                result[name] = self._cipher.decrypt_text(
                    envelope,
                    field=name,
                    record_type=RECORD_TYPE,
                    record_id=local_id,
                )
            except AEADError:
                raise SecretAccessError("凭据解密失败") from None
        return result

    # ------------------------------------------------------------ 更新凭据
    def update_credentials(
        self,
        account_id: str,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        id_token: str | None = None,
        email: str | None = None,
        password: str | None = None,
        totp_secret: str | None = None,
        source_type: SourceType | None = None,
        actor: str = "admin",
        ip: str | None = None,
    ) -> AccountView:
        local_id = require_local_id(account_id)
        self._check_actor(actor)
        self._check_ip(ip)
        raw: dict[str, str | None] = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "id_token": id_token,
            "email": email,
            "password": password,
            "totp_secret": totp_secret,
        }
        if all(value is None for value in raw.values()):
            raise ValidationError("至少需要提供一个凭据字段")
        updates: dict[str, str | None] = {}
        for name, value in raw.items():
            if value is None:
                continue
            if name == "email":
                updates[name] = normalize_email(value)
            elif name == "totp_secret":
                # 空值等同未提供：不修改、不写入、不覆盖旧 secret。
                normalized = normalize_totp_secret(value)
                if normalized is not None:
                    updates[name] = normalized
            else:
                updates[name] = require_secret_text(value, name)
        if not updates:
            raise ValidationError("至少需要提供一个凭据字段")

        now = utc_now()
        try:
            with self._transaction():
                row = repository.get_account(self._conn, local_id)
                if row is None:
                    raise AccountNotFound("账号不存在")

                metadata: dict[str, object] = {}
                if source_type is not None:
                    metadata["source_type"] = SourceType.parse(source_type).value
                if "email" in updates:
                    assert updates["email"] is not None
                    new_hash = self._email_hash(updates["email"])
                    duplicate = repository.find_by(self._conn, "email_hash", new_hash)
                    if duplicate is not None and duplicate != local_id:
                        raise DuplicateAccount("email")
                    metadata["email_hash"] = new_hash
                    metadata["email_hint"] = mask_email(updates["email"])

                if "access_token" in updates:
                    assert updates["access_token"] is not None
                    sub = self._sub_from_token(updates["access_token"])
                    if sub is not None:
                        if row.jwt_sub is None:
                            duplicate = repository.find_by(self._conn, "jwt_sub", sub)
                            if duplicate is not None and duplicate != local_id:
                                raise DuplicateAccount("jwt_sub")
                            metadata["jwt_sub"] = sub
                        elif sub != row.jwt_sub:
                            raise ValidationError(
                                "access_token 的 sub 与账号已记录的 sub 不一致"
                            )

                for name in SECRET_FIELDS:
                    value = updates.get(name)
                    if value is None:
                        continue
                    envelope = self._cipher.encrypt(
                        value,
                        field=name,
                        record_type=RECORD_TYPE,
                        record_id=local_id,
                    )
                    repository.upsert_secret(
                        self._conn,
                        account_id=local_id,
                        field=name,
                        envelope=envelope,
                        updated_at=now,
                    )

                repository.update_metadata(
                    self._conn,
                    account_id=local_id,
                    updates=metadata,
                    updated_at=now,
                )
                self._audit(ACCOUNT_CREDENTIALS_UPDATE, local_id, actor, ip, now)
                view = repository.get_account(self._conn, local_id)
        except sqlite3.IntegrityError as exc:
            reason = _duplicate_reason(exc)
            if reason is not None:
                raise DuplicateAccount(reason) from None
            raise AccountError("凭据更新违反数据库约束") from None
        if view is None:  # pragma: no cover
            raise AccountError("凭据更新后读取失败")
        return view

    # ------------------------------------------------------------ 状态机
    def set_status(
        self,
        account_id: str,
        target: AccountStatus | str,
        *,
        actor: str = "admin",
        ip: str | None = None,
    ) -> AccountView:
        local_id = require_local_id(account_id)
        self._check_actor(actor)
        self._check_ip(ip)
        target_status = AccountStatus.parse(target)
        now = utc_now()
        with self._transaction():
            row = repository.get_account(self._conn, local_id)
            if row is None:
                raise AccountNotFound("账号不存在")
            if row.status is target_status:
                # 同态：完全不写 DB、不写审计
                return row
            ensure_transition(row.status, target_status)
            repository.update_status(
                self._conn,
                account_id=local_id,
                status=target_status,
                disabled=target_status is AccountStatus.DISABLED,
                updated_at=now,
            )
            self._audit(ACCOUNT_STATUS_CHANGE, local_id, actor, ip, now)
            view = repository.get_account(self._conn, local_id)
        if view is None:  # pragma: no cover
            raise AccountError("状态更新后读取失败")
        return view

    def enable(
        self, account_id: str, *, actor: str = "admin", ip: str | None = None
    ) -> AccountView:
        return self.set_status(account_id, AccountStatus.ACTIVE, actor=actor, ip=ip)

    def disable(
        self, account_id: str, *, actor: str = "admin", ip: str | None = None
    ) -> AccountView:
        return self.set_status(account_id, AccountStatus.DISABLED, actor=actor, ip=ip)

    # ------------------------------------------------------------ 刷新元数据
    def apply_refresh_metadata(
        self,
        account_id: str,
        metadata: RefreshMetadata,
        *,
        actor: str = "system",
        ip: str | None = None,
    ) -> AccountView:
        local_id = require_local_id(account_id)
        self._check_actor(actor)
        self._check_ip(ip)
        if not isinstance(metadata, RefreshMetadata):
            raise ValidationError("metadata 必须是 RefreshMetadata")
        provided = metadata.provided()
        updates: dict[str, object] = {}
        if "quota_snapshot" in provided:
            updates["quota_snapshot"] = canonical_quota_snapshot(
                provided["quota_snapshot"]
            )
        if "quota_reset_at" in provided:
            updates["quota_reset_at"] = validate_utc_timestamp(
                provided["quota_reset_at"], "quota_reset_at"
            )
        if "consecutive_failures" in provided:
            updates["consecutive_failures"] = provided["consecutive_failures"]
        if "last_refresh_at" in provided:
            updates["last_refresh_at"] = validate_utc_timestamp(
                provided["last_refresh_at"], "last_refresh_at"
            )
        if "plan_type" in provided:
            updates["plan_type"] = provided["plan_type"]

        now = utc_now()
        updates.setdefault("last_refresh_at", now)
        with self._transaction():
            if repository.get_account(self._conn, local_id) is None:
                raise AccountNotFound("账号不存在")
            repository.update_metadata(
                self._conn,
                account_id=local_id,
                updates=updates,
                updated_at=now,
            )
            self._audit(ACCOUNT_REFRESH_APPLY, local_id, actor, ip, now)
            view = repository.get_account(self._conn, local_id)
        if view is None:  # pragma: no cover
            raise AccountError("刷新元数据更新后读取失败")
        return view

    def backfill_email_hints(self) -> int:
        """为历史账号补写掩码邮箱；只处理 email_hint 为空的行，失败跳过。"""
        try:
            rows = self._conn.execute(
                "SELECT id FROM accounts WHERE email_hint IS NULL ORDER BY created_at"
            ).fetchall()
        except sqlite3.Error:
            return 0
        updated = 0
        for row in rows:
            local_id = str(row["id"])
            try:
                email = self.read_temporary_credentials(
                    local_id, fields=("email",)
                ).get("email", "")
                hint = mask_email(email) if email else None
                if not hint:
                    continue
                now = utc_now()
                with self._transaction():
                    repository.update_metadata(
                        self._conn,
                        account_id=local_id,
                        updates={"email_hint": hint},
                        updated_at=now,
                    )
                updated += 1
            except (AccountError, sqlite3.Error, ValueError):
                continue
        return updated

    # ------------------------------------------------------------ 手动刷新请求
    def request_manual_refresh(
        self, account_id: str, *, actor: str = "admin", ip: str | None = None
    ) -> ManualRefreshResult:
        """Phase 1：只追加审计并返回 not_implemented，**零网络调用**。"""
        local_id = require_local_id(account_id)
        self._check_actor(actor)
        self._check_ip(ip)
        now = utc_now()
        with self._transaction():
            if repository.get_account(self._conn, local_id) is None:
                raise AccountNotFound("账号不存在")
            self._audit(ACCOUNT_REFRESH_REQUEST, local_id, actor, ip, now)
        return ManualRefreshResult(
            account_id=local_id,
            status=MANUAL_REFRESH_NOT_IMPLEMENTED,
            requested_at=now,
        )

    # ------------------------------------------------------------ 生成结果记录
    def record_generation_success(self, account_id: str) -> AccountView | None:
        """生成成功后清零连续失败计数并累加成功数（不改状态、不写审计）。"""
        local_id = require_local_id(account_id)
        now = utc_now()
        with self._transaction():
            row = repository.get_account(self._conn, local_id)
            if row is None:
                return None
            repository.update_metadata(
                self._conn,
                account_id=local_id,
                updates={
                    "consecutive_failures": 0,
                    "success_count": row.success_count + 1,
                    "last_used_at": now,
                    "last_error": None,
                },
                updated_at=now,
            )
            return repository.get_account(self._conn, local_id)

    def record_generation_failure(
        self,
        account_id: str,
        *,
        mark_quota_exhausted: bool = False,
        mark_error: bool = False,
        error_code: str | None = None,
    ) -> AccountView | None:
        """生成失败：累加失败计数，并按需切到 ``quota_exhausted``/``error``。

        状态迁移仍走既有白名单；非法迁移保持原状态（不抛错、不写审计）。
        """
        local_id = require_local_id(account_id)
        now = utc_now()
        target: AccountStatus | None = None
        if mark_error:
            target = AccountStatus.ERROR
        elif mark_quota_exhausted:
            target = AccountStatus.QUOTA_EXHAUSTED
        with self._transaction():
            row = repository.get_account(self._conn, local_id)
            if row is None:
                return None
            failures = row.consecutive_failures + 1
            fixed_error = validate_error_code(error_code)
            if target is not None and target is not row.status and can_transition(row.status, target):
                repository.update_status(
                    self._conn,
                    account_id=local_id,
                    status=target,
                    disabled=target is AccountStatus.DISABLED,
                    updated_at=now,
                )
                self._audit(ACCOUNT_STATUS_CHANGE, local_id, "system", None, now)
            repository.update_metadata(
                self._conn,
                account_id=local_id,
                updates={
                    "consecutive_failures": failures,
                    "fail_count": row.fail_count + 1,
                    "last_used_at": now,
                    "last_error": fixed_error,
                },
                updated_at=now,
            )
            return repository.get_account(self._conn, local_id)

    # ------------------------------------------------------------ 删除
    def delete(
        self, account_id: str, *, actor: str = "admin", ip: str | None = None
    ) -> None:
        local_id = require_local_id(account_id)
        self._check_actor(actor)
        self._check_ip(ip)
        now = utc_now()
        with self._transaction():
            if repository.get_account(self._conn, local_id) is None:
                raise AccountNotFound("账号不存在")
            # 审计无外键，删除后仍保留 target_ref 痕迹
            self._audit(ACCOUNT_DELETE, local_id, actor, ip, now)
            repository.delete_account(self._conn, local_id)

    def delete_accounts(self, account_ids: Iterable[str], *, actor: str = "admin") -> int:
        ids = tuple(dict.fromkeys(require_local_id(item) for item in account_ids))
        self._check_actor(actor)
        now = utc_now()
        with self._transaction():
            existing = tuple(
                account_id for account_id in ids
                if repository.get_account(self._conn, account_id) is not None
            )
            for account_id in existing:
                self._audit(ACCOUNT_DELETE, account_id, actor, None, now)
            return repository.delete_accounts(self._conn, existing)

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _new_local_id() -> str:
        return uuid.uuid4().hex

    @staticmethod
    def _require_page(page: object) -> int:
        if type(page) is not int or page < 1:
            raise ValidationError("page 必须是正整数")
        return page

    @staticmethod
    def _require_candidate(candidate: object) -> AccountCandidate:
        if not isinstance(candidate, AccountCandidate):
            raise ValidationError("candidate 必须是 AccountCandidate")
        return candidate

    @classmethod
    def _candidate_tuple(
        cls, candidates: object
    ) -> tuple[AccountCandidate, ...]:
        if isinstance(candidates, (str, bytes, bytearray)) or not isinstance(
            candidates, Iterable
        ):
            raise ValidationError("candidates 必须是 AccountCandidate 序列")
        items = tuple(candidates)
        for item in items:
            cls._require_candidate(item)
        return items

    def _identity_of(self, candidate: AccountCandidate) -> _CandidateIdentity:
        """从候选计算去重身份：sub 只来自 access_token 本地解析。"""
        return _CandidateIdentity(
            account_id=candidate.account_id,
            jwt_sub=self._sub_from_token(candidate.access_token),
            email_hash=self._email_hash(candidate.email),
        )

    def _first_duplicate_basis(
        self,
        identity: _CandidateIdentity,
        seen: dict[str, set[str]],
        cache: dict[tuple[str, str], bool],
    ) -> str | None:
        """按固定优先级返回首次命中的 basis；DB 与批内都检查，只回固定码。"""
        for basis, value in identity.pairs():
            bucket = seen.get(basis)
            if bucket is not None and value in bucket:
                return basis
            key = (basis, value)
            existing = cache.get(key)
            if existing is None:
                existing = (
                    repository.find_by(self._conn, _LOOKUP_COLUMNS[basis], value)
                    is not None
                )
                cache[key] = existing
            if existing:
                return basis
        return None

    @staticmethod
    def _remember_identity(
        identity: _CandidateIdentity, seen: dict[str, set[str]]
    ) -> None:
        for basis, value in identity.pairs():
            seen[basis].add(value)

    @staticmethod
    def _sub_from_token(token: str) -> str | None:
        sub = extract_jwt_sub(token)
        if sub is None:
            return None
        if len(sub.encode("utf-8")) > MAX_JWT_SUB_LENGTH:
            # 无法作为去重键的异常 claim 直接降级为「无 sub」，不让导入失败
            return None
        return sub

    def _email_hash(self, email: str | None) -> str | None:
        if email is None:
            return None
        digest = self._cipher.sealed_digest(email, EMAIL_DIGEST_LABEL)
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
        ):
            raise SecretAccessError("email 摘要格式非法")
        return digest

    def _write_secrets(
        self, candidate: AccountCandidate, local_id: str, now: str
    ) -> None:
        for name in SECRET_FIELDS:
            value = getattr(candidate, name)
            if value is None:
                continue
            envelope = self._cipher.encrypt(
                value,
                field=name,
                record_type=RECORD_TYPE,
                record_id=local_id,
            )
            repository.upsert_secret(
                self._conn,
                account_id=local_id,
                field=name,
                envelope=envelope,
                updated_at=now,
            )

    @staticmethod
    def _select_secret_fields(fields: Iterable[str] | None) -> tuple[str, ...]:
        if fields is None:
            return SECRET_FIELDS
        if isinstance(fields, str):
            raise ValidationError("fields 必须是字段序列，不是单个字符串")
        selected = tuple(fields)
        if not selected:
            raise ValidationError("fields 不能为空")
        for name in selected:
            if name not in SECRET_FIELDS:
                raise ValidationError("字段不在凭据白名单")
        return selected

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
            raise ValidationError("actor 只允许 admin/system")

    @staticmethod
    def _check_ip(ip: object) -> None:
        if ip is None:
            return
        if not isinstance(ip, str) or not ip or len(ip) > MAX_IP_LENGTH:
            raise ValidationError("IP 长度非法")
        if any(ord(ch) < 32 or ord(ch) > 126 for ch in ip):
            raise ValidationError("IP 含非法字符")
