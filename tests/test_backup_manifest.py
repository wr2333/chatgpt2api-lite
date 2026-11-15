"""备份清单与快照名/路径校验（纯逻辑，无文件 I/O）。"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from app.backup import models
from app.backup.models import (
    BackupError,
    DB_SNAPSHOT_PATH,
    FileEntry,
    FORMAT_NAME,
    FORMAT_VERSION,
    Manifest,
    manifest_to_bytes,
    parse_manifest,
    require_snapshot_name,
    validate_media_path,
    validate_relative_path,
)

MEDIA_PATH = "media/images/" + "1" * 32 + ".png"


def _payload(**overrides: object) -> dict:
    payload: dict[str, object] = {
        "format": FORMAT_NAME,
        "format_version": FORMAT_VERSION,
        "schema_version": 12,
        "created_at": "2026-01-01T00:00:00Z",
        "database": {"path": DB_SNAPSHOT_PATH, "size": 4096, "sha256": "a" * 64},
        "media": [{"path": MEDIA_PATH, "size": 3, "sha256": "b" * 64}],
    }
    payload.update(overrides)
    return payload


def _dump(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")


class ManifestParseTests(unittest.TestCase):
    def _assert_code(self, data: object, code: str = "manifest_invalid") -> None:
        with self.assertRaises(BackupError) as ctx:
            parse_manifest(data)
        self.assertEqual(ctx.exception.code, code)

    def test_roundtrip_is_stable(self) -> None:
        manifest = parse_manifest(_dump(_payload()))
        self.assertEqual(manifest.schema_version, 12)
        self.assertEqual(manifest.media_count, 1)
        self.assertEqual(parse_manifest(manifest_to_bytes(manifest)), manifest)

    def test_unknown_top_level_field_rejected(self) -> None:
        self._assert_code(_dump(_payload(extra="x")))

    def test_missing_field_rejected(self) -> None:
        payload = _payload()
        payload.pop("created_at")
        self._assert_code(_dump(payload))

    def test_duplicate_json_key_rejected(self) -> None:
        raw = (
            '{"format":"' + FORMAT_NAME + '","format":'
            '"' + FORMAT_NAME + '","format_version":1,"schema_version":7,'
            '"created_at":"2026-01-01T00:00:00Z",'
            '"database":{"path":"db/app.sqlite3","size":1,"sha256":"' + "a" * 64 + '"},'
            '"media":[]}'
        ).encode("utf-8")
        self._assert_code(raw)

    def test_wrong_format_name_rejected(self) -> None:
        self._assert_code(_dump(_payload(format="other-backup")))

    def test_future_format_version_rejected(self) -> None:
        self._assert_code(
            _dump(_payload(format_version=FORMAT_VERSION + 1)),
            "unsupported_format_version",
        )

    def test_bool_is_not_an_integer(self) -> None:
        self._assert_code(_dump(_payload(schema_version=True)))
        self._assert_code(
            _dump(
                _payload(
                    media=[{"path": MEDIA_PATH, "size": True, "sha256": "b" * 64}]
                )
            )
        )

    def test_bad_schema_and_timestamp_rejected(self) -> None:
        self._assert_code(_dump(_payload(schema_version=0)))
        self._assert_code(_dump(_payload(created_at="2026-01-01 00:00:00")))
        self._assert_code(_dump(_payload(created_at="2026-13-01T00:00:00Z")))

    def test_bad_checksum_and_size_rejected(self) -> None:
        self._assert_code(
            _dump(
                _payload(
                    database={"path": DB_SNAPSHOT_PATH, "size": 1, "sha256": "A" * 64}
                )
            )
        )
        self._assert_code(
            _dump(
                _payload(
                    media=[{"path": MEDIA_PATH, "size": -1, "sha256": "b" * 64}]
                )
            )
        )

    def test_database_path_must_be_fixed(self) -> None:
        self._assert_code(
            _dump(
                _payload(
                    database={"path": "db/other.sqlite3", "size": 1, "sha256": "a" * 64}
                )
            )
        )

    def test_media_path_traversal_and_tmp_rejected(self) -> None:
        for path in (
            "media/../app.sqlite3",
            "/media/images/x.png",
            "media\\images\\x.png",
            "media/tmp/staged.bin",
            "media/.hidden/x.png",
            "media/images/" + "1" * 32 + ".png/../x",
            "db/app.sqlite3",
            "media",
        ):
            with self.subTest(path=path):
                self._assert_code(
                    _dump(
                        _payload(
                            media=[{"path": path, "size": 1, "sha256": "b" * 64}]
                        )
                    )
                )

    def test_media_entries_must_be_sorted_and_unique(self) -> None:
        second = "media/images/" + "2" * 32 + ".png"
        self._assert_code(
            _dump(
                _payload(
                    media=[
                        {"path": second, "size": 1, "sha256": "b" * 64},
                        {"path": MEDIA_PATH, "size": 1, "sha256": "b" * 64},
                    ]
                )
            )
        )
        self._assert_code(
            _dump(
                _payload(
                    media=[
                        {"path": MEDIA_PATH, "size": 1, "sha256": "b" * 64},
                        {"path": MEDIA_PATH, "size": 1, "sha256": "b" * 64},
                    ]
                )
            )
        )

    def test_oversized_manifest_rejected(self) -> None:
        self._assert_code(b"x" * (models.MAX_MANIFEST_BYTES + 1))

    def test_non_bytes_rejected(self) -> None:
        self._assert_code("{}")
        self._assert_code(None)

    def test_manifest_media_tuple_required(self) -> None:
        entry = FileEntry(path=MEDIA_PATH, size=1, sha256="b" * 64)
        with self.assertRaises(BackupError):
            Manifest(
                format_version=FORMAT_VERSION,
                schema_version=12,
                created_at="2026-01-01T00:00:00Z",
                database=FileEntry(path=DB_SNAPSHOT_PATH, size=1, sha256="a" * 64),
                media=[entry],  # type: ignore[arg-type]
            )


class SnapshotNameTests(unittest.TestCase):
    def test_valid_names(self) -> None:
        for name in (
            "snapshot-20260101T000000Z-0123abcd",
            "rollback-20260101T235959Z-deadbeef",
        ):
            self.assertEqual(require_snapshot_name(name), name)

    def test_invalid_names_rejected(self) -> None:
        for name in (
            "",
            ".",
            "..",
            "../snapshot-20260101T000000Z-0123abcd",
            "/snapshot-20260101T000000Z-0123abcd",
            "snapshot-20260101T000000Z-0123abcd/../x",
            "snapshot-20260101T000000Z-0123ABCd",
            "snapshot-20260101T000000Z",
            "other-20260101T000000Z-0123abcd",
            "snapshot-20260101T000000Z-0123abcd\x00",
            None,
            123,
        ):
            with self.subTest(name=name):
                with self.assertRaises(BackupError) as ctx:
                    require_snapshot_name(name)
                self.assertEqual(ctx.exception.code, "invalid_snapshot_name")

    def test_snapshot_stamp_is_utc(self) -> None:
        moment = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        self.assertEqual(models.format_snapshot_stamp(moment), "20260102T030405Z")
        self.assertEqual(models.format_utc(moment), "2026-01-02T03:04:05Z")


class RelativePathTests(unittest.TestCase):
    def test_relative_path_rules(self) -> None:
        self.assertEqual(validate_relative_path("db/app.sqlite3"), "db/app.sqlite3")
        self.assertEqual(validate_media_path(MEDIA_PATH), MEDIA_PATH)
        for bad in (
            "",
            "single",
            "/abs/x",
            "a/../b",
            "a//b",
            "a\\b",
            "a/\x00b",
            "a/.hidden",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(BackupError):
                    validate_relative_path(bad)


if __name__ == "__main__":
    unittest.main()
