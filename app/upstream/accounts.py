"""上游账号适配层：凭据解密、令牌刷新、额度获取与生成结果记录。

* 凭据只在内存中短暂存在（解密 → 构造上游请求），不写日志、不进异常消息；
* access token 临近过期时用 refresh token 主动换取新令牌
  （``POST https://auth.openai.com/oauth/token``），成功后用既有
  ``AccountService.update_credentials`` 加密回写；
* 额度经 ``GET /backend-api/me``、``/conversation/init`` 与账号检查接口读取，
  写入既有 ``quota_snapshot``（只保留额度/套餐/恢复时间，控制在 4 KiB 内）；
* 401/403 自动强制刷新一次；额度为 0 标记 ``quota_exhausted``；
  刷新失败标记 ``error``。所有状态迁移仍走既有白名单与审计。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from app.accounts.jwt import extract_jwt_client_id, extract_jwt_exp
from app.accounts.models import (
    AccountNotFound,
    AccountStatus,
    RefreshMetadata,
    SecretAccessError,
    ValidationError,
)
from app.accounts.repository import get_account, update_metadata
from app.accounts.service import AccountService, FieldCipherLike
from app.upstream.client import (
    DEFAULT_CLIENT_BUILD_NUMBER,
    DEFAULT_CLIENT_VERSION,
    ChatGPTClient,
)
from app.upstream.errors import UpstreamError, UpstreamInvalidAccount
from app.upstream.http import HttpSession

__all__ = [
    "OAUTH_CLIENT_ID",
    "OAUTH_TOKEN_URL",
    "Credentials",
    "PasswordCredentials",
    "UpstreamAccounts",
]

OAUTH_TOKEN_URL: Final = "https://auth.openai.com/oauth/token"
# ChatGPT Web 会话的 OAuth client；实际兑换优先使用 access token 自带的 client_id。
OAUTH_CLIENT_ID: Final = "app_EMoamEEZ73f0CkXaXp7hrann"
OAUTH_USER_AGENT: Final = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)

# 剩余有效期小于该值时主动刷新（避免生成过程中过期）。
_REFRESH_SKEW_SECONDS: Final = 15 * 60
# 额度缓存有效期：避免每次生成都打 3 个上游接口。
_QUOTA_FRESH_SECONDS: Final = 5 * 60
# quota_snapshot 上限 4 KiB；预留余量给 JSON 结构。
_QUOTA_SNAPSHOT_LIMIT: Final = 3800
_REFRESH_LOCKS_GUARD = threading.Lock()
_REFRESH_LOCKS: dict[str, threading.RLock] = {}


def _account_refresh_lock(account_id: str) -> threading.RLock:
    with _REFRESH_LOCKS_GUARD:
        return _REFRESH_LOCKS.setdefault(str(account_id), threading.RLock())


@dataclass(frozen=True, slots=True)
class Credentials:
    """一次生成使用的账号凭据（``repr`` 不含 token）。"""

    account_id: str
    access_token: str
    refresh_token: str = ""

    def __repr__(self) -> str:  # 不泄露 token
        return f"Credentials(account_id={self.account_id!r}, tokens=***)"


@dataclass(frozen=True, slots=True)
class PasswordCredentials:
    """已保存的密码登录凭据（``repr`` 不含邮箱/密码/TOTP）。"""

    account_id: str
    email: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    totp_secret: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        return f"PasswordCredentials(account_id={self.account_id!r}, secrets=***)"

    @property
    def complete(self) -> bool:
        """邮箱 + 密码齐备才能尝试密码登录（TOTP 可选）。"""
        return bool(self.email and self.password)


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _restore_at_iso(value: object) -> str | None:
    """把上游 ``reset_after`` 规范成 UTC ISO-8601；无法解析时返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    from datetime import datetime, timezone

    candidate = text.replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class UpstreamAccounts:
    """账号读取/刷新/额度；每次调用构造一次，连接由调用方关闭。"""

    def __init__(
        self,
        conn: Any,
        cipher: FieldCipherLike,
        *,
        proxy: str | None = None,
        impersonate: str = "chrome110",
        verify_tls: bool = True,
        client_version: str = DEFAULT_CLIENT_VERSION,
        client_build_number: str = DEFAULT_CLIENT_BUILD_NUMBER,
        oauth_client_id: str = OAUTH_CLIENT_ID,
    ) -> None:
        self._conn = conn
        self._cipher = cipher
        self._service = AccountService(conn, cipher)
        self._proxy = proxy or None
        self._impersonate = impersonate or "chrome110"
        self._verify_tls = bool(verify_tls)
        self._client_version = client_version or DEFAULT_CLIENT_VERSION
        self._client_build_number = client_build_number or DEFAULT_CLIENT_BUILD_NUMBER
        self._oauth_client_id = oauth_client_id or OAUTH_CLIENT_ID

    # ---------------------------------------------------------------- 候选
    def candidate_ids(
        self, *, plan_type: str | None = None, strategy: str = "round_robin"
    ) -> list[str]:
        """可参与调度的本地账号 ID（套餐匹配）。"""
        if strategy == "fill":
            rows = self._conn.execute(
                """
                SELECT id, plan_type FROM accounts
                WHERE disabled = 0 AND status = 'active'
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT id, plan_type FROM accounts
                WHERE disabled = 0 AND status IN ('active', 'quota_exhausted')
                ORDER BY COALESCE(last_refresh_at, '') ASC, id ASC
                """
            ).fetchall()
        wanted = str(plan_type or "").strip().lower()
        result: list[str] = []
        for row in rows:
            account_id = str(row[0])
            row_plan = str(row[1] or "").strip().lower()
            if wanted and row_plan and row_plan != wanted:
                continue
            result.append(account_id)
        return result

    def refresh_candidates(self, *, limit: int = 20) -> list[str]:
        """周期刷新候选：启用且 active/quota_exhausted/error，最久未刷新优先。"""
        rows = self._conn.execute(
            """
            SELECT id FROM accounts
            WHERE disabled = 0 AND status IN ('active', 'quota_exhausted', 'error')
            ORDER BY COALESCE(last_refresh_at, '') ASC, id ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        return [str(row[0]) for row in rows]

    def refresh_token_candidates(self, *, days: int = 3, limit: int = 3) -> list[str]:
        """长时间未活动的 refresh token 候选（只返回本地 ID）。"""
        from datetime import datetime, timedelta, timezone

        from app.accounts.repository import secret_fields

        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
        rows = self._conn.execute(
            """
            SELECT a.id, s.updated_at
            FROM accounts a
            LEFT JOIN account_secrets s
              ON s.account_id = a.id AND s.field = 'refresh_token'
            WHERE a.disabled = 0
              AND a.status IN ('active', 'quota_exhausted', 'error')
            ORDER BY COALESCE(s.updated_at, '') ASC, a.id ASC
            """
        ).fetchall()
        result: list[str] = []
        for row in rows:
            account_id = str(row[0])
            stamp = str(row[1] or "")
            if stamp:
                try:
                    moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
                        tzinfo=timezone.utc
                    )
                except ValueError:
                    moment = None
                if moment is not None and moment > cutoff:
                    continue
            try:
                if "refresh_token" not in secret_fields(self._conn, account_id):
                    continue
            except Exception:
                continue
            result.append(account_id)
            if len(result) >= max(1, int(limit)):
                break
        return result

    def plan_type_of(self, account_id: str) -> str:
        row = self._conn.execute(
            "SELECT plan_type FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        return str(row[0] or "") if row is not None else ""

    # ---------------------------------------------------------------- 凭据
    def credentials(self, account_id: str) -> Credentials:
        try:
            data = self._service.read_temporary_credentials(
                account_id, fields=("access_token", "refresh_token")
            )
        except AccountNotFound:
            raise UpstreamInvalidAccount() from None
        except SecretAccessError:
            raise UpstreamInvalidAccount() from None
        access_token = str(data.get("access_token") or "").strip()
        if not access_token:
            raise UpstreamInvalidAccount()
        return Credentials(
            account_id=account_id,
            access_token=access_token,
            refresh_token=str(data.get("refresh_token") or "").strip(),
        )

    def ensure_fresh(self, account_id: str) -> Credentials:
        with _account_refresh_lock(account_id):
            # Another worker may have completed refresh while we waited.
            creds = self.credentials(account_id)
            exp = extract_jwt_exp(creds.access_token)
            if exp and exp - int(time.time()) > _REFRESH_SKEW_SECONDS:
                return creds
            if not creds.refresh_token:
                return creds
            return self._refresh(account_id, creds)

    def password_credentials(self, account_id: str) -> PasswordCredentials:
        """读取已保存的邮箱/密码/TOTP（仅内存；缺字段时返回空值）。"""
        data = self._service.read_temporary_credentials(
            account_id, fields=("email", "password", "totp_secret")
        )
        totp_secret = str(data.get("totp_secret") or "").strip()
        return PasswordCredentials(
            account_id=account_id,
            email=str(data.get("email") or "").strip(),
            password=str(data.get("password") or ""),
            totp_secret=totp_secret or None,
        )

    def store_login_result(
        self, account_id: str, result: Mapping[str, Any]
    ) -> None:
        """密码登录成功后写入 token、恢复 active 并清零错误状态。"""
        access_token = str(result.get("access_token") or "").strip()
        if not access_token:
            raise UpstreamInvalidAccount()
        self._service.update_credentials(
            account_id,
            access_token=access_token,
            refresh_token=str(result.get("refresh_token") or "").strip() or None,
            id_token=str(result.get("id_token") or "").strip() or None,
            actor="system",
        )
        view = get_account(self._conn, account_id)
        if view is not None and view.status is AccountStatus.ERROR:
            self._service.set_status(account_id, AccountStatus.ACTIVE, actor="system")
        update_metadata(
            self._conn,
            account_id=account_id,
            updates={"last_error": None, "consecutive_failures": 0},
            updated_at=_now_iso(),
        )
        self._conn.commit()

    def relogin_candidates(self, *, limit: int = 3) -> list[str]:
        """自动重登候选：启用、auth 失败、已保存密码密文；最久未尝试优先。"""
        rows = self._conn.execute(
            """
            SELECT a.id
            FROM accounts a
            LEFT JOIN account_relogin_state s ON s.account_id = a.id
            WHERE a.disabled = 0
              AND a.last_error = 'upstream_auth_failed'
              AND EXISTS (
                  SELECT 1 FROM account_secrets p
                  WHERE p.account_id = a.id AND p.field = 'password'
              )
            ORDER BY COALESCE(s.last_attempt_at, '') ASC, a.id ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        return [str(row[0]) for row in rows]

    def login_options(self) -> dict[str, Any]:
        """密码登录用的代理/指纹/TLS 选项（与管理面配置一致）。"""
        return {
            "proxy": self._proxy,
            "impersonate": self._impersonate,
            "verify_tls": self._verify_tls,
        }

    def force_refresh(self, account_id: str) -> Credentials:
        with _account_refresh_lock(account_id):
            creds = self.credentials(account_id)
            if not creds.refresh_token:
                raise UpstreamInvalidAccount()
            return self._refresh(account_id, creds)

    def _refresh(self, account_id: str, creds: Credentials) -> Credentials:
        with _account_refresh_lock(account_id):
            return self._refresh_locked(account_id, creds)

    def _refresh_locked(self, account_id: str, creds: Credentials) -> Credentials:
        session = HttpSession(
            headers={
                "Accept": "application/json",
                "User-Agent": OAUTH_USER_AGENT,
            },
            proxy=self._proxy,
            impersonate=self._impersonate,
            verify=self._verify_tls,
        )
        try:
            client_id = (
                extract_jwt_client_id(creds.access_token) or self._oauth_client_id
            )
            response = session.post(
                OAUTH_TOKEN_URL,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data=urllib.parse.urlencode(
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": creds.refresh_token,
                        "client_id": client_id,
                    }
                ),
                timeout=60,
            )
        except RuntimeError:
            raise UpstreamError() from None
        finally:
            session.close()
        if not 200 <= response.status_code < 300:
            raise UpstreamInvalidAccount(status_code=response.status_code)
        try:
            payload = response.json()
        except Exception:
            raise UpstreamError() from None
        if not isinstance(payload, dict):
            raise UpstreamError()
        new_access = str(payload.get("access_token") or "").strip()
        if not new_access:
            raise UpstreamInvalidAccount()
        new_refresh = str(payload.get("refresh_token") or creds.refresh_token).strip()
        new_id = str(payload.get("id_token") or "").strip()
        try:
            self._service.update_credentials(
                account_id,
                access_token=new_access,
                refresh_token=new_refresh or None,
                id_token=new_id or None,
                actor="system",
            )
        except ValidationError:
            # 新 token 的 sub 与本地记录不一致：视为账号不可用，不覆盖已有密文。
            raise UpstreamInvalidAccount() from None
        return Credentials(
            account_id=account_id,
            access_token=new_access,
            refresh_token=new_refresh,
        )

    # ---------------------------------------------------------------- 额度
    def quota(self, account_id: str, *, max_age_seconds: int = _QUOTA_FRESH_SECONDS) -> dict[str, Any]:
        """读取额度：本地快照足够新时直接复用，否则向上游刷新一次。"""
        view = get_account(self._conn, account_id)
        if view is None:
            raise AccountNotFound("账号不存在")
        snapshot = view.quota_snapshot or {}
        fetched_at = str(snapshot.get("fetched_at") or "")
        if snapshot and fetched_at and max_age_seconds > 0:
            try:
                from datetime import datetime, timezone

                moment = datetime.strptime(fetched_at, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc
                )
                if (time.time() - moment.timestamp()) < max_age_seconds:
                    return dict(snapshot)
            except ValueError:
                pass
        return self.refresh_quota(account_id)

    def refresh_quota(self, account_id: str) -> dict[str, Any]:
        creds = self.ensure_fresh(account_id)
        client = self.client(creds.access_token, account_id=account_id)
        try:
            try:
                info = client.get_user_info()
            except UpstreamInvalidAccount:
                creds = self.force_refresh(account_id)
                client.close()
                client = self.client(creds.access_token, account_id=account_id)
                info = client.get_user_info()
        finally:
            client.close()
        return self._apply_quota(account_id, info)

    def _apply_quota(self, account_id: str, info: dict[str, Any]) -> dict[str, Any]:
        limits = info.get("limits_progress")
        compact_limits: list[dict[str, Any]] = []
        if isinstance(limits, list):
            for item in limits:
                if not isinstance(item, dict):
                    continue
                compact_limits.append(
                    {
                        "feature_name": str(item.get("feature_name") or ""),
                        "remaining": int(item.get("remaining") or 0)
                        if str(item.get("remaining") or "").lstrip("-").isdigit()
                        else 0,
                        "reset_after": str(item.get("reset_after") or ""),
                    }
                )
        snapshot: dict[str, Any] = {
            "quota": int(info.get("quota") or 0)
            if info.get("quota_known", True)
            else -1,
            "plan_type": str(info.get("plan_type") or ""),
            "restore_at": str(info.get("restore_at") or ""),
            "fetched_at": _now_iso(),
        }
        if compact_limits:
            candidate = dict(snapshot)
            candidate["limits_progress"] = compact_limits
            if len(json.dumps(candidate, ensure_ascii=False)) <= _QUOTA_SNAPSHOT_LIMIT:
                snapshot = candidate
        quota = int(snapshot.get("quota") or 0)
        plan_type = str(info.get("plan_type") or "").strip() or None
        restore_at = _restore_at_iso(snapshot.get("restore_at"))
        target_status: AccountStatus | None = None
        if quota > 0 or quota < 0:
            # 额度未知（-1）时不打击账号，交由上游请求决定。
            target_status = AccountStatus.ACTIVE
        else:
            target_status = AccountStatus.QUOTA_EXHAUSTED
        try:
            self._service.apply_refresh_metadata(
                account_id,
                RefreshMetadata(
                    quota_snapshot=snapshot,
                    quota_reset_at=restore_at,
                    plan_type=plan_type,
                    last_refresh_at=_now_iso(),
                ),
                actor="system",
            )
        except ValidationError:
            self._service.apply_refresh_metadata(
                account_id,
                RefreshMetadata(quota_snapshot={"quota": quota}, last_refresh_at=_now_iso()),
                actor="system",
            )
        view = get_account(self._conn, account_id)
        if view is not None and target_status is not None:
            if target_status is AccountStatus.ACTIVE:
                if view.status is AccountStatus.QUOTA_EXHAUSTED:
                    self._service.set_status(account_id, AccountStatus.ACTIVE, actor="system")
            elif view.status is AccountStatus.ACTIVE:
                self._service.set_status(account_id, target_status, actor="system")
        return snapshot

    # ---------------------------------------------------------------- 结果记录
    def record_success(self, account_id: str) -> None:
        try:
            self._service.record_generation_success(account_id)
        except Exception:
            pass

    def record_failure(
        self,
        account_id: str,
        *,
        quota_exhausted: bool = False,
        invalid: bool = False,
        error_code: str | None = None,
    ) -> None:
        try:
            self._service.record_generation_failure(
                account_id,
                mark_quota_exhausted=quota_exhausted,
                mark_error=invalid,
                error_code=error_code,
            )
        except Exception:
            pass

    # ---------------------------------------------------------------- 客户端
    def client(self, access_token: str, *, account_id: str | None = None) -> ChatGPTClient:
        return ChatGPTClient(
            access_token,
            proxy=self._proxy,
            impersonate=self._impersonate,
            client_version=self._client_version,
            client_build_number=self._client_build_number,
            verify_tls=self._verify_tls,
        )

