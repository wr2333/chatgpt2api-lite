from __future__ import annotations

import io
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.logs import list_call_filter_options, list_calls, record_call, summarize_calls
from app import db, migrate
from app.logging import (
    MASK,
    RedactingFormatter,
    TRACE,
    configure_logging,
    redact_text,
    redaction_processor,
)

FAKE_ACCESS = "fake-access-token-123456"
FAKE_REFRESH = "fake-refresh-token-abcdef"
# 三段在源码中分开存放，运行时才拼接，避免源码出现连续 JWT 形状字面量。
FAKE_JWT = ".".join(
    (
        "eyJhbGciOiJIUzI1NiJ9",
        "eyJzdWIiOiJmYWtlLXN1YiJ9",
        "c2lnbmF0dXJlLWZha2U",
    )
)
FAKE_PASSWORD = "fake-password-value"
FAKE_DOWNLOAD = "download-raw-token-abcdef123456"


class RedactTextTests(unittest.TestCase):
    def assert_masked(self, text: str, secrets_in: tuple[str, ...]) -> str:
        out = redact_text(text)
        for secret in secrets_in:
            self.assertNotIn(secret, out, msg=f"未掩码：{secret}")
        self.assertIn(MASK, out)
        return out

    def test_query_string(self) -> None:
        self.assert_masked(
            f"https://api.example.test/media/images/1?exp=1&sig={FAKE_ACCESS}",
            (FAKE_ACCESS,),
        )

    def test_key_value_pairs(self) -> None:
        self.assert_masked(
            f"access_token={FAKE_ACCESS} refresh_token={FAKE_REFRESH}",
            (FAKE_ACCESS, FAKE_REFRESH),
        )

    def test_json_payload(self) -> None:
        self.assert_masked(
            '{"access_token": "' + FAKE_ACCESS + '", "id_token": "' + FAKE_JWT + '"}',
            (FAKE_ACCESS, FAKE_JWT),
        )

    def test_authorization_header(self) -> None:
        self.assert_masked(f"Authorization: Bearer {FAKE_ACCESS}", (FAKE_ACCESS,))
        self.assert_masked(f"authorization=Bearer {FAKE_ACCESS}", (FAKE_ACCESS,))

    def test_standalone_bearer_and_jwt(self) -> None:
        self.assert_masked(f"header Bearer {FAKE_ACCESS}", (FAKE_ACCESS,))
        self.assert_masked(f"token {FAKE_JWT} end", (FAKE_JWT,))

    def test_password_and_secrets(self) -> None:
        self.assert_masked(f"password={FAKE_PASSWORD}", (FAKE_PASSWORD,))
        self.assert_masked('{"client_secret": "abcd1234efgh"}', ("abcd1234efgh",))
        self.assert_masked("cookie: session=abcd1234efgh", ("abcd1234efgh",))

    def test_non_sensitive_text_unchanged(self) -> None:
        text = "migration 0001 applied, status=ok, model=gpt-image-1"
        self.assertEqual(redact_text(text), text)

    def test_empty_and_none(self) -> None:
        self.assertEqual(redact_text(""), "")
        self.assertEqual(redact_text(None), "")

    def test_states_are_not_leaked_in_multi_params(self) -> None:
        out = redact_text(f"state=abc123&code={FAKE_ACCESS}&x=1")
        self.assertNotIn("abc123", out)
        self.assertNotIn(FAKE_ACCESS, out)
        self.assertIn("x=1", out)


class DownloadQueryRedactionTests(unittest.TestCase):
    """一次性下载令牌查询键 ``download`` 必须在纯函数与日志行两处都被掩码。"""

    def test_download_query_is_masked_in_text(self) -> None:
        for text in (
            f"/admin/images/1/content?download={FAKE_DOWNLOAD}",
            f"GET /admin/images/1/content?download={FAKE_DOWNLOAD} HTTP/1.1",
            f"https://admin.example.test/admin/images/1/content?download={FAKE_DOWNLOAD}",
            f"location: /admin/images/1/content?download={FAKE_DOWNLOAD}",
        ):
            out = redact_text(text)
            self.assertNotIn(FAKE_DOWNLOAD, out, msg=f"未掩码：{text}")
            self.assertIn(MASK, out)

    def test_download_json_and_pair_values_are_masked(self) -> None:
        self.assertNotIn(FAKE_DOWNLOAD, redact_text(f"download={FAKE_DOWNLOAD}"))
        self.assertNotIn(
            FAKE_DOWNLOAD, redact_text('{"download": "' + FAKE_DOWNLOAD + '"}')
        )

    def test_download_query_is_masked_through_formatter(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(RedactingFormatter("%(levelname)s %(message)s"))
        logger = logging.getLogger("app.test.download_redaction")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.INFO)

        logger.info("GET %s", f"/admin/images/1/content?download={FAKE_DOWNLOAD}")

        output = stream.getvalue()
        self.assertNotIn(FAKE_DOWNLOAD, output)
        self.assertIn(MASK, output)

    def test_ordinary_query_keys_are_not_harmed(self) -> None:
        text = (
            "GET /admin/images?page=2&format=png&status=ok"
            "&model=gpt-image-1&size=1024x1024&filename=a.png"
        )
        self.assertEqual(redact_text(text), text)
        mixed = f"GET /admin/images?format=png&page=2&download={FAKE_DOWNLOAD}"
        out = redact_text(mixed)
        self.assertIn("format=png", out)
        self.assertIn("page=2", out)
        self.assertNotIn(FAKE_DOWNLOAD, out)

    def test_state_stays_masked_as_existing_csrf_key(self) -> None:
        """``state`` 是 OAuth/CSRF 敏感键（既有行为，本次未因 download 改动）。"""
        self.assertIn(MASK, redact_text("state=abc123"))


class ProcessorTests(unittest.TestCase):
    def test_masks_sensitive_keys_and_keeps_others(self) -> None:
        event = {
            "event": "import",
            "access_token": FAKE_ACCESS,
            "nested": {"password": FAKE_PASSWORD, "model": "gpt-image-1"},
            "items": [{"refresh_token": FAKE_REFRESH}],
            "count": 2,
        }
        out = redaction_processor(None, "info", event)
        self.assertEqual(out["access_token"], MASK)
        self.assertEqual(out["nested"]["password"], MASK)
        self.assertEqual(out["nested"]["model"], "gpt-image-1")
        self.assertEqual(out["items"][0]["refresh_token"], MASK)
        self.assertEqual(out["count"], 2)
        serialised = str(out)
        for secret in (FAKE_ACCESS, FAKE_PASSWORD, FAKE_REFRESH):
            self.assertNotIn(secret, serialised)

    def test_masks_sensitive_values_inside_strings(self) -> None:
        out = redaction_processor(None, "info", {"msg": f"GET /x?access_token={FAKE_ACCESS}"})
        self.assertNotIn(FAKE_ACCESS, str(out))


class FormatterTests(unittest.TestCase):
    def test_formatter_masks_record_and_exception(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(RedactingFormatter("%(levelname)s %(message)s"))
        logger = logging.getLogger("app.test.redaction")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.INFO)

        logger.info("login with password=%s", FAKE_PASSWORD)
        try:
            raise RuntimeError(f"Authorization: Bearer {FAKE_ACCESS}")
        except RuntimeError:
            logger.exception("failed")

        output = stream.getvalue()
        self.assertNotIn(FAKE_PASSWORD, output)
        self.assertNotIn(FAKE_ACCESS, output)
        self.assertIn(MASK, output)


class ConfigureLoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        root = logging.getLogger()
        original_handlers = list(root.handlers)
        original_level = root.level

        def restore() -> None:
            for handler in list(root.handlers):
                root.removeHandler(handler)
                handler.close()
            for handler in original_handlers:
                root.addHandler(handler)
            root.setLevel(original_level)

        self.addCleanup(restore)

    def test_trace_level_is_case_insensitive_and_maps_to_five(self) -> None:
        configure_logging(
            level="TRACE",
            log_file=self.root / "trace.log",
            max_bytes=1_048_576,
            file_count=2,
        )
        self.assertEqual(TRACE, 5)
        self.assertEqual(logging.getLevelName(TRACE), "TRACE")
        self.assertEqual(logging.getLogger().level, TRACE)
        self.assertEqual(logging.getLogger("app").level, TRACE)

    def test_reads_standalone_logging_environment(self) -> None:
        log_path = self.root / "nested" / "app.log"
        env = {
            "LOG_LEVEL": "DEBUG",
            "LOG_FILE": str(log_path),
            "LOG_FILE_MAX_MB": "3",
            "LOG_FILE_COUNT": "4",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            configure_logging()
        self.assertEqual(logging.getLogger().level, logging.DEBUG)
        handler = logging.getLogger().handlers[0]
        self.assertIsInstance(handler, logging.handlers.RotatingFileHandler)
        self.assertEqual(handler.maxBytes, 3 * 1024 * 1024)
        self.assertEqual(handler.backupCount, 3)
        self.assertTrue(log_path.parent.is_dir())
        self.assertTrue(log_path.exists())

    def test_defaults_to_ten_mb_and_five_files(self) -> None:
        log_path = self.root / "defaults.log"
        env = {"LOG_FILE": str(log_path)}
        with mock.patch.dict(os.environ, env, clear=False):
            for name in ("LOG_FILE_MAX_MB", "LOG_FILE_COUNT"):
                os.environ.pop(name, None)
            configure_logging()
        handler = logging.getLogger().handlers[0]
        self.assertEqual(handler.maxBytes, 10 * 1024 * 1024)
        self.assertEqual(handler.backupCount, 4)

    def test_without_log_file_uses_stderr_and_creates_no_file(self) -> None:
        with mock.patch.dict(os.environ, {"LOG_FILE": ""}, clear=False):
            configure_logging(level="info")
        root = logging.getLogger()
        self.assertEqual(len(root.handlers), 1)
        self.assertNotIsInstance(root.handlers[0], logging.FileHandler)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_file_logging_rotates_and_respects_max_bytes(self) -> None:
        log_path = self.root / "rotating.log"
        configure_logging(
            level="debug",
            log_file=log_path,
            max_bytes=1024,
            file_count=2,
        )
        logger = logging.getLogger("app.test.rotation")
        for index in range(200):
            logger.info("rotation entry %03d %s", index, "x" * 40)
        for handler in logging.getLogger().handlers:
            handler.flush()
        self.assertTrue(Path(f"{log_path}.1").exists())
        self.assertFalse(Path(f"{log_path}.2").exists())
        self.assertLessEqual(log_path.stat().st_size, 1024)

    def test_single_log_file_truncates_without_backups(self) -> None:
        log_path = self.root / "single.log"
        configure_logging(
            level="debug",
            log_file=log_path,
            max_bytes=512,
            file_count=1,
        )
        logger = logging.getLogger("app.test.single")
        for index in range(100):
            logger.info("single entry %03d %s", index, "y" * 40)
        for handler in logging.getLogger().handlers:
            handler.flush()
        self.assertFalse(Path(f"{log_path}.1").exists())
        self.assertLessEqual(log_path.stat().st_size, 512)

    def test_file_logging_redacts_sensitive_values(self) -> None:
        log_path = self.root / "redacted.log"
        configure_logging(level="info", log_file=log_path, file_count=2)
        logger = logging.getLogger("app.test.file_redaction")
        logger.info("login with password=%s", FAKE_PASSWORD)
        logger.info("Authorization: Bearer %s", FAKE_ACCESS)
        for handler in logging.getLogger().handlers:
            handler.flush()
        output = log_path.read_text(encoding="utf-8")
        self.assertNotIn(FAKE_PASSWORD, output)
        self.assertNotIn(FAKE_ACCESS, output)
        self.assertIn(MASK, output)


class CallLogDataLayerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.conn = db.connect(Path(self.temp.name) / "logs.sqlite3")
        migrate.run_migrations(self.conn)
        self.addCleanup(self.conn.close)

    def add_call(self, *, model="image-a", status="success", error=None, key="key-a", duration=100):
        record_call(
            self.conn, key_id=None, key_name=key,
            endpoint="/v1/images/generations", model=model, status=status,
            error_code=error, duration_ms=duration,
        )

    def test_summaries_empty_populated_and_top_errors_for_windows(self) -> None:
        self.assertEqual(
            summarize_calls(self.conn),
            {"hours": 24, "total": 0, "success": 0, "error": 0,
             "success_rate": 0.0, "avg_duration_ms": 0, "top_errors": ()},
        )
        self.add_call(status="success", duration=100)
        self.add_call(status="error", error="z_error", duration=300)
        self.add_call(status="error", error="a_error", duration=200)
        self.add_call(status="error", error="a_error", duration=400)
        summary = summarize_calls(self.conn, hours=24)
        self.assertEqual((summary["total"], summary["success"], summary["error"]), (4, 1, 3))
        self.assertEqual(summary["success_rate"], 25.0)
        self.assertEqual(summary["avg_duration_ms"], 250)
        self.assertEqual(summary["top_errors"], (("a_error", 2), ("z_error", 1)))
        self.assertEqual(summarize_calls(self.conn, hours=168)["total"], 4)
        self.conn.execute("UPDATE call_logs SET created_at = '2000-01-01T00:00:00.000000Z'")
        self.assertEqual(summarize_calls(self.conn, hours=24)["total"], 0)
        self.assertEqual(summarize_calls(self.conn, hours=168)["total"], 0)

    def test_filter_options_and_exact_call_filters(self) -> None:
        self.add_call(model="model-b", error="err_z", key="key-z")
        self.add_call(model="model-a", status="error", error="err_a", key="key-a")
        self.add_call(model="model-a", status="error", error="err_a", key="key-a")
        options = list_call_filter_options(self.conn)
        self.assertEqual(options["models"], ("model-a", "model-b"))
        self.assertEqual(options["error_codes"], ("err_a", "err_z"))
        self.assertEqual(options["key_names"], ("key-a", "key-z"))
        self.assertEqual(list_calls(self.conn, model="model-a")[1], 2)
        self.assertEqual(list_calls(self.conn, error_code="err_z")[1], 1)
        self.assertEqual(list_calls(self.conn, key_name=" key-a ")[1], 2)
        self.assertEqual(list_calls(self.conn, model="model-a", error_code="err_a", key_name="key-a")[1], 2)
        self.assertEqual(list_calls(self.conn, model="missing")[1], 0)


if __name__ == "__main__":
    unittest.main()
