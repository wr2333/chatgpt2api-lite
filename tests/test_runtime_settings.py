"""运行参数（Phase 5A）fake-only 测试：默认/严格类型/原子写/包边界。

全部使用临时内存 SQLite 与固定假数据；不访问网络、不读凭据目录、不跑
全量测试、不新增迁移（``settings`` 表按 0001 的列形状在测试内建）。
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from app.runtime_settings import repository
from app.runtime_settings.models import (
    INVALID_RUNTIME_SETTINGS,
    RUNTIME_FORM_FIELDS,
    RUNTIME_SETTING_KEYS,
    RUNTIME_SETTING_SPECS,
    RuntimeSettingsError,
    decode_runtime_settings,
    encode_runtime_settings,
    encode_runtime_value,
    parse_form_settings,
)
from app.runtime_settings.service import RuntimeSettingsService

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "app" / "runtime_settings"

EXPECTED_KEYS = (
    "queue.max_concurrency",
    "queue.capacity",
    "queue.max_wait_seconds",
    "queue.retry_after_seconds",
    "media.retention_days",
    "media.url_ttl_seconds",
    "media.min_free_ratio",
    "media.min_free_bytes",
)

DEFAULTS = {
    "queue.max_concurrency": 1,
    "queue.capacity": 10,
    "queue.max_wait_seconds": 300,
    "queue.retry_after_seconds": 5,
    "media.retention_days": 30,
    "media.url_ttl_seconds": 600,
    "media.min_free_ratio": Decimal("0.10"),
    "media.min_free_bytes": 1_073_741_824,
}

CREATE_SETTINGS = """
CREATE TABLE settings (
    key        TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
)
"""

CREATE_AUDIT = """
CREATE TABLE audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target_ref TEXT,
    ip         TEXT,
    created_at TEXT NOT NULL
)
"""


def form_payload(**overrides: str) -> dict[str, str]:
    """由内置默认构造 8 字段表单文本（比例用 UI 文本）。"""
    payload = {
        spec.form_name: (
            str(spec.default)
            if spec.kind == "int"
            else format(Decimal(spec.default), "f")
        )
        for spec in RUNTIME_SETTING_SPECS
    }
    payload.update(overrides)
    return payload


class RuntimeSettingsModelTests(unittest.TestCase):
    def test_fixed_whitelist_keys_form_fields_and_defaults(self) -> None:
        self.assertEqual(RUNTIME_SETTING_KEYS, EXPECTED_KEYS)
        self.assertEqual(len(RUNTIME_SETTING_KEYS), 8)
        self.assertEqual(len(set(RUNTIME_SETTING_KEYS)), 8)
        self.assertEqual(
            RUNTIME_FORM_FIELDS,
            (
                "queue_max_concurrency",
                "queue_capacity",
                "queue_max_wait_seconds",
                "queue_retry_after_seconds",
                "media_retention_days",
                "media_url_ttl_seconds",
                "media_min_free_ratio",
                "media_min_free_bytes",
            ),
        )
        for spec in RUNTIME_SETTING_SPECS:
            self.assertEqual(spec.default, DEFAULTS[spec.key], msg=spec.key)
        self.assertEqual(
            [(s.minimum, s.maximum) for s in RUNTIME_SETTING_SPECS],
            [
                (1, 4),
                (1, 10_000),
                (1, 86_400),
                (1, 3_600),
                (1, 3_650),
                (60, 3_600),
                (Decimal("0.01"), Decimal("0.99")),
                (1_048_576, 1_099_511_627_776),
            ],
        )
        self.assertEqual(INVALID_RUNTIME_SETTINGS, "设置值无效")

    def test_missing_rows_fall_back_to_defaults(self) -> None:
        snapshot = decode_runtime_settings({})
        self.assertEqual(snapshot.saved_keys, frozenset())
        for spec in RUNTIME_SETTING_SPECS:
            self.assertEqual(getattr(snapshot.values, spec.form_name), spec.default)
        self.assertEqual(repr(snapshot), "RuntimeSettingsSnapshot()")
        self.assertEqual(repr(snapshot.values), "RuntimeSettings()")

    def test_unknown_rows_are_ignored(self) -> None:
        snapshot = decode_runtime_settings(
            {
                "unknown.key": "{not-json",
                "queue.capacity": "42",
                "model.alias": '{"a":1}',
            }
        )
        self.assertEqual(snapshot.values.queue_capacity, 42)
        self.assertEqual(snapshot.values.queue_max_concurrency, 1)
        self.assertEqual(snapshot.saved_keys, frozenset({"queue.capacity"}))

    def test_valid_overrides_decode_with_strict_types(self) -> None:
        snapshot = decode_runtime_settings(
            {
                "queue.max_concurrency": "4",
                "queue.capacity": "10000",
                "queue.max_wait_seconds": "86400",
                "queue.retry_after_seconds": "3600",
                "media.retention_days": "3650",
                "media.url_ttl_seconds": "60",
                "media.min_free_ratio": "0.99",
                "media.min_free_bytes": "1048576",
            }
        )
        self.assertEqual(snapshot.values.queue_max_concurrency, 4)
        self.assertEqual(snapshot.values.queue_capacity, 10_000)
        self.assertEqual(snapshot.values.queue_max_wait_seconds, 86_400)
        self.assertEqual(snapshot.values.queue_retry_after_seconds, 3_600)
        self.assertEqual(snapshot.values.media_retention_days, 3_650)
        self.assertEqual(snapshot.values.media_url_ttl_seconds, 60)
        self.assertEqual(snapshot.values.media_min_free_ratio, Decimal("0.99"))
        self.assertEqual(snapshot.values.media_min_free_bytes, 1_048_576)
        self.assertEqual(snapshot.saved_keys, frozenset(EXPECTED_KEYS))

    def test_every_int_key_rejects_non_int_json_and_bool(self) -> None:
        for spec in RUNTIME_SETTING_SPECS:
            if spec.kind != "int":
                continue
            for raw in (
                "true",
                "false",
                '"5"',
                "null",
                "[]",
                "{}",
                "1.0",
                "1.5",
                "NaN",
                "Infinity",
                "-Infinity",
                "1e3",
                '{"v":1}',
            ):
                with self.subTest(key=spec.key, raw=raw):
                    with self.assertRaises(RuntimeSettingsError) as caught:
                        decode_runtime_settings({spec.key: raw})
                    self.assertNotIn(raw, str(caught.exception))
                    self.assertEqual(str(caught.exception), INVALID_RUNTIME_SETTINGS)

    def test_every_int_key_enforces_bounds_and_invalid_json(self) -> None:
        for spec in RUNTIME_SETTING_SPECS:
            if spec.kind != "int":
                continue
            accepted = decode_runtime_settings(
                {spec.key: str(spec.minimum)}
            ).values
            self.assertEqual(getattr(accepted, spec.form_name), spec.minimum)
            accepted = decode_runtime_settings(
                {spec.key: str(spec.maximum)}
            ).values
            self.assertEqual(getattr(accepted, spec.form_name), spec.maximum)
            for raw in (
                str(spec.minimum - 1),
                str(spec.maximum + 1),
                "-1",
                "0",
                "{",
                "",
            ):
                with self.subTest(key=spec.key, raw=raw):
                    with self.assertRaises(RuntimeSettingsError):
                        decode_runtime_settings({spec.key: raw})

    def test_ratio_rejects_wrong_types_and_nonfinite(self) -> None:
        for raw in (
            "true",
            "false",
            '"0.5"',
            "null",
            "[]",
            "{}",
            "NaN",
            "Infinity",
            "-Infinity",
            "0.001",
            "1",
            "1.0",
            "0.10.1",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(RuntimeSettingsError):
                    decode_runtime_settings({"media.min_free_ratio": raw})
        for raw, expected in (("0.01", Decimal("0.01")), ("0.99", Decimal("0.99"))):
            snapshot = decode_runtime_settings({"media.min_free_ratio": raw})
            self.assertEqual(snapshot.values.media_min_free_ratio, expected)

    def test_ui_parser_accepts_only_strict_ascii_decimals(self) -> None:
        values = parse_form_settings(
            form_payload(
                queue_max_concurrency="4",
                queue_capacity="0010",
                queue_max_wait_seconds="86400",
                queue_retry_after_seconds="1",
                media_retention_days="3650",
                media_url_ttl_seconds="60",
                media_min_free_ratio="0.10",
                media_min_free_bytes="1048576",
            )
        )
        self.assertEqual(values.queue_max_concurrency, 4)
        self.assertEqual(values.queue_capacity, 10)
        self.assertEqual(values.media_min_free_ratio, Decimal("0.10"))

    def test_ui_parser_rejects_whitespace_sign_exponent_and_symbols(self) -> None:
        bad_values = (
            "",
            " ",
            " 1",
            "1 ",
            "\t1",
            "+1",
            "-1",
            "1.0",
            "1e3",
            "1E3",
            "0x10",
            "1_0",
            "1,0",
            "²",
            "١٢",
            "１",
            ".5",
            "1.",
            "9" * 25,
        )
        for raw in bad_values:
            with self.subTest(raw=raw):
                with self.assertRaises(RuntimeSettingsError) as caught:
                    parse_form_settings(form_payload(queue_capacity=raw))
                self.assertNotIn(raw or "<empty>", str(caught.exception))

    def test_ui_parser_ratio_bounds_and_whitespace(self) -> None:
        for raw in ("0.01", "0.99", "0.990", "0.5", "00.5"):
            with self.subTest(raw=raw):
                self.assertIsInstance(
                    parse_form_settings(
                        form_payload(media_min_free_ratio=raw)
                    ).media_min_free_ratio,
                    Decimal,
                )
        for raw in (
            "0.001",
            "1",
            "1.00",
            "0",
            " 0.5",
            "0.5 ",
            "+0.5",
            "-0.5",
            "5e-1",
            "0.5.0",
            "",
            "1" * 25 + ".0",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(RuntimeSettingsError):
                    parse_form_settings(form_payload(media_min_free_ratio=raw))

    def test_ui_parser_requires_all_fields_and_rejects_unknown(self) -> None:
        payload = form_payload()
        for name in RUNTIME_FORM_FIELDS:
            missing = dict(payload)
            del missing[name]
            with self.subTest(missing=name):
                with self.assertRaises(RuntimeSettingsError):
                    parse_form_settings(missing)
        extra = dict(payload)
        extra["queue.arbitrary"] = "1"
        with self.assertRaises(RuntimeSettingsError):
            parse_form_settings(extra)
        not_mapping: object = [("queue_capacity", "1")]
        with self.assertRaises(RuntimeSettingsError):
            parse_form_settings(not_mapping)  # type: ignore[arg-type]
        with self.assertRaises(RuntimeSettingsError):
            parse_form_settings({**payload, "queue_capacity": 10})  # type: ignore[dict-item]

    def test_serialization_is_canonical_json_numbers(self) -> None:
        self.assertEqual(encode_runtime_value("queue.capacity", 10), "10")
        self.assertEqual(
            encode_runtime_value("media.min_free_ratio", Decimal("0.50")),
            "0.5",
        )
        self.assertEqual(
            encode_runtime_value("media.min_free_ratio", Decimal("0.10")),
            "0.1",
        )
        with self.assertRaises(RuntimeSettingsError):
            encode_runtime_value("queue.capacity", True)
        with self.assertRaises(RuntimeSettingsError):
            encode_runtime_value("unknown.key", 1)
        values = parse_form_settings(form_payload())
        encoded = encode_runtime_settings(values)
        self.assertEqual(tuple(encoded), EXPECTED_KEYS)
        self.assertTrue(all(json.loads(raw) is not None for raw in encoded.values()))


class RuntimeSettingsServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(
            ":memory:", isolation_level=None, check_same_thread=True
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(CREATE_SETTINGS)
        self.conn.execute(CREATE_AUDIT)
        self.addCleanup(self.conn.close)
        self.service = RuntimeSettingsService(self.conn)

    def _rows(self) -> dict[str, str]:
        return {
            str(row["key"]): str(row["value_json"])
            for row in self.conn.execute(
                "SELECT key, value_json FROM settings ORDER BY key"
            )
        }

    def _audit_count(self) -> int:
        return int(
            self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        )

    def test_constructor_rejects_missing_connection(self) -> None:
        with self.assertRaises(ValueError):
            RuntimeSettingsService(None)  # type: ignore[arg-type]

    def test_resolve_is_read_only_and_uses_defaults(self) -> None:
        snapshot = self.service.snapshot()
        self.assertEqual(snapshot.saved_keys, frozenset())
        self.assertEqual(self._rows(), {})
        self.assertEqual(self._audit_count(), 0)
        self.assertEqual(self.service.resolve(), snapshot.values)
        self.assertFalse(self.conn.in_transaction)

    def test_update_writes_exactly_fixed_eight_rows(self) -> None:
        values = self.service.update(form_payload(queue_capacity="42"))
        self.assertEqual(values.queue_capacity, 42)
        rows = self._rows()
        self.assertEqual(tuple(sorted(rows)), tuple(sorted(EXPECTED_KEYS)))
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows["queue.capacity"], "42")
        self.assertEqual(rows["media.min_free_ratio"], "0.1")
        self.assertEqual(self._audit_count(), 0)
        self.assertFalse(self.conn.in_transaction)
        timestamps = {
            str(row["updated_at"])
            for row in self.conn.execute("SELECT updated_at FROM settings")
        }
        self.assertEqual(len(timestamps), 1)
        self.assertRegex(timestamps.pop(), r"^\d{4}-\d{2}-\d{2}T.+Z$")

    def test_update_replaces_existing_saved_values(self) -> None:
        self.service.update(form_payload(queue_capacity="7"))
        self.service.update(form_payload(queue_capacity="8"))
        self.assertEqual(self._rows()["queue.capacity"], "8")
        self.assertEqual(len(self._rows()), 8)
        self.assertFalse(self.conn.in_transaction)

    def test_invalid_input_writes_nothing_and_keeps_previous_rows(self) -> None:
        self.service.update(form_payload())
        before = self._rows()
        for raw in ("", "x", "10001", " 5", "-1"):
            with self.subTest(raw=raw):
                with self.assertRaises(RuntimeSettingsError):
                    self.service.update(form_payload(queue_capacity=raw))
                self.assertEqual(self._rows(), before)
        # 缺字段与未知字段同样在开启事务前失败。
        payload = form_payload()
        del payload["media_min_free_ratio"]
        with self.assertRaises(RuntimeSettingsError):
            self.service.update(payload)
        self.assertEqual(self._rows(), before)
        self.assertFalse(self.conn.in_transaction)

    def test_sql_error_rolls_back_without_partial_rows(self) -> None:
        calls = {"count": 0}
        original = repository.upsert_runtime_row

        def flaky(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 5:
                raise sqlite3.OperationalError("simulated failure")
            return original(*args, **kwargs)

        with mock.patch.object(repository, "upsert_runtime_row", flaky):
            with self.assertRaises(sqlite3.OperationalError):
                self.service.update(form_payload())
        self.assertEqual(self._rows(), {})
        self.assertFalse(self.conn.in_transaction)

    def test_nested_update_uses_savepoint_and_outer_rollback_wins(self) -> None:
        self.conn.execute("BEGIN")
        self.service.update(form_payload(queue_capacity="3"))
        self.assertEqual(len(self._rows()), 8)
        self.conn.execute("ROLLBACK")
        self.assertEqual(self._rows(), {})
        self.assertFalse(self.conn.in_transaction)

    def test_update_uses_single_explicit_transaction(self) -> None:
        statements: list[str] = []
        self.conn.set_trace_callback(statements.append)
        self.service.update(form_payload())
        self.conn.set_trace_callback(None)
        upper = [text.strip().upper() for text in statements]
        self.assertIn("BEGIN IMMEDIATE", upper)
        self.assertIn("COMMIT", upper)
        self.assertNotIn("ROLLBACK", upper)
        self.assertEqual(
            sum(1 for text in upper if text.startswith("INSERT INTO SETTINGS")), 8
        )

    def test_invalid_saved_rows_fail_closed_for_every_key(self) -> None:
        for spec in RUNTIME_SETTING_SPECS:
            with self.subTest(key=spec.key):
                self.conn.execute("DELETE FROM settings")
                self.conn.execute(
                    "INSERT INTO settings (key, value_json, updated_at) "
                    "VALUES (?, ?, ?)",
                    (spec.key, "{broken", "2025-01-01T00:00:00.000000Z"),
                )
                with self.assertRaises(RuntimeSettingsError) as caught:
                    self.service.resolve()
                self.assertEqual(str(caught.exception), INVALID_RUNTIME_SETTINGS)
                self.assertNotIn("{broken", str(caught.exception))


class RuntimeSettingsBoundaryTests(unittest.TestCase):
    def _sources(self) -> dict[str, str]:
        return {
            name: (PACKAGE_DIR / name).read_text(encoding="utf-8")
            for name in ("__init__.py", "models.py", "repository.py", "service.py")
        }

    def test_package_is_declared_and_files_exist(self) -> None:
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"app.runtime_settings"', pyproject)
        self.assertEqual(
            sorted(path.name for path in PACKAGE_DIR.glob("*.py")),
            ["__init__.py", "models.py", "repository.py", "service.py"],
        )

    def test_package_has_no_forbidden_dependencies(self) -> None:
        forbidden = (
            "fastapi",
            "starlette",
            "httpx",
            "requests",
            "urllib",
            "socket",
            "aiohttp",
            "logging",
            "print(",
            "open(",
            "accountFile",
            "FieldCipher",
            "app.admin",
            "app.accounts",
            "app.api",
            "subprocess",
            "threading",
            "asyncio",
        )
        for name, source in self._sources().items():
            for item in forbidden:
                with self.subTest(file=name, forbidden=item):
                    self.assertNotIn(item, source)

    def test_repository_has_only_fixed_sql_and_no_transactions(self) -> None:
        source = self._sources()["repository.py"]
        self.assertIn("SELECT key, value_json FROM settings", source)
        self.assertIn("ON CONFLICT(key) DO UPDATE", source)
        self.assertIn("WHERE key IN (", source)
        for banned in (
            "BEGIN",
            "COMMIT",
            "ROLLBACK",
            "SAVEPOINT",
            "audit_log",
            "f\"SELECT",
            "f'SELECT",
            "%s",
        ):
            self.assertNotIn(banned, source)
        self.assertNotIn("+ key", source)
        self.assertNotIn(".format(", source)

    def test_service_writes_atomically_and_has_no_audit(self) -> None:
        source = self._sources()["service.py"]
        self.assertIn("BEGIN IMMEDIATE", source)
        self.assertIn("SAVEPOINT", source)
        self.assertIn("parse_form_settings(payload)", source)
        self.assertLess(
            source.index("parse_form_settings(payload)"),
            source.index("with self._transaction():"),
        )
        for banned in ("audit_log", "INSERT INTO audit", "logging", "print("):
            self.assertNotIn(banned, source)

    def test_models_define_fixed_keys_and_safe_repr(self) -> None:
        source = self._sources()["models.py"]
        for key in EXPECTED_KEYS:
            self.assertIn(f'key="{key}"', source)
        self.assertIn('return "RuntimeSettings()"', source)
        self.assertIn('return "RuntimeSettingsSnapshot()"', source)
        self.assertIn('raise _fail()', source)
        for banned in ("audit_log", "logging", "print(", "open("):
            self.assertNotIn(banned, source)


if __name__ == "__main__":
    unittest.main()
