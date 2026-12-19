"""单管理员认证/会话/改密服务（纯 sqlite，无 HTTP/网络/日志）。

安全语义：
* 登录成功才创建会话；raw session token 安全随机，库中只存
  ``sealed_digest(token, "admin.session")``；
* CSRF 由服务端密钥派生（``admin.csrf`` 标签），只在内存返回/比对，不入库；
  授权必须走公共入口 :meth:`AdminService.authenticate_csrf`（单事务：先验证
  有效会话，再恒时校验派生值；CSRF 匹配成功才 touch/滑动），不得单独依赖
  ``verify_csrf``；
* 闲置与绝对有效期均为 30 天；验证时拒绝并删除过期会话；
* 用户名 + 密码登录；任何失败统一 :class:`AdminAuthenticationError`；
* 改密：已认证会话 + 当前密码 + 合规新密码；更新 verifier、清除
  ``must_change``、删除全部会话，成功后安全删除初始密码文件；
* 顶层写事务 ``BEGIN IMMEDIATE``，嵌套调用使用唯一 ``SAVEPOINT``；
* 异常只映射为固定安全消息，不转发 SQLite 文本或任何凭据值。
"""

from __future__ import annotations

import hmac
import secrets
import sqlite3
import uuid
from pathlib import Path
from typing import Callable, Protocol

from app.admin import initial as initial_files
from app.admin import repository
from app.admin.models import (
    ADMIN_CSRF_LABEL,
    ADMIN_PRELOGIN_CSRF_LABEL,
    ADMIN_SESSION_DIGEST_LABEL,
    MAX_PASSWORD_BYTES,
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_FAILED_ATTEMPTS,
    SESSION_ABSOLUTE_TTL_SECONDS,
    SESSION_IDLE_TTL_SECONDS,
    SESSION_TOKEN_BYTES,
    AdminAuthenticationError,
    AdminError,
    AdminInitialFileError,
    AdminInitializationError,
    AdminPasswordPolicyError,
    AdminSessionInvalid,
    AdminUsernamePolicyError,
    LoginResult,
    SessionAuth,
    add_seconds,
    is_digest,
    min_utc,
    parse_utc,
    require_password,
    require_session_token,
    require_username,
    utc_now,
)
from app.admin.passwords import PasswordHasher

__all__ = ["AdminService", "DigestCipherLike"]


class DigestCipherLike(Protocol):
    """结构类型（运行时只检查 ``sealed_digest``）。"""

    def sealed_digest(self, value: str, label: str) -> str: ...


class AdminService:
    def __init__(
        self,
        conn: sqlite3.Connection,
        cipher: DigestCipherLike,
        *,
        hasher: PasswordHasher | None = None,
        initial_password_path: str | Path | None = None,
        now: Callable[[], str] | None = None,
        allow_non_posix: bool = False,
        uid: int | None = None,
    ) -> None:
        if conn is None:
            raise ValueError("conn 不能为空")
        if not hasattr(cipher, "sealed_digest"):
            raise ValueError("cipher 必须提供 sealed_digest")
        try:
            foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()
        except sqlite3.Error:
            raise AdminError("无法确认数据库外键约束状态") from None
        if foreign_keys is None or int(foreign_keys[0]) != 1:
            raise AdminError("数据库连接未启用外键约束（PRAGMA foreign_keys=ON）")
        self._conn = conn
        self._cipher = cipher
        self._hasher = hasher if hasher is not None else PasswordHasher()
        self._initial_password_path = (
            Path(initial_password_path) if initial_password_path is not None else None
        )
        self._now = now if now is not None else utc_now
        self._allow_non_posix = allow_non_posix
        self._uid = uid

    # ------------------------------------------------------------------ 登录
    def login(self, username: object, password: object) -> LoginResult:
        moment = self._now()
        text_username = self._login_username(username)
        text_password = self._login_text(password)
        failure = False
        result: LoginResult | None = None
        try:
            with repository.transaction(self._conn):
                # 登录前清理过期/闲置会话。
                repository.purge_expired_sessions(self._conn, now=moment)
                credentials = repository.get_credentials(self._conn)
                if credentials is None:
                    failure = True
                else:
                    locked = (
                        credentials.locked_until is not None
                        and parse_utc(credentials.locked_until) > parse_utc(moment)
                    )
                    username_ok = (
                        text_username is not None
                        and hmac.compare_digest(credentials.username, text_username)
                    )
                    # 即使用户名错误或锁定也运行 PBKDF2，统一认证耗时。
                    password_ok = self._hasher.verify(
                        text_password if text_password is not None else "",
                        credentials.password_verifier,
                    ) and text_password is not None
                    if locked:
                        failure = True
                    elif not (username_ok and password_ok):
                        failure = True
                        new_attempts = credentials.failed_attempts + 1
                        locked_until = (
                            add_seconds(LOGIN_LOCKOUT_SECONDS, base=moment)
                            if new_attempts >= LOGIN_MAX_FAILED_ATTEMPTS
                            else None
                        )
                        repository.record_login_failure(
                            self._conn,
                            failed_attempts=new_attempts,
                            locked_until=locked_until,
                            updated_at=moment,
                        )
                    else:
                        repository.reset_login_failures(
                            self._conn, updated_at=moment
                        )
                        result = self._create_session(
                            must_change=credentials.must_change, moment=moment
                        )
        except AdminError:
            raise
        except (sqlite3.Error, ValueError):
            raise AdminError("管理员登录失败") from None
        if failure or result is None:
            raise AdminAuthenticationError()
        return result

    @staticmethod
    def _login_username(username: object) -> str | None:
        try:
            return require_username(username)
        except AdminUsernamePolicyError:
            return None

    @staticmethod
    def _login_text(password: object) -> str | None:
        """登录/当前密码只校验形态；长度策略只约束设置新密码。"""
        if not isinstance(password, str) or not password:
            return None
        if any(ord(char) < 32 or ord(char) == 127 for char in password):
            return None
        try:
            if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
                return None
        except UnicodeEncodeError:
            return None
        return password

    def _create_session(self, *, must_change: bool, moment: str) -> LoginResult:
        raw_token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
        token_hash = self._digest(raw_token, ADMIN_SESSION_DIGEST_LABEL)
        session_id = uuid.uuid4().hex
        absolute_expires_at = add_seconds(
            SESSION_ABSOLUTE_TTL_SECONDS, base=moment
        )
        idle_expires_at = min_utc(
            add_seconds(SESSION_IDLE_TTL_SECONDS, base=moment),
            absolute_expires_at,
        )
        repository.insert_session(
            self._conn,
            session_id=session_id,
            token_hash=token_hash,
            created_at=moment,
            last_seen_at=moment,
            idle_expires_at=idle_expires_at,
            absolute_expires_at=absolute_expires_at,
        )
        return LoginResult(
            session_id=session_id,
            session_token=raw_token,
            csrf_token=self._digest(raw_token, ADMIN_CSRF_LABEL),
            must_change=must_change,
        )

    # ------------------------------------------------------------------ 会话
    def authenticate(self, session_token: object) -> SessionAuth:
        """验证并滑动会话；过期会话删除后固定拒绝。"""
        raw_token = require_session_token(session_token)
        moment = self._now()
        session: repository.StoredAdminSession | None = None
        must_change = True
        csrf_token = ""
        username = ""
        try:
            with repository.transaction(self._conn):
                session = self._session_in_transaction(raw_token, moment)
                if session is not None:
                    idle_expires_at = min_utc(
                        add_seconds(SESSION_IDLE_TTL_SECONDS, base=moment),
                        session.absolute_expires_at,
                    )
                    touched = repository.touch_session(
                        self._conn,
                        session_id=session.id,
                        last_seen_at=moment,
                        idle_expires_at=idle_expires_at,
                        absolute_expires_at=session.absolute_expires_at,
                    )
                    if not touched:  # pragma: no cover - 条件写矛盾
                        session = None
                    else:
                        credentials = repository.get_credentials(self._conn)
                        must_change = (
                            True if credentials is None else credentials.must_change
                        )
                        username = "" if credentials is None else credentials.username
                        csrf_token = self._digest(raw_token, ADMIN_CSRF_LABEL)
        except AdminError:
            raise
        except (sqlite3.Error, ValueError):
            raise AdminError("管理员会话校验失败") from None
        if session is None:
            raise AdminSessionInvalid()
        return SessionAuth(
            session_id=session.id,
            csrf_token=csrf_token,
            must_change=must_change,
            username=username,
        )

    def logout(self, session_token: object) -> bool:
        """删除当前会话；未知/格式非法 token 幂等返回 False。"""
        try:
            raw_token = require_session_token(session_token)
        except AdminSessionInvalid:
            return False
        token_hash = self._digest(raw_token, ADMIN_SESSION_DIGEST_LABEL)
        try:
            with repository.transaction(self._conn):
                return repository.delete_session_by_token_hash(
                    self._conn, token_hash
                )
        except sqlite3.Error:
            raise AdminError("管理员登出失败") from None

    def authenticate_csrf(
        self, session_token: object, supplied_csrf: object
    ) -> SessionAuth:
        """公共授权入口：单事务内先验证有效会话，再恒时校验派生 CSRF。

        只有两者都成功后才会 touch/滑动 ``last_seen``/``idle``（续期钳制在
        绝对过期上限内）；CSRF 不匹配或形状非法时**不写会话行**，因此无效
        请求无法延长会话寿命。会话无效/过期/登出/改密后一律抛固定
        :class:`AdminAuthenticationError`，不泄露具体失败原因。
        """
        try:
            raw_token = require_session_token(session_token)
        except AdminSessionInvalid:
            raise AdminAuthenticationError() from None
        csrf_ok = is_digest(supplied_csrf)
        supplied = str(supplied_csrf) if csrf_ok else ""
        moment = self._now()
        session: repository.StoredAdminSession | None = None
        csrf_token = ""
        must_change = True
        username = ""
        try:
            with repository.transaction(self._conn):
                # 先验证会话有效（过期即删除），但此阶段绝不 touch/滑动。
                session = self._session_in_transaction(raw_token, moment)
                if session is not None and csrf_ok:
                    csrf_token = self._digest(raw_token, ADMIN_CSRF_LABEL)
                    if not hmac.compare_digest(csrf_token, supplied):
                        session = None
                        csrf_token = ""
                    else:
                        idle_expires_at = min_utc(
                            add_seconds(SESSION_IDLE_TTL_SECONDS, base=moment),
                            session.absolute_expires_at,
                        )
                        touched = repository.touch_session(
                            self._conn,
                            session_id=session.id,
                            last_seen_at=moment,
                            idle_expires_at=idle_expires_at,
                            absolute_expires_at=session.absolute_expires_at,
                        )
                        if not touched:  # pragma: no cover - 条件写矛盾
                            session = None
                            csrf_token = ""
                        else:
                            credentials = repository.get_credentials(self._conn)
                            must_change = (
                                True if credentials is None else credentials.must_change
                            )
                            username = (
                                "" if credentials is None else credentials.username
                            )
        except AdminError:
            raise
        except (sqlite3.Error, ValueError):
            raise AdminError("管理员会话校验失败") from None
        if session is None or not csrf_ok:
            raise AdminAuthenticationError()
        return SessionAuth(
            session_id=session.id,
            csrf_token=csrf_token,
            must_change=must_change,
            username=username,
        )

    def verify_csrf(self, session_token: object, csrf_token: object) -> bool:
        """恒时比对内存中派生的 CSRF；不读库、不写库。

        **禁止单独作为授权依据**：本方法不验证会话是否仍然有效。
        路由/业务授权请使用 :meth:`authenticate_csrf`。
        """
        if not is_digest(csrf_token):
            return False
        try:
            raw_token = require_session_token(session_token)
        except AdminSessionInvalid:
            return False
        expected = self._digest(raw_token, ADMIN_CSRF_LABEL)
        return hmac.compare_digest(expected, str(csrf_token))

    # -------------------------------------------------------------- 预登录 CSRF
    def prelogin_csrf(self, seed: object) -> str:
        """由预登录种子的随机值派生隐藏表单 token（不读库）。"""
        raw_seed = require_session_token(seed)
        return self._digest(raw_seed, ADMIN_PRELOGIN_CSRF_LABEL)

    def verify_prelogin_csrf(self, seed: object, csrf_token: object) -> bool:
        """恒时校验预登录 CSRF；形状非法/seed 非法只返回 False。"""
        if not is_digest(csrf_token):
            return False
        try:
            derived = self.prelogin_csrf(seed)
        except AdminSessionInvalid:
            return False
        return hmac.compare_digest(derived, str(csrf_token))

    def _session_in_transaction(
        self, raw_token: str, moment: str
    ) -> repository.StoredAdminSession | None:
        token_hash = self._digest(raw_token, ADMIN_SESSION_DIGEST_LABEL)
        stored = repository.find_session_by_token_hash(self._conn, token_hash)
        if stored is None:
            return None
        if not hmac.compare_digest(stored.token_hash, token_hash):
            return None
        if moment >= stored.absolute_expires_at or moment >= stored.idle_expires_at:
            repository.delete_session(self._conn, stored.id)
            return None
        return stored

    def purge_expired_sessions(self) -> int:
        """删除全部过期会话（bootstrap/登录前使用，也可供后台调用）。"""
        try:
            with repository.transaction(self._conn):
                return repository.purge_expired_sessions(
                    self._conn, now=self._now()
                )
        except sqlite3.Error:
            raise AdminError("管理员会话清理失败") from None

    # ------------------------------------------------------------------ 改密
    def change_password(
        self,
        session_token: object,
        current_password: object,
        new_username: object,
        new_password: object,
    ) -> None:
        """改用户名/密码：更新凭据、清除 must_change、删除会话、清理初始文件。"""
        new_username_text = require_username(new_username)
        new_text = require_password(new_password)
        current_text = self._login_text(current_password)
        if current_text is None:
            raise AdminAuthenticationError()

        raw_token = require_session_token(session_token)
        moment = self._now()
        nested = self._conn.in_transaction
        session: repository.StoredAdminSession | None = None
        wrong_password = False
        try:
            with repository.transaction(self._conn):
                session = self._session_in_transaction(raw_token, moment)
                if session is not None:
                    credentials = repository.get_credentials(self._conn)
                    if credentials is None or not self._hasher.verify(
                        current_text, credentials.password_verifier
                    ):
                        wrong_password = True
                    else:
                        verifier = self._hasher.hash(new_text)
                        updated = repository.update_credentials(
                            self._conn,
                            username=new_username_text,
                            password_verifier=verifier,
                            updated_at=moment,
                        )
                        if not updated:  # pragma: no cover - 单行表约束
                            raise AdminError("管理员改密失败")
                        repository.delete_all_sessions(self._conn)
        except AdminError:
            raise
        except (sqlite3.Error, ValueError):
            raise AdminError("管理员改密失败") from None
        if session is None:
            raise AdminSessionInvalid()
        if wrong_password:
            raise AdminAuthenticationError()

        # 嵌套在外层事务内时无法确认外层最终是否提交：文件删除延后到
        # 下一次 bootstrap（看到 must_change=0 后安全清理），避免回滚后
        # 数据库仍要求初始密码但文件已被删除。
        if not nested:
            self._delete_initial_file()

    def _delete_initial_file(self) -> None:
        if self._initial_password_path is None:
            return
        try:
            initial_files.delete_initial_password_file(
                self._initial_password_path,
                allow_non_posix=self._allow_non_posix,
                uid=self._uid,
            )
        except AdminInitializationError:
            # 密码已更新且会话已清除；固定安全错误，路径/原因不外泄。
            # 下次 bootstrap 看到 must_change=0 会再次安全清理遗留文件。
            raise AdminInitialFileError("初始密码文件清理失败") from None

    # ------------------------------------------------------------------ 内部
    def _digest(self, value: str, label: str) -> str:
        try:
            digest = self._cipher.sealed_digest(value, label)
        except Exception:
            raise AdminError("管理员会话摘要失败") from None
        if not is_digest(digest):
            raise AdminError("管理员会话摘要失败")
        return digest
