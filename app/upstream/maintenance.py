"""账号维护：批量刷新任务与周期后台刷新（额度、令牌、错误恢复）。

* 批量刷新在独立线程内串行执行，进程内单实例；进度只保留计数，不含凭据；
* 周期刷新按 ``last_refresh_at`` 最旧优先，单轮最多 ``refresh_account_batch`` 个；
* 刷新失败只记录固定错误码（``last_error``），不删除账号、不改密文；
* 所有数据库连接在各自线程内打开/关闭（sqlite3 ``check_same_thread``）。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from app.config import Paths, Settings
from app.db import connect
from app.upstream.errors import UpstreamError, UpstreamInvalidAccount
from app.upstream.relogin import attempt_relogin, automatic_targets
from app.upstream.runtime import open_accounts
from app.runtime_settings.service import RuntimeSettingsService

__all__ = [
    "AccountWatcher",
    "RefreshJob",
    "REFRESH_JOB",
    "open_maintenance",
    "refresh_accounts_once",
]


def open_maintenance(paths: Paths, settings: Settings):
    conn = connect(paths.db_path)
    try:
        accounts = open_accounts(conn, paths, settings)
    except BaseException:
        conn.close()
        raise
    return conn, accounts


def _try_relogin(conn: Any, accounts: Any, account_id: str) -> None:
    """按冷却/每日上限尝试一次自动重登；失败只记录状态，不阻塞维护线程。"""
    try:
        attempt_relogin(conn, accounts, account_id, automatic=True)
    except Exception:
        pass


def refresh_accounts_once(
    paths: Paths,
    settings: Settings,
    account_ids: Iterable[str],
    *,
    on_progress: Callable[[str, str | None], None] | None = None,
) -> dict[str, int]:
    """逐个刷新额度；返回 ``{"total", "ok", "failed"}``。"""
    ids = list(dict.fromkeys(account_ids))
    result = {"total": len(ids), "ok": 0, "failed": 0}
    if not ids:
        return result
    conn, accounts = open_maintenance(paths, settings)
    try:
        for account_id in ids:
            error_code: str | None = None
            try:
                snapshot = accounts.quota(account_id, max_age_seconds=0)
                if int(snapshot.get("quota") or 0) == 0:
                    result["failed"] += 1
                    error_code = "insufficient_quota"
                else:
                    result["ok"] += 1
            except UpstreamError as exc:
                result["failed"] += 1
                error_code = exc.code
                accounts.record_failure(account_id, error_code=error_code)
                if isinstance(exc, UpstreamInvalidAccount):
                    _try_relogin(conn, accounts, account_id)
            except Exception:
                result["failed"] += 1
                error_code = "upstream_error"
                accounts.record_failure(account_id, error_code=error_code)
            if on_progress is not None:
                on_progress(account_id, error_code)
    finally:
        conn.close()
    return result


class RefreshJob:
    """进程内单实例批量刷新任务（仅计数，不保存账号/凭据）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._total = 0
        self._done = 0
        self._ok = 0
        self._failed = 0
        self._started_at = 0.0
        self._finished_at = 0.0
        self._error = ""

    def start(
        self,
        paths: Paths,
        settings: Settings,
        account_ids: Iterable[str],
    ) -> bool:
        ids = list(dict.fromkeys(account_ids))
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._total = len(ids)
            self._done = 0
            self._ok = 0
            self._failed = 0
            self._started_at = time.time()
            self._finished_at = 0.0
            self._error = ""
        thread = threading.Thread(
            target=self._run,
            args=(paths, settings, ids),
            name="account-refresh-job",
            daemon=True,
        )
        thread.start()
        return True

    def _run(self, paths: Paths, settings: Settings, ids: list[str]) -> None:
        def progress(_account_id: str, error_code: str | None) -> None:
            with self._lock:
                self._done += 1
                if error_code is None:
                    self._ok += 1
                else:
                    self._failed += 1

        try:
            refresh_accounts_once(paths, settings, ids, on_progress=progress)
        except Exception:
            with self._lock:
                self._error = "refresh_failed"
        finally:
            with self._lock:
                self._running = False
                self._finished_at = time.time()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "total": self._total,
                "done": self._done,
                "ok": self._ok,
                "failed": self._failed,
                "started_at": self._started_at,
                "finished_at": self._finished_at,
                "error": self._error,
            }


REFRESH_JOB = RefreshJob()


class AccountWatcher:
    """周期刷新线程：额度/令牌/错误恢复；``stop`` 后最多等待当前轮结束。"""

    def __init__(self, paths: Paths, settings: Settings) -> None:
        self._paths = paths
        self._settings = settings
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="account-watcher", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
            if not thread.is_alive():
                self._thread = None

    def _interval_minutes(self) -> int:
        conn = None
        try:
            conn = connect(self._paths.db_path)
            snapshot = RuntimeSettingsService(conn).snapshot()
            if "accounts.refresh_interval_minutes" in snapshot.saved_keys:
                return snapshot.values.refresh_interval_minutes
        except Exception:
            pass
        finally:
            if conn is not None:
                conn.close()
        return int(self._settings.refresh_account_interval_minutes)

    def _run(self) -> None:
        # 首轮仍等待完整周期；每分钟重读配置以便设置变化及时生效。
        interval = max(0, self._interval_minutes()) * 60
        deadline = time.monotonic() + interval
        while not self._stop.is_set():
            current = max(0, self._interval_minutes()) * 60
            if current != interval:
                interval = current
                deadline = time.monotonic() + interval
            remaining = max(0.0, deadline - time.monotonic())
            if self._stop.wait(min(60.0, remaining) if interval > 0 else 60.0):
                return
            if interval > 0 and time.monotonic() >= deadline:
                try:
                    self._cycle()
                except Exception:
                    pass
                deadline = time.monotonic() + interval

    def _cycle(self) -> None:
        conn, accounts = open_maintenance(self._paths, self._settings)
        try:
            ids = accounts.refresh_candidates(
                limit=max(1, int(self._settings.refresh_account_batch))
            )
            for account_id in ids:
                if self._stop.is_set():
                    return
                try:
                    accounts.quota(account_id, max_age_seconds=0)
                except UpstreamInvalidAccount as exc:
                    accounts.record_failure(account_id, error_code=exc.code)
                    _try_relogin(conn, accounts, account_id)
                except UpstreamError as exc:
                    accounts.record_failure(account_id, error_code=exc.code)
                except Exception:
                    accounts.record_failure(account_id, error_code="upstream_error")
            keepalive_days = max(1, int(self._settings.refresh_token_keepalive_days))
            for account_id in accounts.refresh_token_candidates(
                days=keepalive_days, limit=3
            ):
                if self._stop.is_set():
                    return
                try:
                    accounts.force_refresh(account_id)
                except UpstreamInvalidAccount as exc:
                    # 只有明确的 token 失效才当 auth 失败，网络类错误不打击账号。
                    accounts.record_failure(account_id, error_code=exc.code)
                    _try_relogin(conn, accounts, account_id)
                except UpstreamError as exc:
                    accounts.record_failure(account_id, error_code=exc.code)
                except Exception:
                    accounts.record_failure(account_id, error_code="upstream_error")
            # 本轮额度/token 后处理自动重登候选（最久未尝试优先，单轮最多 3 个）。
            for account_id in automatic_targets(conn, accounts):
                if self._stop.is_set():
                    return
                _try_relogin(conn, accounts, account_id)
        finally:
            conn.close()
