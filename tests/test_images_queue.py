"""app/images/queue：纯内存 FIFO 的容量/并发/账号串行/取消/过期/泄漏边界。

全部使用构造时钟与假数据，不含 sleep、线程、网络、数据库或真实凭据。
"""

from __future__ import annotations

import dataclasses
import re
import unittest
from pathlib import Path

from app.images import queue as queue_module

ACCOUNT_A = "a" * 32
ACCOUNT_B = "b" * 32
ACCOUNT_C = "c" * 32
ACCOUNT_D = "d" * 32
UNKNOWN_ID = "0" * 32
PAYLOAD_SECRET = "payload-secret-do-not-leak-7f3a"


class FakeClock:
    """可注入时钟：只在测试里手动推进。"""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_queue(
    *,
    capacity: int = 8,
    max_concurrency: int = 2,
    max_wait_seconds: float = 30.0,
    retry_after_seconds: int = 5,
    clock: object = None,
) -> queue_module.FifoQueue:
    if clock is None:
        clock = FakeClock()
    return queue_module.FifoQueue(
        capacity,
        max_concurrency,
        max_wait_seconds,
        retry_after_seconds,
        clock=clock,
    )


def raise_error(callable_, *args, **kwargs) -> queue_module.QueueError:
    try:
        callable_(*args, **kwargs)
    except queue_module.QueueError as error:
        return error
    raise AssertionError("expected QueueError")


class ConfigTests(unittest.TestCase):
    def test_accepts_bounds(self) -> None:
        q = make_queue(
            capacity=queue_module.MIN_CAPACITY,
            max_concurrency=queue_module.MIN_CONCURRENCY,
            max_wait_seconds=0.5,
            retry_after_seconds=queue_module.MAX_RETRY_AFTER_SECONDS,
        )
        self.assertEqual(q.capacity, 1)
        self.assertEqual(q.max_concurrency, 1)
        self.assertEqual(q.max_wait_seconds, 0.5)
        self.assertEqual(q.retry_after_seconds, 3600)
        q = make_queue(
            capacity=queue_module.MAX_CAPACITY,
            max_concurrency=queue_module.MAX_CONCURRENCY,
            max_wait_seconds=queue_module.MAX_WAIT_SECONDS,
        )
        self.assertEqual(q.max_concurrency, 4)

    def test_rejects_invalid_capacity(self) -> None:
        for value in (0, -1, queue_module.MAX_CAPACITY + 1, True, 1.0, "1", None):
            with self.subTest(value=value):
                error = raise_error(make_queue, capacity=value)  # type: ignore[arg-type]
                self.assertEqual(error.code, "invalid_config")

    def test_rejects_concurrency_outside_one_to_four(self) -> None:
        for value in (0, -1, 5, True, 1.0, "1", None):
            with self.subTest(value=value):
                error = raise_error(make_queue, max_concurrency=value)  # type: ignore[arg-type]
                self.assertEqual(error.code, "invalid_config")

    def test_accepts_each_concurrency_one_to_four(self) -> None:
        for value in (1, 2, 3, 4):
            with self.subTest(value=value):
                self.assertEqual(make_queue(max_concurrency=value).max_concurrency, value)

    def test_rejects_invalid_wait(self) -> None:
        for value in (0, -1, -0.5, True, float("nan"), float("inf"), float("-inf"), "10", None):
            with self.subTest(value=value):
                error = raise_error(make_queue, max_wait_seconds=value)  # type: ignore[arg-type]
                self.assertEqual(error.code, "invalid_config")

    def test_rejects_invalid_retry_after(self) -> None:
        for value in (0, -1, 3601, True, 1.0, 1.5, "1", None, [], {}):
            with self.subTest(value=value):
                error = raise_error(make_queue, retry_after_seconds=value)  # type: ignore[arg-type]
                self.assertEqual(error.code, "invalid_config")
                self.assertEqual(str(error), "invalid_config")

    def test_accepts_retry_after_bounds(self) -> None:
        for value in (
            queue_module.MIN_RETRY_AFTER_SECONDS,
            queue_module.MAX_RETRY_AFTER_SECONDS,
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    make_queue(retry_after_seconds=value).retry_after_seconds, value
                )

    def test_retry_after_argument_is_exported(self) -> None:
        self.assertIn("MIN_RETRY_AFTER_SECONDS", queue_module.__all__)
        self.assertIn("MIN_RETRY_AFTER_SECONDS", dir(queue_module))

    def test_queue_error_rejects_invalid_retry_after_with_fixed_error(self) -> None:
        for value in (0, 3601, True, 1.0, "5", [], {}):
            with self.subTest(value=value):
                error = raise_error(
                    queue_module.QueueError,
                    queue_module.QUEUE_FULL,
                    retry_after=value,
                )
                self.assertEqual(error.code, "invalid_config")
                self.assertEqual(str(error), "invalid_config")

    def test_rejects_invalid_clock(self) -> None:
        for value in (1, "clock", b"x"):
            with self.subTest(value=value):
                error = raise_error(make_queue, clock=value)
                self.assertEqual(error.code, "invalid_config")

    def test_bad_clock_value_is_fixed_error(self) -> None:
        for factory in (
            lambda: "now",
            lambda: -1.0,
            lambda: float("nan"),
            lambda: (_ for _ in ()).throw(RuntimeError("boom secret")),
        ):
            with self.subTest(factory=factory):
                q = make_queue(clock=factory)
                error = raise_error(q.submit, "p", ACCOUNT_A)
                self.assertEqual(error.code, "invalid_clock")
                self.assertEqual(str(error), "invalid_clock")
                self.assertNotIn("secret", repr(error))
                self.assertEqual(q.depth, 0)


class SubmitTests(unittest.TestCase):
    def test_fifo_order(self) -> None:
        q = make_queue(capacity=4, max_concurrency=4)
        first = q.submit("p1", ACCOUNT_A)
        second = q.submit("p2", ACCOUNT_B)
        third = q.submit("p3", ACCOUNT_C)
        self.assertEqual(q.depth, 3)
        self.assertEqual(q.claim().job_id, first.job_id)
        self.assertEqual(q.claim().job_id, second.job_id)
        self.assertEqual(q.claim().job_id, third.job_id)
        self.assertIsNone(q.claim())

    def test_queue_full_uses_configured_retry_after(self) -> None:
        q = make_queue(capacity=1, retry_after_seconds=7)
        q.submit("p", ACCOUNT_A)
        error = raise_error(q.submit, "p", ACCOUNT_B)
        self.assertEqual(error.code, "queue_full")
        self.assertEqual(error.retry_after, 7)
        self.assertEqual(str(error), "queue_full")
        self.assertIn("7", repr(error))
        self.assertEqual(q.depth, 1)
        self.assertEqual(q.active_count, 1)

    def test_running_job_still_counts_towards_capacity(self) -> None:
        q = make_queue(capacity=1, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        self.assertEqual(q.claim().job_id, job.job_id)
        error = raise_error(q.submit, "p", ACCOUNT_B)
        self.assertEqual(error.code, "queue_full")
        q.finish(job.job_id)
        self.assertEqual(q.submit("p", ACCOUNT_B).state, queue_module.JobState.QUEUED)

    def test_cancel_requested_still_counts_towards_capacity(self) -> None:
        q = make_queue(capacity=1, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        q.cancel(job.job_id)
        self.assertEqual(raise_error(q.submit, "p", ACCOUNT_B).code, "queue_full")
        q.fail(job.job_id)
        q.submit("p", ACCOUNT_B)

    def test_invalid_account_rejected_without_enqueue(self) -> None:
        q = make_queue()
        for value in (
            ACCOUNT_A.upper(),
            ACCOUNT_A[:-1],
            ACCOUNT_A + "0",
            "g" * 32,
            " " + ACCOUNT_A,
            ACCOUNT_A + "\n",
            "",
            b"a" * 32,
            123,
            None,
            [ACCOUNT_A],
        ):
            with self.subTest(value=value):
                error = raise_error(q.submit, "p", value)
                self.assertEqual(error.code, "invalid_account")
                if isinstance(value, str) and value:
                    self.assertNotIn(value, str(error))
                self.assertEqual(q.depth, 0)
                self.assertEqual(q.active_count, 0)

    def test_job_ids_are_random_lower_hex(self) -> None:
        q = make_queue(capacity=64)
        ids = {q.submit("p", ACCOUNT_A).job_id for _ in range(32)}
        self.assertEqual(len(ids), 32)
        for job_id in ids:
            self.assertRegex(job_id, r"\A[0-9a-f]{32}\Z")

    def test_new_instance_is_empty(self) -> None:
        q = make_queue()
        self.assertEqual(q.depth, 0)
        self.assertEqual(q.running_count, 0)
        self.assertEqual(q.active_count, 0)
        self.assertIsNone(q.claim())
        self.assertEqual(q.expire(), ())
        self.assertIsNone(q.get(UNKNOWN_ID))

    def test_submit_frees_expired_queued_before_capacity_check(self) -> None:
        # 满容量的到期 queued 不得导致 queue_full：submit 先清理再算容量。
        clock = FakeClock(0.0)
        q = make_queue(capacity=1, max_wait_seconds=1.0, clock=clock)
        stale = q.submit("stale", ACCOUNT_A)
        clock.advance(1.0)
        fresh = q.submit("fresh", ACCOUNT_B)
        self.assertEqual(fresh.state, queue_module.JobState.QUEUED)
        self.assertNotEqual(fresh.job_id, stale.job_id)
        self.assertIsNone(q.get(stale.job_id))
        self.assertEqual(q.depth, 1)
        self.assertEqual(q.active_count, 1)
        # 容量仍是硬上限：新任务占着唯一名额时仍然报 queue_full。
        error = raise_error(q.submit, "again", ACCOUNT_C)
        self.assertEqual(error.code, "queue_full")

    def test_submit_does_not_clear_running_or_cancel_requested(self) -> None:
        clock = FakeClock(0.0)
        q = make_queue(
            capacity=3, max_concurrency=3, max_wait_seconds=1.0, clock=clock
        )
        running = q.submit("run", ACCOUNT_A)
        q.claim()
        requested = q.submit("req", ACCOUNT_B)
        q.claim()
        q.cancel(requested.job_id)
        clock.advance(100.0)

        queued = q.submit("queued", ACCOUNT_C)
        self.assertEqual(queued.state, queue_module.JobState.QUEUED)
        self.assertEqual(q.get(running.job_id).state, queue_module.JobState.RUNNING)
        self.assertEqual(
            q.get(requested.job_id).state, queue_module.JobState.CANCEL_REQUESTED
        )
        # 超期的 running/cancel_requested 仍占槽位与容量，只能由 finish/fail 终结。
        self.assertEqual(q.running_count, 2)
        self.assertEqual(q.active_count, 3)
        self.assertEqual(q.depth, 1)
        error = raise_error(q.submit, "blocked", ACCOUNT_D)
        self.assertEqual(error.code, "queue_full")

    def test_submit_samples_clock_once(self) -> None:
        samples: list[float] = []

        def clock() -> float:
            samples.append(float(len(samples)))
            return samples[-1]

        q = make_queue(capacity=4, max_wait_seconds=10.0, clock=clock)
        job = q.submit("p", ACCOUNT_A)
        self.assertEqual(len(samples), 1)
        self.assertEqual(job.enqueued_at, 0.0)
        self.assertEqual(job.deadline, 10.0)


class ClaimTests(unittest.TestCase):
    def test_whole_queue_empty(self) -> None:
        self.assertIsNone(make_queue().claim())

    def test_same_account_never_runs_twice(self) -> None:
        q = make_queue(capacity=4, max_concurrency=4)
        first = q.submit("p1", ACCOUNT_A)
        q.submit("p2", ACCOUNT_A)
        q.claim()
        self.assertIsNone(q.claim())
        q.finish(first.job_id)
        self.assertIsNotNone(q.claim())

    def test_head_account_busy_does_not_skip_to_other_account(self) -> None:
        q = make_queue(capacity=8, max_concurrency=4)
        head = q.submit("head", ACCOUNT_A)
        q.submit("second", ACCOUNT_A)
        q.submit("other", ACCOUNT_B)
        self.assertEqual(q.claim().job_id, head.job_id)
        # 队首仍在跑同一账号：全局还有空槽、后面还有别的账号，也不能跳。
        self.assertIsNone(q.claim())
        self.assertEqual(q.depth, 2)
        self.assertEqual(q.running_count, 1)
        q.finish(head.job_id)
        claimed = q.claim()
        self.assertEqual(claimed.account_id, ACCOUNT_A)
        self.assertEqual(q.depth, 1)

    def test_different_accounts_fill_global_slots(self) -> None:
        q = make_queue(capacity=8, max_concurrency=4)
        for account in (ACCOUNT_A, ACCOUNT_B, ACCOUNT_C, ACCOUNT_D):
            q.submit("p", account)
        claims = [q.claim() for _ in range(5)]
        self.assertEqual(
            [item.account_id if item else None for item in claims],
            [ACCOUNT_A, ACCOUNT_B, ACCOUNT_C, ACCOUNT_D, None],
        )
        self.assertEqual(q.running_count, 4)
        self.assertEqual(q.depth, 0)

    def test_global_cap_one(self) -> None:
        q = make_queue(capacity=4, max_concurrency=1)
        q.submit("p1", ACCOUNT_A)
        q.submit("p2", ACCOUNT_B)
        self.assertEqual(q.claim().account_id, ACCOUNT_A)
        self.assertIsNone(q.claim())
        self.assertEqual(q.running_count, 1)

    def test_claim_records_fake_clock(self) -> None:
        clock = FakeClock(100.0)
        q = make_queue(max_wait_seconds=10.0, clock=clock)
        job = q.submit("p", ACCOUNT_A)
        self.assertEqual(job.enqueued_at, 100.0)
        self.assertEqual(job.deadline, 110.0)
        clock.advance(3.0)
        claimed = q.claim()
        self.assertEqual(claimed.started_at, 103.0)
        self.assertEqual(claimed.state, queue_module.JobState.RUNNING)

    def test_claim_expires_dead_head_instead_of_running_it(self) -> None:
        # 不调用显式 expire：claim 自己以同一次 clock 采样终结到期头项。
        clock = FakeClock(0.0)
        q = make_queue(
            capacity=4, max_concurrency=2, max_wait_seconds=10.0, clock=clock
        )
        stale = q.submit("stale", ACCOUNT_A)
        clock.advance(10.0)
        fresh = q.submit("fresh", ACCOUNT_B)

        claimed = q.claim()
        self.assertEqual(claimed.job_id, fresh.job_id)
        self.assertEqual(claimed.state, queue_module.JobState.RUNNING)
        self.assertNotEqual(claimed.job_id, stale.job_id)
        # 到期头项已被终结为 expired，绝不可见为 running。
        self.assertIsNone(q.get(stale.job_id))
        self.assertEqual(raise_error(q.finish, stale.job_id).code, "job_not_found")
        self.assertEqual(raise_error(q.fail, stale.job_id).code, "job_not_found")
        self.assertEqual(q.running_count, 1)
        self.assertEqual(q.depth, 0)
        self.assertEqual(q.active_count, 1)

    def test_claim_expires_multiple_dead_heads_then_claims_next(self) -> None:
        clock = FakeClock(0.0)
        q = make_queue(
            capacity=8, max_concurrency=2, max_wait_seconds=5.0, clock=clock
        )
        stale_a = q.submit("a", ACCOUNT_A)
        stale_b = q.submit("b", ACCOUNT_B)
        clock.advance(5.0)
        fresh = q.submit("fresh", ACCOUNT_C)

        claimed = q.claim()
        self.assertEqual(claimed.job_id, fresh.job_id)
        for stale in (stale_a, stale_b):
            self.assertIsNone(q.get(stale.job_id))
        self.assertEqual(q.depth, 0)
        self.assertEqual(q.running_count, 1)

    def test_claim_account_busy_still_does_not_skip_after_expiry(self) -> None:
        clock = FakeClock(0.0)
        q = make_queue(
            capacity=8, max_concurrency=4, max_wait_seconds=10.0, clock=clock
        )
        running = q.submit("run", ACCOUNT_A)
        self.assertEqual(q.claim().job_id, running.job_id)
        stale = q.submit("stale", ACCOUNT_B)
        clock.advance(10.0)
        blocked = q.submit("blocked", ACCOUNT_A)
        other = q.submit("other", ACCOUNT_C)

        # 到期项被清理，但新队首账号仍忙：有全局空槽、后面还有别的账号也不跳。
        self.assertIsNone(q.claim())
        self.assertIsNone(q.get(stale.job_id))
        self.assertEqual(q.get(blocked.job_id).state, queue_module.JobState.QUEUED)
        self.assertEqual(q.get(other.job_id).state, queue_module.JobState.QUEUED)
        self.assertEqual(q.get(running.job_id).state, queue_module.JobState.RUNNING)
        q.finish(running.job_id)
        self.assertEqual(q.claim().job_id, blocked.job_id)


class FinishFailTests(unittest.TestCase):
    def test_finish_running_completes_and_frees_slot_once(self) -> None:
        q = make_queue(capacity=2, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        self.assertEqual(q.running_count, 1)
        snapshot = q.finish(job.job_id)
        self.assertEqual(snapshot.state, queue_module.JobState.COMPLETED)
        self.assertEqual(snapshot.job_id, job.job_id)
        self.assertEqual(q.running_count, 0)
        self.assertEqual(q.active_count, 0)
        self.assertIsNone(q.get(job.job_id))
        error = raise_error(q.finish, job.job_id)
        self.assertEqual(error.code, "job_not_found")
        self.assertEqual(q.running_count, 0)

    def test_fail_running_marks_failed(self) -> None:
        q = make_queue(capacity=2, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        self.assertEqual(q.fail(job.job_id).state, queue_module.JobState.FAILED)
        self.assertEqual(q.running_count, 0)
        self.assertEqual(raise_error(q.fail, job.job_id).code, "job_not_found")

    def test_second_fail_cannot_double_release(self) -> None:
        q = make_queue(capacity=1, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        q.finish(job.job_id)
        self.assertEqual(raise_error(q.fail, job.job_id).code, "job_not_found")
        self.assertEqual(q.running_count, 0)
        q.submit("p", ACCOUNT_B)  # 容量未被“负数释放”

    def test_finish_queued_is_invalid_state(self) -> None:
        q = make_queue()
        job = q.submit("p", ACCOUNT_A)
        error = raise_error(q.finish, job.job_id)
        self.assertEqual(error.code, "invalid_state")
        self.assertEqual(q.get(job.job_id).state, queue_module.JobState.QUEUED)
        self.assertEqual(q.depth, 1)
        self.assertEqual(raise_error(q.fail, job.job_id).code, "invalid_state")

    def test_finish_cancel_requested_becomes_cancelled(self) -> None:
        q = make_queue(capacity=2, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        self.assertEqual(
            q.cancel(job.job_id).state, queue_module.JobState.CANCEL_REQUESTED
        )
        self.assertEqual(q.running_count, 1)
        self.assertEqual(q.finish(job.job_id).state, queue_module.JobState.CANCELLED)
        self.assertEqual(q.running_count, 0)

    def test_fail_cancel_requested_becomes_cancelled(self) -> None:
        q = make_queue(capacity=2, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        q.cancel(job.job_id)
        self.assertEqual(q.fail(job.job_id).state, queue_module.JobState.CANCELLED)
        self.assertEqual(q.running_count, 0)

    def test_unknown_and_malformed_ids_are_fixed_errors(self) -> None:
        q = make_queue()
        self.assertEqual(raise_error(q.finish, UNKNOWN_ID).code, "job_not_found")
        self.assertEqual(raise_error(q.fail, UNKNOWN_ID).code, "job_not_found")
        self.assertEqual(raise_error(q.cancel, UNKNOWN_ID).code, "job_not_found")
        for value in ("", "Z" * 32, "a" * 31, "a" * 33, 123, None, b"a" * 32):
            with self.subTest(value=value):
                for method in (q.finish, q.fail, q.cancel, q.get):
                    self.assertEqual(raise_error(method, value).code, "invalid_job")


class CancelTests(unittest.TestCase):
    def test_queued_cancel_removes_and_frees_capacity_immediately(self) -> None:
        q = make_queue(capacity=1, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        snapshot = q.cancel(job.job_id)
        self.assertEqual(snapshot.state, queue_module.JobState.CANCELLED)
        self.assertEqual(q.depth, 0)
        self.assertEqual(q.active_count, 0)
        self.assertEqual(q.running_count, 0)
        self.assertIsNone(q.get(job.job_id))
        replacement = q.submit("p", ACCOUNT_B)
        self.assertEqual(q.claim().job_id, replacement.job_id)
        self.assertEqual(raise_error(q.cancel, job.job_id).code, "job_not_found")

    def test_running_cancel_keeps_slot_until_terminal(self) -> None:
        q = make_queue(capacity=1, max_concurrency=1)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        self.assertEqual(
            q.cancel(job.job_id).state, queue_module.JobState.CANCEL_REQUESTED
        )
        self.assertEqual(q.running_count, 1)
        self.assertEqual(q.active_count, 1)
        self.assertEqual(raise_error(q.submit, "p", ACCOUNT_B).code, "queue_full")
        self.assertIsNone(q.claim())
        q.finish(job.job_id)
        self.assertEqual(q.running_count, 0)
        q.submit("p", ACCOUNT_B)

    def test_cancel_cancel_requested_is_invalid_state(self) -> None:
        q = make_queue()
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        q.cancel(job.job_id)
        self.assertEqual(raise_error(q.cancel, job.job_id).code, "invalid_state")
        self.assertEqual(q.running_count, 1)
        q.fail(job.job_id)

    def test_cancel_does_not_skip_other_queued_jobs(self) -> None:
        q = make_queue(capacity=4, max_concurrency=2)
        first = q.submit("p1", ACCOUNT_A)
        q.submit("p2", ACCOUNT_B)
        q.submit("p3", ACCOUNT_C)
        q.cancel(first.job_id)
        self.assertEqual(q.claim().account_id, ACCOUNT_B)
        self.assertEqual(q.claim().account_id, ACCOUNT_C)


class ExpireTests(unittest.TestCase):
    def test_expire_only_queued_and_returns_safe_ids(self) -> None:
        clock = FakeClock(1000.0)
        q = make_queue(capacity=8, max_concurrency=4, max_wait_seconds=10.0, clock=clock)
        running = q.submit("r", ACCOUNT_A)
        q.claim()
        cancel_requested = q.submit("c", ACCOUNT_B)
        q.claim()
        q.cancel(cancel_requested.job_id)
        old = q.submit("old", ACCOUNT_C)
        clock.advance(11.0)
        # 新行为：submit 在容量判断前用一次 clock 采样清掉到期 queued。
        fresh = q.submit("fresh", ACCOUNT_D)
        self.assertIsNone(q.get(old.job_id))
        self.assertEqual(q.active_count, 3)

        expired = q.expire()
        self.assertEqual(expired, ())
        self.assertIsNone(q.get(old.job_id))
        self.assertEqual(q.get(running.job_id).state, queue_module.JobState.RUNNING)
        self.assertEqual(
            q.get(cancel_requested.job_id).state,
            queue_module.JobState.CANCEL_REQUESTED,
        )
        self.assertEqual(q.get(fresh.job_id).state, queue_module.JobState.QUEUED)
        self.assertEqual(q.running_count, 2)
        self.assertEqual(q.depth, 1)
        self.assertEqual(q.expire(), ())
        # 过期释放的容量可以立即复用（未终结记录只剩 3 个）。
        self.assertEqual(q.active_count, 3)
        reused = q.submit("reuse", ACCOUNT_C)
        self.assertEqual(q.active_count, 4)
        self.assertEqual(q.get(reused.job_id).state, queue_module.JobState.QUEUED)

    def test_expire_deadline_boundary(self) -> None:
        clock = FakeClock(10.0)
        q = make_queue(capacity=2, max_wait_seconds=5.0, clock=clock)
        job = q.submit("p", ACCOUNT_A)
        clock.advance(4.9)
        self.assertEqual(q.expire(), ())
        clock.advance(0.2)
        self.assertEqual(q.expire(), (job.job_id,))

    def test_expired_frees_capacity_and_depth(self) -> None:
        clock = FakeClock(0.0)
        q = make_queue(capacity=1, max_wait_seconds=1.0, clock=clock)
        q.submit("p", ACCOUNT_A)
        clock.advance(1.0)
        self.assertEqual(len(q.expire()), 1)
        self.assertEqual(q.depth, 0)
        self.assertEqual(q.active_count, 0)
        self.assertEqual(q.running_count, 0)
        q.submit("p", ACCOUNT_B)

    def test_expire_ignores_running_past_deadline(self) -> None:
        clock = FakeClock(0.0)
        q = make_queue(capacity=2, max_wait_seconds=1.0, clock=clock)
        job = q.submit("p", ACCOUNT_A)
        q.claim()
        clock.advance(100.0)
        self.assertEqual(q.expire(), ())
        self.assertEqual(q.get(job.job_id).state, queue_module.JobState.RUNNING)
        self.assertEqual(q.running_count, 1)


class SnapshotTests(unittest.TestCase):
    def test_snapshot_has_no_payload_and_is_immutable(self) -> None:
        q = make_queue()
        sentinel = {"secret": PAYLOAD_SECRET}
        job = q.submit(sentinel, ACCOUNT_A)
        claim_job = q.claim()
        for snapshot in (job, claim_job, q.get(job.job_id)):
            self.assertEqual(
                {field.name for field in dataclasses.fields(snapshot)},
                {
                    "job_id",
                    "account_id",
                    "state",
                    "enqueued_at",
                    "deadline",
                    "started_at",
                },
            )
            self.assertFalse(hasattr(snapshot, "payload"))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            job.state = queue_module.JobState.COMPLETED  # type: ignore[misc]
        self.assertEqual(q.get(job.job_id).state, queue_module.JobState.RUNNING)
        self.assertEqual(q.get(job.job_id).account_id, ACCOUNT_A)

    def test_get_is_read_only_view(self) -> None:
        q = make_queue()
        job = q.submit("p", ACCOUNT_A)
        self.assertEqual(q.get(job.job_id), job)
        q.get(job.job_id)
        self.assertEqual(q.depth, 1)
        self.assertEqual(q.active_count, 1)
        self.assertEqual(q.running_count, 0)


class LeakTests(unittest.TestCase):
    def test_payload_absent_from_repr_and_errors(self) -> None:
        q = make_queue(capacity=1, retry_after_seconds=9)
        payload = {"blob": PAYLOAD_SECRET}
        queued = q.submit(payload, ACCOUNT_A)
        full = raise_error(q.submit, payload, ACCOUNT_B)
        self.assertEqual(full.code, "queue_full")
        running = q.claim()
        requesting = q.cancel(queued.job_id)
        ended = q.finish(queued.job_id)
        texts = [
            str(queued),
            repr(queued),
            str(running),
            repr(running),
            str(requesting),
            repr(requesting),
            str(ended),
            repr(ended),
            str(q),
            repr(q),
            str(full),
            repr(full),
        ]
        self.assertEqual(ended.state, queue_module.JobState.CANCELLED)
        for text in texts:
            with self.subTest(text=text):
                self.assertNotIn(PAYLOAD_SECRET, text)

    def test_expire_result_contains_only_ids(self) -> None:
        clock = FakeClock(0.0)
        q = make_queue(max_wait_seconds=1.0, clock=clock)
        job = q.submit({"blob": PAYLOAD_SECRET}, ACCOUNT_A)
        clock.advance(1.0)
        expired = q.expire()
        self.assertEqual(expired, (job.job_id,))
        self.assertNotIn(PAYLOAD_SECRET, "".join(expired))

    def test_error_does_not_echo_ids_or_inputs(self) -> None:
        q = make_queue()
        for value in ("UPPER" + "0" * 27, {"k": PAYLOAD_SECRET}):
            with self.subTest(value=type(value).__name__):
                error = raise_error(q.submit, "p", value)
                text = str(error) + repr(error)
                self.assertNotIn(PAYLOAD_SECRET, text)
                self.assertNotIn("UPPER", text)


class ImportBoundaryTests(unittest.TestCase):
    def test_source_has_no_forbidden_imports(self) -> None:
        source = Path(queue_module.__file__).read_text(encoding="utf-8")  # type: ignore[arg-type]
        forbidden = re.compile(
            r"^\s*(?:from|import)\s+"
            r"(threading|asyncio|socket|ssl|httpx|requests|urllib|urllib3|"
            r"aiohttp|multiprocessing|concurrent|subprocess|sqlite3|fastapi|"
            r"starlette|app\.db|app\.config|app\.main)\b",
            re.MULTILINE,
        )
        self.assertIsNone(forbidden.search(source))

    def test_source_has_no_worker_loop_or_credential_markers(self) -> None:
        source = Path(queue_module.__file__).read_text(encoding="utf-8")  # type: ignore[arg-type]
        lowered = source.lower()
        for marker in (
            "accountfile",
            "begin private key",
            "refresh_token",
            "access_token",
            "sqlite3",
            "importlib",
            "__import__",
            "eval(",
            "exec(",
            "open(",
        ):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, lowered)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
