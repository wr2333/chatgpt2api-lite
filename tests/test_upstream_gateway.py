from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.upstream.errors import UpstreamError
from app.upstream.gateway import GenerationOutcome, ImageGateway


class GatewaySlotTests(unittest.TestCase):
    def _setup_gateway(self, attempts=2):
        gateway = ImageGateway(SimpleNamespace(media_dir="media", db_path="db"), SimpleNamespace(
            upstream_max_attempts=attempts,
            image_account_concurrency=1,
            upstream_timeout_seconds=30,
            result_max_bytes=100,
            base_url="",
        ), conn_factory=lambda _path: conn)
        conn = Mock()
        accounts = Mock()
        accounts.candidate_ids.return_value = ["a", "b", "c"]
        runtime = SimpleNamespace(
            routing_strategy="round_robin",
            queue_max_concurrency=3,
            queue_max_wait_seconds=0,
            queue_retry_after_seconds=1,
        )
        contract = SimpleNamespace(n=1, entry=SimpleNamespace(id="gpt-image-2"))
        patchers = [
            patch("app.upstream.gateway.connect", return_value=conn),
            patch("app.upstream.gateway.RuntimeSettingsService", return_value=SimpleNamespace(resolve=lambda: runtime)),
            patch.object(gateway, "_accounts", return_value=accounts),
            patch("app.upstream.gateway.MediaService"),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        return gateway, conn, accounts, contract

    def test_acquired_slot_is_first_candidate_and_failover_reacquires_untried(self):
        gateway, conn, accounts, contract = self._setup_gateway()
        with patch("app.upstream.gateway.GATE.acquire", side_effect=["b", "a"]) as acquire, \
             patch("app.upstream.gateway.GATE.release") as release, \
             patch.object(gateway, "_try_account", side_effect=[(None, UpstreamError()), ("success", None)]) as attempt:
            result = gateway._execute_single("generate", contract)
        self.assertEqual(result, "success")
        self.assertEqual([call.args[4] for call in attempt.call_args_list], ["b", "a"])
        self.assertEqual(acquire.call_args_list[1].args[0], ["a", "c"])
        self.assertEqual([call.args[0] for call in release.call_args_list], ["b", "a"])
        conn.close.assert_called_once()

    def test_unexpected_quota_exception_records_failure_and_returns_failover_error(self):
        gateway, _, accounts, _ = self._setup_gateway()
        accounts.quota.side_effect = RuntimeError("opaque failure")
        result, error = gateway._try_account(
            accounts, Mock(), "generate", None, "account-id"
        )
        self.assertIsNone(result)
        self.assertIsInstance(error, UpstreamError)
        accounts.record_failure.assert_called_once_with(
            "account-id", error_code="upstream_error"
        )


if __name__ == "__main__":
    unittest.main()
