"""app/images/signing：签名往返、到期、篡改、路径穿越与基址校验。"""

from __future__ import annotations

import base64
import unittest
from pathlib import Path

from app.images import signing

KEY = bytes(range(signing.KEY_BYTES))
OTHER_KEY = bytes(range(1, signing.KEY_BYTES + 1))
IMAGE_ID = "0123456789abcdef0123456789abcdef"
EXP = 1_800_000_000


class SignAndVerifyTests(unittest.TestCase):
    def test_signature_is_urlsafe_and_fixed_length(self) -> None:
        signature = signing.sign_image_id(KEY, IMAGE_ID, EXP)
        self.assertEqual(len(signature), 43)
        self.assertRegex(signature, r"\A[A-Za-z0-9_-]{43}\Z")
        self.assertNotIn("=", signature)
        self.assertNotIn("+", signature)
        self.assertNotIn("/", signature)

    def test_sign_and_verify_roundtrip(self) -> None:
        signature = signing.sign_image_id(KEY, IMAGE_ID, EXP)
        self.assertIsNone(signing.verify_image_id(KEY, IMAGE_ID, EXP, signature))
        self.assertEqual(signature, signing.sign_image_id(KEY, IMAGE_ID, EXP))

    def test_signature_binds_id_and_exp(self) -> None:
        signature = signing.sign_image_id(KEY, IMAGE_ID, EXP)
        with self.assertRaises(signing.MediaSignatureError) as caught:
            signing.verify_image_id(KEY, IMAGE_ID, EXP + 1, signature)
        self.assertEqual(caught.exception.code, "invalid_signature")
        with self.assertRaises(signing.MediaSignatureError):
            signing.verify_image_id(KEY, "f" * 32, EXP, signature)
        with self.assertRaises(signing.MediaSignatureError):
            signing.verify_image_id(OTHER_KEY, IMAGE_ID, EXP, signature)

    def test_tampered_or_malformed_signature_is_rejected(self) -> None:
        signature = signing.sign_image_id(KEY, IMAGE_ID, EXP)
        flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
        for value in (
            flipped,
            signature + "A",
            signature[:-1],
            signature + "=",
            "!" + signature[1:],
            "",
            None,
            b"sig",
            7,
        ):
            with self.subTest(value=value):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.verify_image_id(KEY, IMAGE_ID, EXP, value)
                self.assertEqual(caught.exception.code, "invalid_signature")

    def test_key_must_be_exactly_32_bytes(self) -> None:
        for key in (
            b"",
            KEY[:-1],
            KEY + b"x",
            bytearray(KEY),
            memoryview(KEY),
            KEY.hex(),
            None,
        ):
            with self.subTest(key=type(key).__name__):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.sign_image_id(key, IMAGE_ID, EXP)
                self.assertEqual(caught.exception.code, "invalid_input")

    def test_image_id_must_be_32_lower_hex(self) -> None:
        for value in (
            "",
            IMAGE_ID.upper(),
            IMAGE_ID[:-1],
            IMAGE_ID + "0",
            "g" * 32,
            "../" + IMAGE_ID,
            IMAGE_ID[:-2] + "/x",
            "0x" + IMAGE_ID[2:],
            None,
            7,
        ):
            with self.subTest(value=value):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.sign_image_id(KEY, value, EXP)
                self.assertEqual(caught.exception.code, "invalid_input")

    def test_exp_must_be_positive_int_without_bool(self) -> None:
        for value in (0, -1, True, False, 1.0, "1800000000", None):
            with self.subTest(value=value):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.sign_image_id(KEY, IMAGE_ID, value)
                self.assertEqual(caught.exception.code, "invalid_input")


class KnownAnswerSignatureTests(unittest.TestCase):
    """硬编码 HMAC-SHA256 known-answer 向量（期望值不经 sign_image_id 计算）。

    消息布局按规范固定：``b"media.image.v1" + \\x00 + image_id + \\x00 + exp``；
    下面常量是独立算出的摘要与 43 字符 URL-safe base64 签名，测试只用字面值。
    """

    KEY = b"0123456789abcdef0123456789abcdef"
    IMAGE_ID = "89abcdef0123456789abcdef01234567"
    EXP = 1_700_000_042
    # 消息 = b"media.image.v1\x0089abcdef...01234567\x001700000042"
    DIGEST_HEX = "4897325c5b66f79056c2df2279d4e22562244f93c2d79dd613fd6c96d9bfe9ef"
    SIGNATURE = "SJcyXFtm95BWwt8iedTiJWIkT5PC153WE_1sltm_6e8"

    def test_key_and_vector_shape(self) -> None:
        self.assertEqual(len(self.KEY), 32)
        self.assertEqual(len(self.IMAGE_ID), 32)
        self.assertRegex(self.IMAGE_ID, r"\A[0-9a-f]{32}\Z")
        self.assertRegex(self.SIGNATURE, r"\A[A-Za-z0-9_-]{43}\Z")
        self.assertEqual(len(self.DIGEST_HEX), 64)

    def test_literal_vector_is_internally_consistent(self) -> None:
        # 只用标准库解码字面签名，不调用生产签名函数。
        raw = base64.urlsafe_b64decode(self.SIGNATURE + "=")
        self.assertEqual(raw.hex(), self.DIGEST_HEX)

    def test_signature_matches_hardcoded_known_answer(self) -> None:
        self.assertEqual(
            signing.sign_image_id(self.KEY, self.IMAGE_ID, self.EXP), self.SIGNATURE
        )

    def test_literal_signature_is_accepted(self) -> None:
        self.assertIsNone(
            signing.verify_image_id(self.KEY, self.IMAGE_ID, self.EXP, self.SIGNATURE)
        )

    def test_literal_signature_path_verifies_and_expires(self) -> None:
        path = f"/media/images/{self.IMAGE_ID}?exp={self.EXP}&sig={self.SIGNATURE}"
        self.assertEqual(
            signing.parse_media_path(path), (self.IMAGE_ID, self.EXP, self.SIGNATURE)
        )
        self.assertEqual(
            signing.verify_media_path(self.KEY, path, now=self.EXP - 1), self.IMAGE_ID
        )
        with self.assertRaises(signing.MediaSignatureError) as caught:
            signing.verify_media_path(self.KEY, path, now=self.EXP)
        self.assertEqual(caught.exception.code, "expired")

    def test_known_answer_is_bound_to_key_id_and_exp(self) -> None:
        for key, image_id, exp in (
            (bytes(range(32)), self.IMAGE_ID, self.EXP),
            (self.KEY, "0123456789abcdef0123456789abcdef", self.EXP),
            (self.KEY, self.IMAGE_ID, self.EXP + 1),
        ):
            with self.subTest(image_id=image_id, exp=exp):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.verify_image_id(key, image_id, exp, self.SIGNATURE)
                self.assertEqual(caught.exception.code, "invalid_signature")
                path = f"/media/images/{image_id}?exp={exp}&sig={self.SIGNATURE}"
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.verify_media_path(key, path, now=0)
                self.assertEqual(caught.exception.code, "invalid_signature")


class MediaPathTests(unittest.TestCase):
    def test_build_media_path_is_a_pure_relative_path(self) -> None:
        path = signing.build_media_path(KEY, IMAGE_ID, EXP)
        self.assertRegex(
            path,
            r"\A/media/images/[0-9a-f]{32}\?exp=[1-9][0-9]*&sig=[A-Za-z0-9_-]{43}\Z",
        )
        self.assertNotIn("https://", path)
        self.assertNotIn("//", path)

    def test_roundtrip_verify_media_path(self) -> None:
        path = signing.build_media_path(KEY, IMAGE_ID, EXP)
        self.assertEqual(signing.verify_media_path(KEY, path, now=EXP - 1), IMAGE_ID)
        parsed = signing.parse_media_path(path)
        self.assertEqual(parsed[0], IMAGE_ID)
        self.assertEqual(parsed[1], EXP)
        self.assertEqual(parsed[2], signing.sign_image_id(KEY, IMAGE_ID, EXP))

    def test_query_order_is_tolerated(self) -> None:
        signature = signing.sign_image_id(KEY, IMAGE_ID, EXP)
        path = f"/media/images/{IMAGE_ID}?sig={signature}&exp={EXP}"
        self.assertEqual(signing.verify_media_path(KEY, path, now=EXP - 1), IMAGE_ID)

    def test_expired_paths_are_rejected(self) -> None:
        path = signing.build_media_path(KEY, IMAGE_ID, EXP)
        for now in (EXP, EXP + 1):
            with self.subTest(now=now):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.verify_media_path(KEY, path, now=now)
                self.assertEqual(caught.exception.code, "expired")

    def test_signature_is_checked_before_expiry(self) -> None:
        path = signing.build_media_path(KEY, IMAGE_ID, EXP)
        tampered = path[:-1] + ("A" if path[-1] != "A" else "B")
        with self.assertRaises(signing.MediaSignatureError) as caught:
            signing.verify_media_path(KEY, tampered, now=EXP + 100)
        self.assertEqual(caught.exception.code, "invalid_signature")

    def test_now_must_be_int(self) -> None:
        path = signing.build_media_path(KEY, IMAGE_ID, EXP)
        for now in (True, 1.0, "1", None):
            with self.subTest(now=now):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.verify_media_path(KEY, path, now=now)
                self.assertEqual(caught.exception.code, "invalid_input")

    def test_now_outside_zero_to_max_exp_is_rejected(self) -> None:
        path = signing.build_media_path(KEY, IMAGE_ID, EXP)
        for now in (-1, -(10**6), signing.MAX_EXP + 1, signing.MAX_EXP * 10):
            with self.subTest(now=now):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.verify_media_path(KEY, path, now=now)
                self.assertEqual(caught.exception.code, "invalid_input")
                self.assertNotIn(str(now), str(caught.exception))

    def test_now_boundary_values_are_accepted(self) -> None:
        path = signing.build_media_path(KEY, IMAGE_ID, EXP)
        self.assertEqual(signing.verify_media_path(KEY, path, now=0), IMAGE_ID)
        self.assertEqual(
            signing.verify_media_path(KEY, path, now=EXP - 1), IMAGE_ID
        )
        # 上限本身合法：此刻任何可签 exp 都已到期。
        with self.assertRaises(signing.MediaSignatureError) as caught:
            signing.verify_media_path(KEY, path, now=signing.MAX_EXP)
        self.assertEqual(caught.exception.code, "expired")

    def test_path_traversal_and_shape_variants_are_rejected(self) -> None:
        signature = signing.sign_image_id(KEY, IMAGE_ID, EXP)
        good = f"/media/images/{IMAGE_ID}?exp={EXP}&sig={signature}"
        bad_paths = (
            "",
            None,
            7,
            good.replace("/media/images/", "/media/images/../"),
            good.replace("/media/images/", "/media/images/..%2f"),
            good.replace(IMAGE_ID, IMAGE_ID.upper()),
            good.replace(IMAGE_ID, "0" * 31),
            f"media/images/{IMAGE_ID}?exp={EXP}&sig={signature}",
            f"/media/image/{IMAGE_ID}?exp={EXP}&sig={signature}",
            f"/media/images/{IMAGE_ID}exp={EXP}&sig={signature}",
            f"/media/images/{IMAGE_ID}?exp={EXP}",
            f"/media/images/{IMAGE_ID}?sig={signature}",
            f"/media/images/{IMAGE_ID}?exp={EXP}&sig={signature}&x=1",
            f"/media/images/{IMAGE_ID}?exp={EXP}&exp={EXP}&sig={signature}",
            f"/media/images/{IMAGE_ID}?exp=+{EXP}&sig={signature}",
            f"/media/images/{IMAGE_ID}?exp=0{EXP}&sig={signature}",
            f"/media/images/{IMAGE_ID}?exp=0&sig={signature}",
            f"/media/images/{IMAGE_ID}?exp=-1&sig={signature}",
            f"/media/images/{IMAGE_ID}?exp={EXP}&sig={signature}#frag",
            f"https://evil.test/media/images/{IMAGE_ID}?exp={EXP}&sig={signature}",
            f"/media/images/{IMAGE_ID}?exp={EXP}&sig={signature} ",
            f"/media/images/{IMAGE_ID}?exp={EXP}%26sig={signature}",
            f"/media/images/{IMAGE_ID}?exp={EXP}&sig={signature}x",
            f"/media/images/{IMAGE_ID}?exp={EXP}&sig={signature}&",
            f"/media/images/{IMAGE_ID}?exp={EXP}&sig={signature[:-1]}",
        )
        for path in bad_paths:
            with self.subTest(path=path):
                with self.assertRaises(signing.MediaSignatureError):
                    signing.verify_media_path(KEY, path, now=EXP - 1)

    def test_absolute_media_url_roundtrip(self) -> None:
        url = signing.build_media_url("https://cdn.example.test", KEY, IMAGE_ID, EXP)
        self.assertTrue(url.startswith("https://cdn.example.test/media/images/"))
        path = url[len("https://cdn.example.test") :]
        self.assertEqual(signing.verify_media_path(KEY, path, now=EXP - 1), IMAGE_ID)


class ExpBoundTests(unittest.TestCase):
    """MAX_EXP 与解析上限同源：签得出的 exp 一定能解回。"""

    def test_max_exp_is_the_19_digit_parse_limit(self) -> None:
        self.assertEqual(len(str(signing.MAX_EXP)), 19)
        self.assertEqual(str(signing.MAX_EXP), "9" * 19)
        self.assertEqual(signing.MAX_EXP, 10**19 - 1)

    def test_signable_exps_always_parse_back(self) -> None:
        for exp in (1, 2, EXP, 10**19 - 2, signing.MAX_EXP - 1, signing.MAX_EXP):
            with self.subTest(exp=exp):
                signature = signing.sign_image_id(KEY, IMAGE_ID, exp)
                self.assertIsNone(
                    signing.verify_image_id(KEY, IMAGE_ID, exp, signature)
                )
                path = signing.build_media_path(KEY, IMAGE_ID, exp)
                self.assertEqual(
                    signing.parse_media_path(path), (IMAGE_ID, exp, signature)
                )
                self.assertEqual(
                    signing.verify_media_path(KEY, path, now=exp - 1), IMAGE_ID
                )
                url = signing.build_media_url(
                    "https://cdn.example.test", KEY, IMAGE_ID, exp
                )
                self.assertEqual(
                    signing.parse_media_path(url[len("https://cdn.example.test") :]),
                    (IMAGE_ID, exp, signature),
                )

    def test_max_exp_plus_one_is_rejected_by_every_signer(self) -> None:
        over = signing.MAX_EXP + 1
        calls = (
            lambda: signing.sign_image_id(KEY, IMAGE_ID, over),
            lambda: signing.build_media_path(KEY, IMAGE_ID, over),
            lambda: signing.build_media_url(
                "https://cdn.example.test", KEY, IMAGE_ID, over
            ),
            lambda: signing.verify_image_id(KEY, IMAGE_ID, over, "A" * 43),
        )
        for index, call in enumerate(calls):
            with self.subTest(call=index):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    call()
                self.assertEqual(caught.exception.code, "invalid_input")
                self.assertNotIn(str(over), str(caught.exception))
                self.assertNotIn(str(over), repr(caught.exception))

    def test_parse_rejects_exps_beyond_max_exp(self) -> None:
        signature = signing.sign_image_id(KEY, IMAGE_ID, EXP)
        for exp_text in (str(signing.MAX_EXP + 1), "9" * 20, "1" + "0" * 19):
            path = f"/media/images/{IMAGE_ID}?exp={exp_text}&sig={signature}"
            with self.subTest(exp_text=exp_text):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.parse_media_path(path)
                self.assertEqual(caught.exception.code, "invalid_input")


class PublicBaseUrlTests(unittest.TestCase):
    def test_accepts_plain_and_subpath_bases(self) -> None:
        self.assertEqual(
            signing.normalize_public_base_url("https://cdn.example.test"),
            "https://cdn.example.test",
        )
        self.assertEqual(
            signing.normalize_public_base_url("https://cdn.example.test/"),
            "https://cdn.example.test",
        )
        self.assertEqual(
            signing.normalize_public_base_url("https://CDN.example.test/media"),
            "https://cdn.example.test/media",
        )
        self.assertEqual(
            signing.normalize_public_base_url("https://cdn.example.test:8443"),
            "https://cdn.example.test:8443",
        )

    def test_accepts_ports_across_the_full_valid_range(self) -> None:
        for port in (1, 80, 443, 8443, 65534, 65535):
            value = f"https://cdn.example.test:{port}"
            with self.subTest(port=port):
                self.assertEqual(signing.normalize_public_base_url(value), value)
                self.assertEqual(
                    signing.normalize_public_base_url(f"https://CDN.example.test:{port}/"),
                    value,
                )

    def test_rejects_out_of_range_or_non_canonical_ports(self) -> None:
        for port_text in ("0", "00080", "65536", "99999", "100000"):
            value = f"https://cdn.example.test:{port_text}"
            with self.subTest(port_text=port_text):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.normalize_public_base_url(value)
                self.assertEqual(caught.exception.code, "invalid_input")
                self.assertNotIn(port_text, str(caught.exception))
                self.assertNotIn(port_text, repr(caught.exception))
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.build_media_url(value, KEY, IMAGE_ID, EXP)
                self.assertEqual(caught.exception.code, "invalid_input")
                self.assertNotIn(port_text, str(caught.exception))

    def test_rejects_non_https_userinfo_query_fragment_and_bad_shapes(self) -> None:
        for value in (
            "",
            None,
            7,
            "http://cdn.example.test",
            "//cdn.example.test",
            "cdn.example.test",
            "https://",
            "https:///path",
            "https://user:pass@cdn.example.test",
            "https://user@cdn.example.test",
            "https://cdn.example.test?x=1",
            "https://cdn.example.test#frag",
            "https://cdn.example.test//a",
            "https://cdn.example.test/../a",
            "https://cdn.example.test/./a",
            "https://cdn.example.test/a b",
            "https://cdn.example.test/a\n",
            "https://cdn.example.test/a?b",
            "https://.example.test",
            "https://example.test.",
            "https://exa mple.test",
        ):
            with self.subTest(value=value):
                with self.assertRaises(signing.MediaSignatureError) as caught:
                    signing.normalize_public_base_url(value)
                self.assertEqual(caught.exception.code, "invalid_input")

    def test_build_media_url_rejects_bad_base(self) -> None:
        with self.assertRaises(signing.MediaSignatureError):
            signing.build_media_url("http://cdn.example.test", KEY, IMAGE_ID, EXP)


class NoImplicitTtlTests(unittest.TestCase):
    def test_no_unused_default_or_max_ttl_constants(self) -> None:
        for name in ("DEFAULT_TTL_SECONDS", "MAX_TTL_SECONDS"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(signing, name))
        source = Path(signing.__file__).read_text(encoding="utf-8")  # type: ignore[arg-type]
        self.assertNotIn("TTL_SECONDS", source)

    def test_exp_is_always_caller_supplied(self) -> None:
        import inspect

        for function in (
            signing.sign_image_id,
            signing.verify_image_id,
            signing.build_media_path,
            signing.build_media_url,
        ):
            with self.subTest(function=function.__name__):
                parameters = inspect.signature(function).parameters
                self.assertIn("exp", parameters)
                self.assertIs(parameters["exp"].default, inspect.Parameter.empty)


class ErrorTypeTests(unittest.TestCase):
    def test_error_carries_only_fixed_code(self) -> None:
        for code in ("invalid_input", "invalid_signature", "expired"):
            with self.subTest(code=code):
                error = signing.MediaSignatureError(code)
                self.assertEqual(error.code, code)
                self.assertEqual(str(error), code)
                self.assertEqual(repr(error), f"MediaSignatureError(code={code!r})")

    def test_unknown_code_falls_back_and_does_not_echo_input(self) -> None:
        error = signing.MediaSignatureError("secret-value")
        self.assertEqual(error.code, "invalid_input")
        self.assertNotIn("secret-value", str(error) + repr(error))

    def test_codes_are_the_frozen_set(self) -> None:
        self.assertEqual(
            signing.ERROR_CODES,
            frozenset({"invalid_input", "invalid_signature", "expired"}),
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
