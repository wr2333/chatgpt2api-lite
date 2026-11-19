from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.standalone import (
    StandaloneConfigError,
    apply_environment,
    executable_dir,
    load_config,
)


class StandaloneConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "config.json"

    def write_config(self, **changes: object) -> None:
        value = {"public_base_url": "https://example.test", **changes}
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def test_defaults_and_relative_data_dir(self) -> None:
        self.write_config()
        config = load_config(self.path, {})
        self.assertEqual(config.data_dir, self.root / "data")
        self.assertEqual((config.host, config.port, config.log_level), ("127.0.0.1", 8080, "info"))
        self.assertEqual(config.log_file_max_bytes, 10_485_760)

    def test_environment_setdefault_and_empty_proxy(self) -> None:
        self.write_config(upstream_proxy="")
        config = load_config(self.path, {})
        env = {"APP_DATA_DIR": "existing", "PUBLIC_BASE_URL": "https://existing.test"}
        apply_environment(config, env)
        self.assertEqual(env["APP_DATA_DIR"], "existing")
        self.assertEqual(env["PUBLIC_BASE_URL"], "https://existing.test")
        self.assertNotIn("UPSTREAM_PROXY", env)

    def test_nonempty_proxy_setdefault(self) -> None:
        self.write_config(upstream_proxy="https://proxy.test")
        env: dict[str, str] = {}
        apply_environment(load_config(self.path, {}), env)
        self.assertEqual(env["UPSTREAM_PROXY"], "https://proxy.test")

    def test_apply_environment_injects_logging_settings(self) -> None:
        self.write_config(log_level="DEBUG", log_file_max_bytes=2_097_152)
        env: dict[str, str] = {}
        apply_environment(load_config(self.path, {}), env)
        self.assertEqual(env["LOG_LEVEL"], "debug")
        self.assertEqual(env["LOG_FILE"], str(self.root / "data" / "app.log"))
        self.assertEqual(env["LOG_FILE_MAX_BYTES"], "2097152")

    def test_log_file_max_bytes_bounds(self) -> None:
        for value in (1_048_576, 1_073_741_824):
            with self.subTest(value=value):
                self.write_config(log_file_max_bytes=value)
                self.assertEqual(load_config(self.path, {}).log_file_max_bytes, value)

    def test_invalid_log_file_max_bytes(self) -> None:
        for value in (
            0,
            1_048_575,
            1_073_741_825,
            -1,
            True,
            False,
            "10485760",
            10.5,
            None,
        ):
            with self.subTest(value=value):
                self.write_config(log_file_max_bytes=value)
                with self.assertRaises(StandaloneConfigError):
                    load_config(self.path, {})

    def test_invalid_urls_and_empty_url(self) -> None:
        for url in ("http://example.test", ""):
            with self.subTest(url=url):
                self.write_config(public_base_url=url)
                with self.assertRaises(StandaloneConfigError):
                    load_config(self.path, {})

    def test_missing_config(self) -> None:
        with self.assertRaises(StandaloneConfigError):
            load_config(self.root / "missing.json", {})

    def test_invalid_port(self) -> None:
        for port in (0, 65536, True, "8080"):
            with self.subTest(port=port):
                self.write_config(port=port)
                with self.assertRaises(StandaloneConfigError):
                    load_config(self.path, {})

    def test_invalid_data_dir_and_log_level(self) -> None:
        for changes in (
            {"data_dir": ""},
            {"data_dir": "   "},
            {"log_level": "verbose"},
            {"host": 123},
            {"public_base_url": 123},
        ):
            with self.subTest(changes=changes):
                self.write_config(**changes)
                with self.assertRaises(StandaloneConfigError):
                    load_config(self.path, {})

    def test_frozen_executable_dir_is_binary_parent(self) -> None:
        binary = self.root / "chatgpt2api-lite"
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            sys, "executable", str(binary)
        ):
            self.assertEqual(executable_dir(), self.root.resolve())


if __name__ == "__main__":
    unittest.main()
