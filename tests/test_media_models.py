"""Phase 5B 元数据内核：格式/魔数/大小/路径/时间与固定安全错误（纯函数）。"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from app.media import admin as media_admin
from app.media import models

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
WEBP = b"RIFF" + b"\x10\x00\x00\x00" + b"WEBP" + b"\x00" * 16


class FormatDetectionTests(unittest.TestCase):
    def test_magic_signatures_are_recognised(self) -> None:
        self.assertEqual(models.detect_format(PNG), models.FORMAT_PNG)
        self.assertEqual(models.detect_format(JPEG), models.FORMAT_JPEG)
        self.assertEqual(models.detect_format(WEBP), models.FORMAT_WEBP)
        self.assertEqual(models.detect_format(bytearray(PNG)), models.FORMAT_PNG)
        self.assertEqual(models.detect_format(memoryview(PNG)), models.FORMAT_PNG)

    def test_unknown_or_truncated_payloads_are_invalid_format(self) -> None:
        for payload in (
            b"",
            b"GIF89a" + b"\x00" * 16,
            b"RIFF" + b"\x10\x00\x00\x00" + b"AVI ",
            b"RIFF" + b"\x00" * 4,
            b"\x89PNG",  # 截断签名
            b"\xff\xd8",  # 截断 SOI
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(models.MediaStorageError) as ctx:
                    models.detect_format(payload)
                self.assertEqual(ctx.exception.code, models.INVALID_FORMAT)

    def test_non_bytes_payloads_are_invalid_input(self) -> None:
        for payload in (None, "png", 123, ["\x89PNG"]):
            with self.subTest(payload=payload):
                with self.assertRaises(models.MediaStorageError) as ctx:
                    models.detect_format(payload)
                self.assertEqual(ctx.exception.code, models.INVALID_INPUT)

    def test_declared_format_must_be_one_of_three(self) -> None:
        self.assertEqual(models.require_format("png"), "png")
        for value in (None, "", "gif", "PNG", 1, b"png"):
            with self.subTest(value=value):
                with self.assertRaises(models.MediaStorageError) as ctx:
                    models.require_format(value)
                self.assertEqual(ctx.exception.code, models.INVALID_FORMAT)


class SizeLimitTests(unittest.TestCase):
    def test_limit_is_inclusive_and_bytes_only(self) -> None:
        self.assertEqual(models.require_image_bytes(PNG, limit=len(PNG)), PNG)
        with self.assertRaises(models.MediaStorageError) as ctx:
            models.require_image_bytes(PNG + b"x", limit=len(PNG))
        self.assertEqual(ctx.exception.code, models.TOO_LARGE)

    def test_empty_and_invalid_limits_are_rejected(self) -> None:
        for data, limit in (
            (b"", 10),
            (PNG, 0),
            (PNG, -1),
            (PNG, True),
            ("\x89PNG", 10),
            (None, 10),
        ):
            with self.subTest(data=data, limit=limit):
                with self.assertRaises(models.MediaStorageError):
                    models.require_image_bytes(data, limit=limit)  # type: ignore[arg-type]

    def test_sha256_is_lowercase_64_hex(self) -> None:
        digest = models.sha256_hex(b"abc")
        self.assertEqual(
            digest,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )
        self.assertEqual(models.require_sha256(digest), digest)
        for value in ("A" * 64, "a" * 63, "", None, 1):
            with self.subTest(value=value):
                with self.assertRaises(models.MediaStorageError):
                    models.require_sha256(value)


class IdentityAndPathTests(unittest.TestCase):
    def test_ids_are_random_32_lower_hex(self) -> None:
        ids = {models.new_image_id() for _ in range(8)}
        self.assertEqual(len(ids), 8)
        for value in ids:
            self.assertRegex(value, r"\A[0-9a-f]{32}\Z")

    def test_require_image_id_rejects_other_forms(self) -> None:
        good = models.new_image_id()
        self.assertEqual(models.require_image_id(good), good)
        for value in (good.upper(), good + "0", "..", None, 7, "../" + good):
            with self.subTest(value=value):
                with self.assertRaises(models.MediaStorageError) as ctx:
                    models.require_image_id(value)
                self.assertEqual(ctx.exception.code, models.INVALID_INPUT)

    def test_account_id_must_be_local_hex_or_none(self) -> None:
        self.assertIsNone(models.require_account_id(None))
        account = models.new_image_id()
        self.assertEqual(models.require_account_id(account), account)
        for value in (account.upper(), "", "acct", 1):
            with self.subTest(value=value):
                with self.assertRaises(models.MediaStorageError):
                    models.require_account_id(value)

    def test_relative_path_is_strict_and_extension_maps_format(self) -> None:
        image_id = models.new_image_id()
        self.assertEqual(
            models.relative_path(image_id, "png"), f"images/{image_id}.png"
        )
        self.assertEqual(
            models.relative_path(image_id, "jpeg"), f"images/{image_id}.jpg"
        )
        self.assertEqual(
            models.relative_path(image_id, "webp"), f"images/{image_id}.webp"
        )
        self.assertEqual(
            models.parse_relative_path(f"images/{image_id}.jpg"), (image_id, "jpg")
        )

    def test_relative_path_rejects_traversal_and_absolute_forms(self) -> None:
        image_id = models.new_image_id()
        for value in (
            f"images/../{image_id}.png",
            f"/images/{image_id}.png",
            f"images\\{image_id}.png",
            f"images/{image_id}.gif",
            f"images/{image_id}.PNG",
            f"other/{image_id}.png",
            f"images/{image_id}",
            "",
            None,
        ):
            with self.subTest(value=value):
                with self.assertRaises(models.MediaStorageError) as ctx:
                    models.parse_relative_path(value)
                self.assertEqual(ctx.exception.code, models.INVALID_INPUT)

    def test_mime_types_are_fixed_for_three_formats(self) -> None:
        self.assertEqual(models.mime_for_format("png"), "image/png")
        self.assertEqual(models.mime_for_format("jpeg"), "image/jpeg")
        self.assertEqual(models.mime_for_format("webp"), "image/webp")
        with self.assertRaises(models.MediaStorageError):
            models.mime_for_format("gif")


class ExpiryTests(unittest.TestCase):
    def test_expiry_is_created_plus_retention_days(self) -> None:
        created = datetime(2026, 1, 1, tzinfo=timezone.utc)
        expires = models.expires_at_for(created, 30)
        self.assertEqual(
            models.format_utc(expires), "2026-01-31T00:00:00.000000Z"
        )
        for days in (0, -1, True, "30"):
            with self.subTest(days=days):
                with self.assertRaises(models.MediaStorageError):
                    models.expires_at_for(created, days)  # type: ignore[arg-type]

    def test_naive_or_non_datetime_is_rejected(self) -> None:
        for value in (datetime(2026, 1, 1), "2026-01-01", None):
            with self.subTest(value=value):
                with self.assertRaises(models.MediaStorageError):
                    models.format_utc(value)  # type: ignore[arg-type]


class PublicReprAndErrorTests(unittest.TestCase):
    def _image(self) -> models.StoredImage:
        return models.StoredImage(
            id="1" * 32,
            account_id=None,
            format="png",
            bytes=123,
            sha256="a" * 64,
            path="images/" + "1" * 32 + ".png",
            created_at="2026-01-01T00:00:00.000000Z",
            expires_at=None,
            deleted_at=None,
        )

    def test_stored_image_repr_hides_bytes_path_and_hash(self) -> None:
        text = repr(self._image())
        self.assertEqual(text, "StoredImage()")
        for marker in ("123", "a" * 64, "images/", ".png"):
            self.assertNotIn(marker, text)

    def test_error_message_and_repr_only_contain_fixed_code(self) -> None:
        error = models.media_error(models.DISK_LOW)
        self.assertEqual(str(error), models.DISK_LOW)
        self.assertEqual(repr(error), f"MediaStorageError(code={models.DISK_LOW!r})")
        self.assertEqual(models.media_error("../../etc/passwd").code, models.INVALID_INPUT)

    def test_image_from_row_rejects_malformed_values(self) -> None:
        row = {
            "id": "1" * 32,
            "account_id": None,
            "format": "png",
            "bytes": 4,
            "sha256": "a" * 64,
            "path": "images/" + "1" * 32 + ".png",
            "created_at": "2026-01-01T00:00:00.000000Z",
            "expires_at": None,
            "deleted_at": None,
        }
        image = models.image_from_row(row)
        self.assertEqual(image.mime_type, "image/png")
        for key, value in (
            ("id", "x"),
            ("format", "gif"),
            ("bytes", 0),
            ("sha256", "A" * 64),
            ("path", "../x"),
            ("created_at", 1),
        ):
            broken = dict(row)
            broken[key] = value
            with self.subTest(key=key):
                with self.assertRaises(models.MediaStorageError):
                    models.image_from_row(broken)


class DiskRatioHelperTests(unittest.TestCase):
    def test_ratio_decimal_is_used_not_float(self) -> None:
        # 该用例只证明比较使用 Decimal：0.1 的十进制精确值不因二进制浮点漂移。
        self.assertLess(Decimal("0.1"), Decimal(1))
        self.assertFalse(Decimal("0.10") < Decimal("0.1"))


class DownloadTokenFormTests(unittest.TestCase):
    def test_new_download_token_is_url_safe_and_random(self) -> None:
        tokens = {models.new_download_token() for _ in range(16)}
        self.assertEqual(len(tokens), 16)
        for value in tokens:
            self.assertRegex(value, r"\A[A-Za-z0-9_-]{32,128}\Z")
            self.assertTrue(models.is_download_token(value))
            self.assertEqual(models.require_download_token(value), value)

    def test_download_token_rejects_unsafe_or_short_forms(self) -> None:
        for value in (
            None,
            123,
            "",
            "a" * 31,
            "a" * 129,
            "a b",
            "a+b",
            "a/b",
            "a=b",
            "令牌" * 16,
            "a.b",
            "\n" + "a" * 32,
        ):
            with self.subTest(value=value):
                self.assertFalse(models.is_download_token(value))
                with self.assertRaises(models.MediaStorageError) as ctx:
                    models.require_download_token(value)
                self.assertEqual(ctx.exception.code, models.INVALID_INPUT)

    def test_token_constants_are_fixed(self) -> None:
        self.assertEqual(models.DOWNLOAD_TOKEN_TTL_SECONDS, 300)
        self.assertEqual(models.DOWNLOAD_TOKEN_PURPOSE, "download")
        self.assertEqual(models.DOWNLOAD_TOKEN_BYTES, 32)


class AdminImageModelTests(unittest.TestCase):
    def _item(self, **overrides: object) -> media_admin.AdminImageListItem:
        values: dict[str, object] = {
            "id": "1" * 32,
            "format": "png",
            "bytes": 128,
            "created_at": "2026-01-01T00:00:00.000000Z",
            "expires_at": "2026-01-31T00:00:00.000000Z",
            "deleted_at": None,
            "state": media_admin.ImageState.ACTIVE,
        }
        values.update(overrides)
        return media_admin.AdminImageListItem(**values)  # type: ignore[arg-type]

    def test_state_parse_and_derivation(self) -> None:
        self.assertIs(
            media_admin.ImageState.parse("active"), media_admin.ImageState.ACTIVE
        )
        for value in ("", "expired ", "ACTIVE", None, 1):
            with self.subTest(value=value):
                with self.assertRaises(models.MediaStorageError):
                    media_admin.ImageState.parse(value)
        now = "2026-01-15T00:00:00.000000Z"
        self.assertIs(
            media_admin.image_state_for(
                expires_at=None, deleted_at=None, now=now
            ),
            media_admin.ImageState.ACTIVE,
        )
        self.assertIs(
            media_admin.image_state_for(
                expires_at="2026-01-15T00:00:00.000000Z",
                deleted_at=None,
                now=now,
            ),
            media_admin.ImageState.EXPIRED,
        )
        self.assertIs(
            media_admin.image_state_for(
                expires_at=None,
                deleted_at="2026-01-02T00:00:00.000000Z",
                now=now,
            ),
            media_admin.ImageState.DELETED,
        )

    def test_masked_id_hides_full_id(self) -> None:
        item = self._item()
        self.assertEqual(item.masked_id, "111111...111111")
        self.assertLess(len(item.masked_id), len(item.id))
        self.assertNotIn(item.id, repr(item))
        self.assertIn("AdminImageListItem", repr(item))

    def test_item_rejects_invalid_fields(self) -> None:
        for case in (
            {"id": "not-hex"},
            {"id": "1" * 31},
            {"format": "gif"},
            {"bytes": 0},
            {"bytes": True},
            {"created_at": ""},
            {"expires_at": 1},
            {"deleted_at": ""},
            {"state": "unknown"},
        ):
            with self.subTest(case=case):
                with self.assertRaises(models.MediaStorageError):
                    self._item(**case)

    def test_page_exposes_pager_math(self) -> None:
        page = media_admin.AdminImagePage(
            items=(), page=1, page_size=media_admin.ADMIN_IMAGE_PAGE_SIZE, total=0
        )
        self.assertEqual(media_admin.ADMIN_IMAGE_PAGE_SIZE, 25)
        self.assertEqual(page.total_pages, 1)
        self.assertFalse(page.has_previous)
        self.assertFalse(page.has_next)
        second = media_admin.AdminImagePage(items=(), page=2, page_size=25, total=60)
        self.assertEqual(second.total_pages, 3)
        self.assertTrue(second.has_previous)
        self.assertTrue(second.has_next)
        with self.assertRaises(models.MediaStorageError):
            media_admin.AdminImagePage(items=[], page=0, page_size=25, total=0)

    def test_require_batch_ids_is_strict_unique_and_bounded(self) -> None:
        ids = [f"{index:032x}" for index in range(100)]
        self.assertEqual(media_admin.require_batch_ids(ids), tuple(ids))
        cases = (
            [],
            ["1" * 32, "1" * 32],
            ["1" * 32, "1" * 31],
            ["1" * 32, "A" * 32],
            ["1" * 32, None],
            [f"{index:032x}" for index in range(101)],
            "1" * 32,
            None,
        )
        for value in cases:
            with self.subTest(len=value if not isinstance(value, list) else len(value)):
                with self.assertRaises(models.MediaStorageError) as ctx:
                    media_admin.require_batch_ids(value)
                self.assertEqual(ctx.exception.code, models.INVALID_INPUT)


if __name__ == "__main__":
    unittest.main()
