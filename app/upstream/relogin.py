"""密码 + TOTP 手动/自动重登（冷却与每日上限持久化在 ``account_relogin_state``）。

* 凭据（邮箱/密码/TOTP）只从加密的 ``account_secrets`` 读出并在内存中使用，
  不写日志、不进异常消息、不进入任何返回值；
* 失败只记录固定错误码（``upstream_auth_failed`` 等），不删除账号、不改密文；
* 自动重登遵守冷却（30 分钟）与每日上限（24 小时 3 次）；手动按钮只记录
  状态、不受冷却限制；
* ``attempt_relogin`` 使用调用方已打开的连接；``relogin_account`` 自行打开/
  关闭连接，供管理面按钮使用。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.accounts.models import (
    AccountError,
    AccountNotFound,
    SecretAccessError,
    ValidationError,
    require_local_id,
)
from app.config import Paths, Settings
from app.db import connect
from app.upstream.accounts import UpstreamAccounts
from app.upstream.password_login import PasswordLoginError, login_with_password
from app.upstream.runtime import open_accounts

__all__ = [
    "AUTOMATIC_LIMIT",
    "COOLDOWN_SECONDS",
    "DAILY_LIMIT",
    "WINDOW_SECONDS",
    "ReloginError",
    "attempt_relogin",
    "automatic_targets",
    "relogin_account",
]

# 冷却：同一账号两次自动尝试之间至少 30 分钟。
COOLDOWN_SECONDS = 30 * 60
# 每日（滑动 24 小时）自动尝试上限 3 次；成功后清零。
WINDOW_SECONDS = 24 * 60 * 60
DAILY_LIMIT = 3
# 单轮自动重登最多处理的账号数（避免阻塞维护线程）。
AUTOMATIC_LIMIT = 3

AUTH_FAILED = "upstream_auth_failed"
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
# 这些登录失败码按「认证失败」处理（切换 error + last_error）。
_AUTH_FAILURE_CODES = frozenset(
    {"invalid_password", "invalid_totp", "need_verification_code", "login_failed"}
)
# 这些失败码按「临时失败」处理（只记录 last_error，不改状态）。
_TRANSIENT_CODES = frozenset({"rate_limited", "network_error", "unsupported_region"})
_PASSTHROUGH_CODES = _AUTH_FAILURE_CODES | _TRANSIENT_CODES


class ReloginError(RuntimeError):
    """固定 code 的重登失败（不携带邮箱/密码/TOTP/上游原文）。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def __repr__(self) -> str:
        return f"ReloginError(code={self.code!r})"


def _moment(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def _format(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_TS_FORMAT)


def _parse(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, _TS_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _state(conn: Any, account_id: str) -> tuple[int, datetime | None, datetime | None]:
    row = conn.execute(
        "SELECT attempts, window_started_at, last_attempt_at "
        "FROM account_relogin_state WHERE account_id = ?",
        (account_id,),
    ).fetchone()
    if row is None:
        return 0, None, None
    return int(row[0] or 0), _parse(row[1]), _parse(row[2])


def cooling_down(conn: Any, account_id: str, *, now: datetime | None = None) -> bool:
    """距上次尝试不足冷却窗口。"""
    _, _, last = _state(conn, account_id)
    if last is None:
        return False
    return (_moment(now) - last).total_seconds() < COOLDOWN_SECONDS


def daily_exhausted(conn: Any, account_id: str, *, now: datetime | None = None) -> bool:
    """当前 24 小时窗口内的尝试次数已达上限。"""
    attempts, started, _ = _state(conn, account_id)
    if started is None:
        return False
    if (_moment(now) - started).total_seconds() >= WINDOW_SECONDS:
        return False
    return attempts >= DAILY_LIMIT


def record_attempt(conn: Any, account_id: str, *, now: datetime | None = None) -> None:
    """记录一次尝试：窗口过期则重置计数，否则累加。"""
    moment = _moment(now)
    attempts, started, _ = _state(conn, account_id)
    if started is None or (moment - started).total_seconds() >= WINDOW_SECONDS:
        attempts, started = 1, moment
    else:
        attempts += 1
    conn.execute(
        "INSERT INTO account_relogin_state "
        "(account_id, attempts, window_started_at, last_attempt_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(account_id) DO UPDATE SET "
        "attempts = excluded.attempts, "
        "window_started_at = excluded.window_started_at, "
        "last_attempt_at = excluded.last_attempt_at",
        (account_id, attempts, _format(started), _format(moment)),
    )
    conn.commit()


def clear_state(conn: Any, account_id: str) -> None:
    """成功后清零冷却/计数。"""
    conn.execute(
        "DELETE FROM account_relogin_state WHERE account_id = ?", (account_id,)
    )
    conn.commit()


def automatic_targets(
    conn: Any,
    accounts: UpstreamAccounts,
    *,
    limit: int = AUTOMATIC_LIMIT,
    now: datetime | None = None,
) -> list[str]:
    """本轮可自动重登的账号（已排除冷却中与超每日上限的账号）。"""
    wanted = max(1, int(limit))
    result: list[str] = []
    for account_id in accounts.relogin_candidates(limit=wanted * 4):
        try:
            if cooling_down(conn, account_id, now=now):
                continue
            if daily_exhausted(conn, account_id, now=now):
                continue
        except Exception:
            continue
        result.append(account_id)
        if len(result) >= wanted:
            break
    return result


def _record_failure(accounts: UpstreamAccounts, account_id: str, code: str) -> None:
    try:
        if code in _AUTH_FAILURE_CODES:
            accounts.record_failure(account_id, invalid=True, error_code=AUTH_FAILED)
        else:
            accounts.record_failure(account_id, error_code=code)
    except Exception:
        pass


def attempt_relogin(
    conn: Any,
    accounts: UpstreamAccounts,
    account_id: str,
    *,
    automatic: bool,
    now: datetime | None = None,
) -> None:
    """用已保存凭据重登一次；失败抛 :class:`ReloginError`（固定 code）。"""
    try:
        local_id = require_local_id(account_id)
    except ValidationError:
        raise ReloginError("account_not_found") from None
    try:
        stored = accounts.password_credentials(local_id)
    except AccountNotFound:
        raise ReloginError("account_not_found") from None
    except (SecretAccessError, AccountError):
        raise ReloginError("no_credentials") from None
    if not stored.complete:
        raise ReloginError("no_credentials")
    if automatic:
        if cooling_down(conn, local_id, now=now):
            raise ReloginError("relogin_cooldown")
        if daily_exhausted(conn, local_id, now=now):
            raise ReloginError("relogin_limit")
    record_attempt(conn, local_id, now=now)
    try:
        result = login_with_password(
            stored.email,
            stored.password,
            totp_secret=stored.totp_secret,
            **accounts.login_options(),
        )
    except PasswordLoginError as exc:
        code = exc.code if exc.code in _PASSTHROUGH_CODES else "login_failed"
        _record_failure(accounts, local_id, code)
        raise ReloginError(code) from None
    except Exception:
        _record_failure(accounts, local_id, "network_error")
        raise ReloginError("login_failed") from None
    accounts.store_login_result(local_id, result)
    try:
        accounts.quota(local_id, max_age_seconds=0)
    except Exception:
        pass
    clear_state(conn, local_id)


def relogin_account(
    paths: Paths,
    settings: Settings,
    account_id: str,
    *,
    automatic: bool = False,
    now: datetime | None = None,
) -> None:
    """独立连接版本（管理面按钮/维护线程共用同一套冷却与状态记录）。"""
    conn = connect(paths.db_path)
    try:
        accounts = open_accounts(conn, paths, settings)
        attempt_relogin(conn, accounts, account_id, automatic=automatic, now=now)
    finally:
        conn.close()
