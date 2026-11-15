"""进程内并发闸门：全局并发上限 + 每账号最多 1 个在途生成。

* 单进程假设（Dockerfile 固定 ``--workers 1``）；不落库、不跨进程协调；
* 等待受 ``queue.max_wait_seconds`` 约束，超时由调用方映射固定 ``queue_full``；
* 只保存账号 ID 计数，不保存任务内容/凭据；
* 账号集合变化（新增/禁用）在每次 ``acquire`` 时重新判断，不需要重建实例。
"""

from __future__ import annotations

import threading
import time
from typing import Iterable

__all__ = ["ConcurrencyGate", "GATE"]


class ConcurrencyGate:
    """可重入安全的并发闸门（每个账号固定 1 个槽位）。"""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._active = 0
        self._per_account: dict[str, int] = {}

    def acquire(
        self,
        candidates: Iterable[str],
        *,
        limit: int,
        wait_seconds: float,
        per_account_limit: int = 1,
    ) -> str | None:
        """挑选一个空闲账号并占用槽位；超时返回 ``None``。"""
        wanted = [str(item) for item in candidates if item]
        if not wanted:
            return None
        effective_limit = max(1, int(limit))
        per_account = max(1, int(per_account_limit))
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        with self._cv:
            while True:
                if self._active < effective_limit:
                    for account_id in wanted:
                        if self._per_account.get(account_id, 0) < per_account:
                            self._per_account[account_id] = (
                                self._per_account.get(account_id, 0) + 1
                            )
                            self._active += 1
                            return account_id
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(min(remaining, 1.0))

    def release(self, account_id: str) -> None:
        with self._cv:
            current = self._per_account.get(account_id, 0)
            if current <= 1:
                self._per_account.pop(account_id, None)
            else:
                self._per_account[account_id] = current - 1
            if self._active > 0:
                self._active -= 1
            self._cv.notify_all()

    def snapshot(self) -> tuple[int, int]:
        """``(active, busy_accounts)``，只用于诊断/测试。"""
        with self._cv:
            return self._active, len(self._per_account)


GATE = ConcurrencyGate()
