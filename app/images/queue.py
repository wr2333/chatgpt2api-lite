"""纯内存有界 FIFO 状态机：容量、全局并发、账号串行、取消与过期。

边界（全部是框架层语义，不做任何 I/O）：

* 只有标准库同步状态机；没有 worker、后台线程、任务循环、定时器、数据库、
  凭据或网络，也不会在构造或调用时自行推进状态；
* 状态由调用方显式驱动：``submit`` -> ``claim`` -> ``finish``/``fail``；
  ``cancel`` 与 ``expire`` 只改变各自允许的源状态；``submit``/``claim`` 在同一次
  clock 采样里把已到 deadline 的 queued 终结为 expired（绝不让到期项占容量或被
  转为 running），两者都不清理 running/cancel_requested；
* 容量以**所有未终结任务**计（queued/running/cancel_requested）。任务一旦终结
  即释放记录与槽位，因此内部记录数受 ``capacity`` 约束；
* 账号并发固定为 1：队首账号已有 running/cancel_requested 任务时，``claim``
  返回 ``None`` 并**不**跳过队首去取后面的其他账号；
* ``payload`` 是调用方提供的 opaque 对象，只保存在内部记录里，绝不进入
  snapshot、错误、``repr`` 或 ``str``；
* 时间来自可注入的 ``clock``（默认 ``time.monotonic``），测试无需 sleep；
* 无持久化：实例新建即空，进程退出即丢弃。
"""

from __future__ import annotations

import math
import re
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

__all__ = [
    "ACTIVE_STATES",
    "CANCELLED",
    "CANCEL_REQUESTED",
    "COMPLETED",
    "DEFAULT_RETRY_AFTER_SECONDS",
    "EXPIRED",
    "FAILED",
    "FifoQueue",
    "INTERNAL_ERROR",
    "INVALID_ACCOUNT",
    "INVALID_CLOCK",
    "INVALID_CONFIG",
    "INVALID_JOB",
    "INVALID_STATE",
    "JOB_NOT_FOUND",
    "JobSnapshot",
    "JobState",
    "MAX_CAPACITY",
    "MAX_CONCURRENCY",
    "MAX_RETRY_AFTER_SECONDS",
    "MAX_WAIT_SECONDS",
    "MIN_CAPACITY",
    "MIN_CONCURRENCY",
    "MIN_RETRY_AFTER_SECONDS",
    "QUEUE_FULL",
    "QueueError",
    "QUEUED",
    "RUNNING",
    "TERMINAL_STATES",
]

MIN_CAPACITY: Final = 1
MAX_CAPACITY: Final = 10_000
MIN_CONCURRENCY: Final = 1
MAX_CONCURRENCY: Final = 4
MAX_WAIT_SECONDS: Final = 86_400.0
MIN_RETRY_AFTER_SECONDS: Final = 1
MAX_RETRY_AFTER_SECONDS: Final = 3_600
DEFAULT_RETRY_AFTER_SECONDS: Final = 1

QUEUE_FULL: Final = "queue_full"
INVALID_CONFIG: Final = "invalid_config"
INVALID_CLOCK: Final = "invalid_clock"
INVALID_ACCOUNT: Final = "invalid_account"
INVALID_JOB: Final = "invalid_job"
JOB_NOT_FOUND: Final = "job_not_found"
INVALID_STATE: Final = "invalid_state"
INTERNAL_ERROR: Final = "internal_error"

ERROR_CODES: Final = frozenset(
    {
        QUEUE_FULL,
        INVALID_CONFIG,
        INVALID_CLOCK,
        INVALID_ACCOUNT,
        INVALID_JOB,
        JOB_NOT_FOUND,
        INVALID_STATE,
        INTERNAL_ERROR,
    }
)

# 本地任务/账号主键固定为 32 位小写十六进制。
LOCAL_ID_PATTERN: Final = re.compile(r"\A[0-9a-f]{32}\Z")


class JobState(StrEnum):
    """任务状态；只有 QUEUED 在待取队列里，槽位只属于 RUNNING/CANCEL_REQUESTED。"""

    QUEUED = "queued"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_STATES


QUEUED: Final = JobState.QUEUED
RUNNING: Final = JobState.RUNNING
CANCEL_REQUESTED: Final = JobState.CANCEL_REQUESTED
COMPLETED: Final = JobState.COMPLETED
FAILED: Final = JobState.FAILED
CANCELLED: Final = JobState.CANCELLED
EXPIRED: Final = JobState.EXPIRED

ACTIVE_STATES: Final = frozenset({QUEUED, RUNNING, CANCEL_REQUESTED})
TERMINAL_STATES: Final = frozenset({COMPLETED, FAILED, CANCELLED, EXPIRED})


class QueueError(ValueError):
    """固定 code 的队列错误；消息与 repr 只含 code（及固定 retry_after）。"""

    def __init__(self, code: object, *, retry_after: object = None) -> None:
        resolved = code if isinstance(code, str) and code in ERROR_CODES else INTERNAL_ERROR
        if retry_after is not None:
            if (
                resolved != QUEUE_FULL
                or type(retry_after) is not int
                or not MIN_RETRY_AFTER_SECONDS <= retry_after <= MAX_RETRY_AFTER_SECONDS
            ):
                raise QueueError(INVALID_CONFIG)
        elif resolved == QUEUE_FULL:
            retry_after = DEFAULT_RETRY_AFTER_SECONDS
        self.code = resolved
        self.retry_after: int | None = retry_after  # type: ignore[assignment]
        super().__init__(resolved)

    def __repr__(self) -> str:
        return f"QueueError(code={self.code!r}, retry_after={self.retry_after!r})"


def _is_real(value: object) -> bool:
    # bool 是 int 子类，必须排除；NaN/Inf 不接受。
    return type(value) in (int, float) and math.isfinite(value)  # type: ignore[arg-type]


def _require_clock(clock: object) -> Callable[[], float]:
    if clock is None:
        return time.monotonic
    if not callable(clock):
        raise QueueError(INVALID_CONFIG)
    return clock  # type: ignore[return-value]


def _require_account_id(value: object) -> str:
    if not isinstance(value, str) or LOCAL_ID_PATTERN.fullmatch(value) is None:
        raise QueueError(INVALID_ACCOUNT)
    return value


def _require_job_id(value: object) -> str:
    if not isinstance(value, str) or LOCAL_ID_PATTERN.fullmatch(value) is None:
        raise QueueError(INVALID_JOB)
    return value


def _require_float(value: object, *, maximum: float) -> float:
    if not _is_real(value):
        raise QueueError(INVALID_CONFIG)
    resolved = float(value)  # type: ignore[arg-type]
    if not 0 < resolved <= maximum:
        raise QueueError(INVALID_CONFIG)
    return resolved


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    """对外暴露的安全任务视图；不包含 payload。"""

    job_id: str
    account_id: str
    state: JobState
    enqueued_at: float
    deadline: float
    started_at: float | None = None


@dataclass(slots=True)
class _Job:
    """内部记录；``payload`` 只在这里保存，永不出现在快照/错误/``repr``。"""

    job_id: str
    account_id: str
    payload: object
    enqueued_at: float
    deadline: float
    state: JobState = QUEUED
    started_at: float | None = None

    __repr__ = object.__repr__

    def snapshot(self) -> JobSnapshot:
        return JobSnapshot(
            job_id=self.job_id,
            account_id=self.account_id,
            state=self.state,
            enqueued_at=self.enqueued_at,
            deadline=self.deadline,
            started_at=self.started_at,
        )


class FifoQueue:
    """有界纯内存 FIFO；所有状态变更都由外部显式调用触发。"""

    __slots__ = (
        "_busy_accounts",
        "_capacity",
        "_clock",
        "_jobs",
        "_max_concurrency",
        "_max_wait_seconds",
        "_pending",
        "_retry_after_seconds",
        "_running_ids",
    )

    def __init__(
        self,
        capacity: object,
        max_concurrency: object,
        max_wait_seconds: object,
        retry_after_seconds: object,
        clock: object = None,
    ) -> None:
        if type(capacity) is not int or not MIN_CAPACITY <= capacity <= MAX_CAPACITY:
            raise QueueError(INVALID_CONFIG)
        if (
            type(max_concurrency) is not int
            or not MIN_CONCURRENCY <= max_concurrency <= MAX_CONCURRENCY
        ):
            raise QueueError(INVALID_CONFIG)
        resolved_wait = _require_float(max_wait_seconds, maximum=MAX_WAIT_SECONDS)
        if (
            type(retry_after_seconds) is not int
            or not MIN_RETRY_AFTER_SECONDS
            <= retry_after_seconds
            <= MAX_RETRY_AFTER_SECONDS
        ):
            raise QueueError(INVALID_CONFIG)
        self._capacity = capacity
        self._max_concurrency = max_concurrency
        self._max_wait_seconds = resolved_wait
        self._retry_after_seconds = retry_after_seconds
        self._clock = _require_clock(clock)
        self._pending: deque[str] = deque()
        self._jobs: dict[str, _Job] = {}
        self._running_ids: set[str] = set()
        self._busy_accounts: set[str] = set()

    # -- 只读视图 ---------------------------------------------------------

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def max_wait_seconds(self) -> float:
        return self._max_wait_seconds

    @property
    def retry_after_seconds(self) -> int:
        return self._retry_after_seconds

    @property
    def depth(self) -> int:
        """queued 任务数。"""
        return len(self._pending)

    @property
    def running_count(self) -> int:
        """占用全局槽位的任务数（running + cancel_requested）。"""
        return len(self._running_ids)

    @property
    def active_count(self) -> int:
        """未终结任务数（queued + running + cancel_requested），即容量占用。"""
        return len(self._jobs)

    def __len__(self) -> int:
        return len(self._jobs)

    def __repr__(self) -> str:
        return (
            f"FifoQueue(capacity={self._capacity!r}, "
            f"depth={self.depth!r}, running={self.running_count!r})"
        )

    # -- 状态变更 ---------------------------------------------------------

    def submit(self, payload: object, account_id: object) -> JobSnapshot:
        """入队；先以一次 clock 采样清理到期 queued，其余未终结任务计入容量。

        到期 queued 不占容量，因此不会因为陈旧项而报 ``queue_full``；running 与
        cancel_requested 不受影响，仍占容量与槽位。
        """
        account = _require_account_id(account_id)
        now = self._now()
        # 只清理 queued：running/cancel_requested 的生命周期仍由 finish/fail 决定。
        self._expire_queued(now)
        if len(self._jobs) >= self._capacity:
            raise QueueError(QUEUE_FULL, retry_after=self._retry_after_seconds)
        job_id = secrets.token_hex(16)
        while job_id in self._jobs:  # 防御：32768-bit 随机碰撞时重新取值
            job_id = secrets.token_hex(16)
        job = _Job(
            job_id=job_id,
            account_id=account,
            payload=payload,
            enqueued_at=now,
            deadline=now + self._max_wait_seconds,
        )
        self._jobs[job_id] = job
        self._pending.append(job_id)
        return job.snapshot()

    def claim(self) -> JobSnapshot | None:
        """取队首并置为 running；全局满或队首账号忙时返回 ``None``。

        同一次 clock 采样先把已到 deadline 的 queued 任务终结为 expired（绝不把
        它们转成 running），过期项因此不会阻挡后续可运行任务；未过期的 queued
        仍严格 FIFO，队首账号忙时也不跳过。
        """
        if len(self._running_ids) >= self._max_concurrency:
            return None
        if not self._pending:
            return None
        now = self._now()
        self._expire_queued(now)
        if not self._pending:
            return None
        job = self._jobs[self._pending[0]]
        if job.account_id in self._busy_accounts:
            # 严格队首：不跳过同一账号的队首去取后面的其他账号。
            return None
        self._pending.popleft()
        job.state = RUNNING
        job.started_at = now
        self._running_ids.add(job.job_id)
        self._busy_accounts.add(job.account_id)
        return job.snapshot()

    def finish(self, job_id: object) -> JobSnapshot:
        """running -> completed；cancel_requested -> cancelled，并释放槽位一次。"""
        return self._terminate(job_id, running_state=COMPLETED)

    def fail(self, job_id: object) -> JobSnapshot:
        """running -> failed；cancel_requested -> cancelled，并释放槽位一次。"""
        return self._terminate(job_id, running_state=FAILED)

    def cancel(self, job_id: object) -> JobSnapshot:
        """queued 立即 cancelled 并移出待队；running 仅转 cancel_requested（保留槽位）。"""
        job = self._require_job(job_id)
        if job.state is QUEUED:
            self._remove_pending(job.job_id)
            job.state = CANCELLED
            snapshot = job.snapshot()
            del self._jobs[job.job_id]
            return snapshot
        if job.state is RUNNING:
            job.state = CANCEL_REQUESTED
            return job.snapshot()
        raise QueueError(INVALID_STATE)

    def expire(self) -> tuple[str, ...]:
        """仅把 deadline 已到的 queued 置为 expired；返回安全 job id 列表。"""
        if not self._pending:
            return ()
        return self._expire_queued(self._now())

    def get(self, job_id: object) -> JobSnapshot | None:
        """返回无 payload 的快照；格式非法固定报错，不存在返回 ``None``。"""
        _require_job_id(job_id)
        job = self._jobs.get(job_id)  # type: ignore[arg-type]
        return None if job is None else job.snapshot()

    # -- 内部辅助 ---------------------------------------------------------

    def _now(self) -> float:
        try:
            value = self._clock()
        except Exception:
            raise QueueError(INVALID_CLOCK) from None
        if not _is_real(value) or value < 0:
            raise QueueError(INVALID_CLOCK)
        return float(value)  # type: ignore[arg-type]

    def _require_job(self, job_id: object) -> _Job:
        _require_job_id(job_id)
        job = self._jobs.get(job_id)  # type: ignore[arg-type]
        if job is None:
            raise QueueError(JOB_NOT_FOUND)
        return job

    def _terminate(self, job_id: object, *, running_state: JobState) -> JobSnapshot:
        job = self._require_job(job_id)
        if job.state is RUNNING:
            final = running_state
        elif job.state is CANCEL_REQUESTED:
            final = CANCELLED
        else:
            raise QueueError(INVALID_STATE)
        if job.job_id not in self._running_ids:
            # 槽位记录与状态不一致时 fail-closed，避免双释放。
            raise QueueError(INVALID_STATE)
        self._running_ids.discard(job.job_id)
        self._busy_accounts.discard(job.account_id)
        job.state = final
        snapshot = job.snapshot()
        del self._jobs[job.job_id]
        return snapshot

    def _remove_pending(self, job_id: str) -> None:
        try:
            self._pending.remove(job_id)
        except ValueError:
            pass

    def _expire_queued(self, now: float) -> tuple[str, ...]:
        """以给定时间清理待队：到期项终结为 expired，返回安全 id 列表。"""
        if not self._pending:
            return ()
        expired: list[str] = []
        remaining: deque[str] = deque()
        while self._pending:
            job_id = self._pending.popleft()
            job = self._jobs.get(job_id)
            if job is None or job.state is not QUEUED:
                continue  # 防御性清理：待队里不应有终结/缺失记录
            if now >= job.deadline:
                job.state = EXPIRED
                del self._jobs[job_id]
                expired.append(job_id)
            else:
                remaining.append(job_id)
        self._pending = remaining
        return tuple(expired)
