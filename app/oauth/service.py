"""OAuth 安全骨架服务：创建会话、解析人工粘贴、一次性消费。

明确边界（Phase 3 skeleton only）：
* **不发起任何网络请求**，不兑换 token，不写账号/凭据；
* **不构建**未显式配置的授权端点/重定向地址；
* OAuth disabled 时 ``start``/``complete`` 直接返回固定 ``oauth_disabled``，
  且**不写数据库**；
* 只把 domain-separated hash 与 PKCE verifier 的 AEAD 密文交给 repository；
* 不记录 URL/state/verifier/code；视图 ``repr`` 隐藏授权 URL。
"""

from __future__ import annotations

import hmac
import itertools
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from app.config import OAuthSettings
from app.oauth import parser as pasted_parser
from app.oauth import pkce, repository
from app.oauth.models import (
    ADMIN_MISMATCH,
    ADMIN_SUBJECT_LABEL,
    CONSUMED_MODE_CALLBACK,
    INVALID_INPUT,
    OAuthCompletionView,
    OAuthDisabled,
    OAuthError,
    OAuthSessionConflict,
    OAuthSessionConsumed,
    OAuthSessionExpired,
    OAuthSessionLimited,
    OAuthSessionNotFound,
    OAuthStartView,
    OUTCOME_VALIDATED_NO_EXCHANGE,
    RECORD_TYPE,
    REDIRECT_MISMATCH,
    REDIRECT_URI_LABEL,
    SESSION_INVALID,
    STATE_LABEL,
    STATE_MISMATCH,
    STORE_ERROR,
    VERIFIER_FIELD,
    add_seconds,
    is_local_id,
    parse_utc,
    require_admin_subject,
    utc_now,
)
from app.security.aead import EncryptedField

__all__ = ["FieldCipherLike", "OAuthService", "build_authorization_url"]

_SAVEPOINT_SEQ = itertools.count(1)


class FieldCipherLike(Protocol):
    def encrypt(
        self,
        plaintext: str | bytes,
        *,
        field: str,
        record_type: str,
        record_id: str,
    ) -> EncryptedField: ...

    def sealed_digest(self, value: str, label: str) -> str: ...


def build_authorization_url(
    settings: OAuthSettings,
    *,
    state: str,
    code_challenge: str,
) -> str:
    """只用显式配置字段 + 生成值构建授权 URL（无任何猜测/默认端点）。"""
    if not settings.enabled or not settings.authorization_endpoint:
        raise OAuthDisabled()
    if not isinstance(state, str) or not state:
        raise OAuthError(INVALID_INPUT)
    if not isinstance(code_challenge, str) or not code_challenge:
        raise OAuthError(INVALID_INPUT)

    endpoint = urlsplit(settings.authorization_endpoint)
    query = parse_qsl(endpoint.query, keep_blank_values=True)
    query.extend(
        (
            ("response_type", "code"),
            ("client_id", settings.client_id or ""),
            ("redirect_uri", settings.redirect_uri or ""),
            ("state", state),
            ("code_challenge", code_challenge),
            ("code_challenge_method", pkce.CHALLENGE_METHOD),
        )
    )
    if settings.scope:
        query.append(("scope", settings.scope))
    return urlunsplit(
        (endpoint.scheme, endpoint.netloc, endpoint.path, urlencode(query, quote_via=quote), "")
    )


class OAuthService:
    """本地 OAuth 会话内核；可注入时钟/随机源以便 fake-data 单测。"""

    def __init__(
        self,
        conn: sqlite3.Connection,
        cipher: FieldCipherLike,
        settings: OAuthSettings,
        *,
        now: Callable[[], str] = utc_now,
        state_factory: Callable[[], str] = pkce.generate_state,
        verifier_factory: Callable[[], str] = pkce.generate_verifier,
        id_factory: Callable[[], str] = lambda: uuid.uuid4().hex,
    ) -> None:
        if conn is None:
            raise ValueError("conn 不能为空")
        if not all(
            hasattr(cipher, name) for name in ("encrypt", "sealed_digest")
        ):
            raise ValueError("cipher 不符合字段加密接口")
        if not isinstance(settings, OAuthSettings):
            raise ValueError("settings 必须是 OAuthSettings")
        self._conn = conn
        self._cipher = cipher
        self._settings = settings
        self._now = now
        self._state_factory = state_factory
        self._verifier_factory = verifier_factory
        self._id_factory = id_factory

    # ------------------------------------------------------------------ 事务
    @contextmanager
    def _transaction(self) -> Iterator[None]:
        if self._conn.in_transaction:
            name = f"oauth_service_sp_{next(_SAVEPOINT_SEQ)}"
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

    # ------------------------------------------------------------------ start
    def start(self, admin_subject: str) -> OAuthStartView:
        if not self._settings.enabled:
            raise OAuthDisabled()
        subject = require_admin_subject(admin_subject)
        now = self._now()
        expires_at = add_seconds(now, self._settings.session_ttl_seconds)
        admin_subject_hash = self._cipher.sealed_digest(subject, ADMIN_SUBJECT_LABEL)
        redirect_uri_hash = self._cipher.sealed_digest(
            self._settings.redirect_uri or "", REDIRECT_URI_LABEL
        )

        state = self._state_factory()
        verifier = self._verifier_factory()
        if not isinstance(state, str) or not state or len(state.encode("utf-8")) > 512:
            raise OAuthError(STORE_ERROR)
        if not pkce.is_valid_verifier(verifier):
            raise OAuthError(STORE_ERROR)
        session_id = self._id_factory()
        if not is_local_id(session_id):
            raise OAuthError(STORE_ERROR)

        state_hash = self._cipher.sealed_digest(state, STATE_LABEL)
        code_challenge = pkce.challenge_for(verifier)
        envelope = self._cipher.encrypt(
            verifier,
            field=VERIFIER_FIELD,
            record_type=RECORD_TYPE,
            record_id=session_id,
        )
        authorization_url = build_authorization_url(
            self._settings, state=state, code_challenge=code_challenge
        )

        # 先清理过期/已消费（独立于后续插入事务：即使达到上限，
        # 清理结果也不会被回滚）。随后在同一事务内计数并插入。
        try:
            repository.purge_sessions(self._conn, now=now)
        except sqlite3.Error:
            raise OAuthError(STORE_ERROR) from None

        try:
            with self._transaction():
                if (
                    repository.count_active_sessions(self._conn, now=now)
                    >= self._settings.max_sessions
                ):
                    raise OAuthSessionLimited()
                repository.insert_session(
                    self._conn,
                    session_id=session_id,
                    state_hash=state_hash,
                    admin_subject_hash=admin_subject_hash,
                    redirect_uri_hash=redirect_uri_hash,
                    verifier_key_version=envelope.key_version,
                    verifier_nonce=envelope.nonce,
                    verifier_ciphertext=envelope.ciphertext,
                    created_at=now,
                    expires_at=expires_at,
                )
        except OAuthError:
            raise
        except sqlite3.IntegrityError:
            raise OAuthSessionConflict() from None
        except sqlite3.Error:
            raise OAuthError(STORE_ERROR) from None

        return OAuthStartView(
            session_id=session_id,
            expires_at=expires_at,
            authorization_url=authorization_url,
        )

    # --------------------------------------------------------------- complete
    def complete(
        self,
        admin_subject: str,
        pasted_input: str,
        *,
        session_id: str | None = None,
    ) -> OAuthCompletionView:
        """校验人工粘贴内容并一次性消费会话。

        * 完整 callback：必须能匹配 state hash，``state_verified=True``；
        * raw code：必须显式提供当前管理员的 ``session_id``，
          ``state_verified=False``（**不得**声称已校验 state）；
        * 两种路径本阶段都**不兑换 token、不写账号**，成功码为
          ``validated_no_exchange``。
        """
        if not self._settings.enabled:
            raise OAuthDisabled()
        subject = require_admin_subject(admin_subject)
        parsed = pasted_parser.parse_pasted_input(
            pasted_input, self._settings.redirect_uri or ""
        )
        now = self._now()
        admin_subject_hash = self._cipher.sealed_digest(subject, ADMIN_SUBJECT_LABEL)
        redirect_uri_hash = self._cipher.sealed_digest(
            self._settings.redirect_uri or "", REDIRECT_URI_LABEL
        )

        try:
            with self._transaction():
                if parsed.kind == CONSUMED_MODE_CALLBACK:
                    expected_state_hash = self._cipher.sealed_digest(parsed.state or "", STATE_LABEL)
                    row = repository.get_by_state_hash(self._conn, expected_state_hash)
                    if row is None:
                        raise OAuthError(STATE_MISMATCH)
                    if not hmac.compare_digest(row.state_hash, expected_state_hash):
                        raise OAuthError(STATE_MISMATCH)
                    state_verified = True
                else:
                    if not isinstance(session_id, str) or not is_local_id(session_id):
                        raise OAuthSessionNotFound()
                    row = repository.get_by_id(self._conn, session_id)
                    if row is None:
                        raise OAuthSessionNotFound()
                    state_verified = False

                if not hmac.compare_digest(row.admin_subject_hash, admin_subject_hash):
                    raise OAuthError(ADMIN_MISMATCH)
                if not hmac.compare_digest(row.redirect_uri_hash, redirect_uri_hash):
                    raise OAuthError(REDIRECT_MISMATCH)
                if row.consumed_at is not None:
                    raise OAuthSessionConsumed()
                if parse_utc(row.expires_at) <= parse_utc(now):
                    raise OAuthSessionExpired()
                if (
                    row.verifier_key_version is None
                    or row.verifier_nonce is None
                    or row.verifier_ciphertext is None
                ):
                    raise OAuthError(SESSION_INVALID)

                claimed = repository.claim_session(
                    self._conn,
                    session_id=row.id,
                    admin_subject_hash=admin_subject_hash,
                    consumed_at=now,
                    consumed_mode=parsed.kind,
                    outcome_code=OUTCOME_VALIDATED_NO_EXCHANGE,
                )
                if claimed != 1:
                    # 并发竞争：条件更新只允许一个成功者。
                    raise OAuthSessionConsumed()
        except OAuthError:
            raise
        except sqlite3.IntegrityError:
            raise OAuthSessionConflict() from None
        except sqlite3.Error:
            raise OAuthError(STORE_ERROR) from None

        return OAuthCompletionView(
            session_id=row.id,
            consumed_mode=parsed.kind,
            outcome_code=OUTCOME_VALIDATED_NO_EXCHANGE,
            state_verified=state_verified,
            consumed_at=now,
        )

    # ------------------------------------------------------------- 维护/只读
    def purge_expired(self) -> int:
        """清理过期/已消费会话；不依赖 settings 是否 enabled。"""
        now = self._now()
        try:
            return repository.purge_sessions(self._conn, now=now)
        except sqlite3.Error:
            raise OAuthError(STORE_ERROR) from None

    def get_session(self, session_id: str) -> repository.OAuthSessionRow | None:
        """只读安全行（hash/密文，无明文）；禁用时也允许维护性读取。"""
        if not isinstance(session_id, str) or not is_local_id(session_id):
            return None
        try:
            return repository.get_by_id(self._conn, session_id)
        except sqlite3.Error:
            raise OAuthError(STORE_ERROR) from None
