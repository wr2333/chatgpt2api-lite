from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path

from app.config import (
    ConfigError,
    Paths,
    Settings,
    parse_public_base_url,
    positive_int,
)
from tests.support import env_for, settings_for


class PublicBaseUrlTests(unittest.TestCase):
    def test_accepts_https_origin_and_strips_trailing_slash(self) -> None:
        self.assertEqual(parse_public_base_url("https://api.example.test/"), "https://api.example.test")
        self.assertEqual(
            parse_public_base_url("https://api.example.test/gw/"),
            "https://api.example.test/gw",
        )

    def test_rejects_non_https(self) -> None:
        for raw in ("http://api.example.test", "ftp://api.example.test", "api.example.test"):
            with self.assertRaises(ConfigError):
                parse_public_base_url(raw)

    def test_rejects_query_and_fragment(self) -> None:
        for raw in (
            "https://api.example.test/?a=1",
            "https://api.example.test/#frag",
            "https://api.example.test/gw?token=abc",
        ):
            with self.assertRaises(ConfigError):
                parse_public_base_url(raw)

    def test_rejects_missing_host_or_userinfo(self) -> None:
        for raw in ("https://", "https:///path", "https://user:pw@api.example.test"):
            with self.assertRaises(ConfigError):
                parse_public_base_url(raw)

    def test_rejects_blank(self) -> None:
        with self.assertRaises(ConfigError):
            parse_public_base_url(None)
        with self.assertRaises(ConfigError):
            parse_public_base_url("   ")

    def test_error_message_never_echoes_value(self) -> None:
        marker = "zzz-should-not-appear"
        with self.assertRaises(ConfigError) as ctx:
            parse_public_base_url(f"http://{marker}.example.test")
        self.assertNotIn(marker, str(ctx.exception))


class PositiveIntTests(unittest.TestCase):
    def test_default_when_missing_or_blank(self) -> None:
        self.assertEqual(positive_int({}, "MAX_BODY_BYTES", 42), 42)
        self.assertEqual(positive_int({"MAX_BODY_BYTES": "  "}, "MAX_BODY_BYTES", 42), 42)

    def test_parses_positive(self) -> None:
        self.assertEqual(positive_int({"APP_UID": "10001"}, "APP_UID", 1), 10001)

    def test_rejects_non_positive_or_non_numeric(self) -> None:
        for raw in ("0", "-1", "abc", "1.5", "1e3", "+2", "0x10"):
            with self.assertRaises(ConfigError):
                positive_int({"APP_GID": raw}, "APP_GID", 1)


class PathsTests(unittest.TestCase):
    def test_defaults_under_data(self) -> None:
        paths = Paths.from_environment({})
        self.assertEqual(paths.data_dir, Path("/data"))
        self.assertEqual(paths.db_dir, Path("/data/db"))
        self.assertEqual(paths.media_dir, Path("/data/media"))
        self.assertEqual(paths.media_tmp_dir, Path("/data/media/tmp"))
        self.assertEqual(paths.config_dir, Path("/data/config"))
        self.assertEqual(paths.secrets_dir, Path("/data/secrets"))
        self.assertEqual(paths.backup_dir, Path("/data/backup"))
        self.assertEqual(paths.db_path, Path("/data/db/app.sqlite3"))

    def test_app_data_dir_override(self) -> None:
        paths = Paths.from_environment({"APP_DATA_DIR": "/tmp/c2a-test"})
        self.assertEqual(paths.db_dir, Path("/tmp/c2a-test/db"))
        self.assertEqual(paths.media_tmp_dir, Path("/tmp/c2a-test/media/tmp"))

    def test_required_and_writable_dirs(self) -> None:
        paths = Paths.from_environment({})
        self.assertIn(paths.secrets_dir, paths.required_dirs())
        self.assertNotIn(paths.secrets_dir, paths.writable_dirs())
        for directory in (paths.media_dir, paths.media_tmp_dir, paths.db_dir):
            self.assertIn(directory, paths.writable_dirs())


class SettingsTests(unittest.TestCase):
    def test_builds_from_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = settings_for(Path(tmp))
            self.assertEqual(settings.base_url, "https://api.example.test")
            self.assertEqual(settings.max_body_bytes, 1024)
            self.assertEqual(settings.result_max_bytes, 512)
            self.assertEqual(settings.app_uid, 10001)
            self.assertEqual(settings.app_gid, 10001)
            self.assertEqual(settings.paths.data_dir, Path(tmp) / "data")

    def test_defaults_for_limits_and_ids(self) -> None:
        env = {"PUBLIC_BASE_URL": "https://api.example.test", "APP_DATA_DIR": "/tmp/x"}
        settings = Settings.from_environment(env)
        self.assertEqual(settings.max_body_bytes, 26_214_400)
        self.assertEqual(settings.result_max_bytes, 8_388_608)
        self.assertEqual(settings.app_uid, 10_001)
        self.assertEqual(settings.app_gid, 10_001)

    def test_refresh_account_interval_defaults(self) -> None:
        env = {"PUBLIC_BASE_URL": "https://api.example.test", "APP_DATA_DIR": "/tmp/x"}
        settings = Settings.from_environment(env)
        self.assertEqual(settings.refresh_account_interval_minutes, 30)
        # dataclass 默认保持关闭，方便测试直接构造。
        defaults = {field.name: field.default for field in dataclasses.fields(Settings)}
        self.assertEqual(defaults["refresh_account_interval_minutes"], 0)
        zero = Settings.from_environment(
            {**env, "REFRESH_ACCOUNT_INTERVAL_MINUTES": "0"}
        )
        self.assertEqual(zero.refresh_account_interval_minutes, 0)
        for raw in ("1441", "-1"):
            with self.subTest(raw=raw):
                with self.assertRaises(ConfigError):
                    Settings.from_environment(
                        {**env, "REFRESH_ACCOUNT_INTERVAL_MINUTES": raw}
                    )

    def test_requires_public_base_url(self) -> None:
        with self.assertRaises(ConfigError):
            Settings.from_environment({"APP_DATA_DIR": "/tmp/x"})

    def test_invalid_number_is_rejected_without_echo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError) as ctx:
                Settings.from_environment(env_for(Path(tmp), MAX_BODY_BYTES="leak-me"))
            self.assertNotIn("leak-me", str(ctx.exception))

    def test_settings_has_no_request_derived_host_field(self) -> None:
        # PUBLIC_BASE_URL 只来自环境变量；Settings 不含 host/forwarded 之类字段
        names = {f.name for f in dataclasses.fields(Settings)}
        self.assertEqual(
            names,
            {
                "base_url",
                "max_body_bytes",
                "result_max_bytes",
                "app_uid",
                "app_gid",
                "paths",
                "upstream_proxy",
                "upstream_impersonate",
                "upstream_model",
                "upstream_timeout_seconds",
                "upstream_poll_timeout_seconds",
                "upstream_max_attempts",
                "upstream_remove_conversation",
                "upstream_verify_tls",
                "upstream_client_version",
                "upstream_client_build_number",
                "upstream_oauth_client_id",
                "refresh_account_interval_minutes",
                "refresh_account_batch",
                "refresh_token_keepalive_days",
                "image_account_concurrency",
                "media_cleanup_interval_minutes",
            },
        )
        self.assertNotIn("host", names)
        self.assertNotIn("forwarded_for", names)


if __name__ == "__main__":
    unittest.main()
