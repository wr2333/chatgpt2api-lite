"""app/images/models：生成/编辑 DTO 与结果对象边界。"""

from __future__ import annotations

import unittest

from app.images import models


def image(data: bytes = b"img", *, filename=None, mime=None) -> models.ImageInput:
    return models.ImageInput(data=data, filename=filename, mime=mime)


class ErrorCodeTests(unittest.TestCase):
    def test_error_keeps_only_the_fixed_code(self) -> None:
        error = models.ImageContractError("invalid_n")
        self.assertEqual(error.code, "invalid_n")
        self.assertEqual(str(error), "invalid_n")
        self.assertEqual(repr(error), "ImageContractError(code='invalid_n')")

    def test_unknown_code_falls_back_to_invalid_request(self) -> None:
        error = models.ImageContractError("something-else")
        self.assertEqual(error.code, "invalid_request")
        self.assertEqual(str(error), "invalid_request")

    def test_codes_are_the_frozen_set(self) -> None:
        self.assertEqual(
            models.ERROR_CODES,
            frozenset(
                {
                    "invalid_request",
                    "invalid_prompt",
                    "invalid_model",
                    "invalid_n",
                    "stream_unsupported",
                    "response_format_unsupported",
                    "invalid_size",
                    "invalid_quality",
                    "invalid_image",
                    "invalid_mask",
                    "invalid_result",
                    "model_not_found",
                    "edit_unsupported",
                    "n_exceeds_model_limit",
                    "size_unsupported",
                }
            ),
        )


class GenerationRequestTests(unittest.TestCase):
    def test_prompt_is_trimmed(self) -> None:
        request = models.build_generation_request(prompt="  a cat  ", model="m-1")
        self.assertEqual(request.prompt, "a cat")

    def test_prompt_rejects_empty_and_non_text(self) -> None:
        for prompt in ("", "   ", "\n\t", None, 7, b"cat"):
            with self.subTest(prompt=prompt):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.build_generation_request(prompt=prompt, model="m-1")
                self.assertEqual(caught.exception.code, "invalid_prompt")

    def test_prompt_length_is_bounded(self) -> None:
        models.build_generation_request(prompt="a" * models.MAX_PROMPT_CHARS, model="m")
        with self.assertRaises(models.ImageContractError) as caught:
            models.build_generation_request(
                prompt="a" * (models.MAX_PROMPT_CHARS + 1), model="m"
            )
        self.assertEqual(caught.exception.code, "invalid_prompt")

    def test_prompt_allows_newlines_and_tabs_but_not_control_chars(self) -> None:
        request = models.build_generation_request(prompt="a\nb\tc", model="m")
        self.assertEqual(request.prompt, "a\nb\tc")
        for prompt in ("a\x00b", "a\x0bb", "a\x1fb", "a\x7fb"):
            with self.subTest(prompt=prompt):
                with self.assertRaises(models.ImageContractError):
                    models.build_generation_request(prompt=prompt, model="m")

    def test_n_accepts_only_real_ints_in_range(self) -> None:
        for value in (1, 2, 4):
            with self.subTest(value=value):
                self.assertEqual(
                    models.build_generation_request(prompt="p", model="m", n=value).n,
                    value,
                )
        for value in (0, 5, -1, True, False, 1.0, "2", None):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.build_generation_request(prompt="p", model="m", n=value)
                self.assertEqual(caught.exception.code, "invalid_n")

    def test_stream_accepts_bool_only(self) -> None:
        self.assertTrue(
            models.build_generation_request(prompt="p", model="m", stream=True).stream
        )
        self.assertFalse(
            models.build_generation_request(prompt="p", model="m", stream=False).stream
        )
        with self.assertRaises(models.ImageContractError) as caught:
            models.build_generation_request(prompt="p", model="m", stream="yes")
        self.assertEqual(caught.exception.code, "invalid_request")

    def test_response_format_is_restricted(self) -> None:
        for value in ("b64_json", "url"):
            with self.subTest(value=value):
                self.assertEqual(
                    models.build_generation_request(
                        prompt="p", model="m", response_format=value
                    ).response_format,
                    value,
                )
        self.assertIsNone(
            models.build_generation_request(prompt="p", model="m").response_format
        )
        for value in ("json", "bytes", "", "URL", 1, b"url", ["url"]):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.build_generation_request(
                        prompt="p", model="m", response_format=value
                    )
                self.assertEqual(
                    caught.exception.code, "response_format_unsupported"
                )

    def test_size_and_quality_are_bounded_text(self) -> None:
        request = models.build_generation_request(
            prompt="p", model="m", size=" 1024x1024 ", quality=" high "
        )
        self.assertEqual(request.size, "1024x1024")
        self.assertEqual(request.quality, "high")
        for field, code, limit in (
            ("size", "invalid_size", models.MAX_SIZE_CHARS),
            ("quality", "invalid_quality", models.MAX_QUALITY_CHARS),
        ):
            for value in ("", "   ", "a" * (limit + 1), 5, b"x"):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(models.ImageContractError) as caught:
                        models.build_generation_request(
                            prompt="p", model="m", **{field: value}
                        )
                    self.assertEqual(caught.exception.code, code)

    def test_model_id_is_bounded_text(self) -> None:
        for value in ("", "  ", None, 3, "a" * (models.MAX_MODEL_ID_CHARS + 1), "a\x00b"):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.build_generation_request(prompt="p", model=value)
                self.assertEqual(caught.exception.code, "invalid_model")

    def test_constructor_is_validated_too(self) -> None:
        with self.assertRaises(models.ImageContractError):
            models.GenerationRequest(prompt="p", model="m", n=True)

    def test_repr_hides_prompt(self) -> None:
        request = models.build_generation_request(prompt="secret prompt", model="m")
        self.assertNotIn("secret prompt", repr(request))


class ImageInputTests(unittest.TestCase):
    def test_requires_non_empty_bytes(self) -> None:
        for data in (b"", bytearray(b"x"), "img", None, 3):
            with self.subTest(data=data):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.ImageInput(data=data)
                self.assertEqual(caught.exception.code, "invalid_image")

    def test_max_bytes_enforced(self) -> None:
        models.ImageInput(data=b"x" * models.MAX_IMAGE_BYTES)
        with self.assertRaises(models.ImageContractError):
            models.ImageInput(data=b"x" * (models.MAX_IMAGE_BYTES + 1))

    def test_filename_and_mime_reject_control_chars(self) -> None:
        for kwargs in (
            {"filename": "a\x00.png"},
            {"filename": "a\x1f.png"},
            {"filename": "a\x7f.png"},
            {"mime": "image/\x00png"},
            {"mime": "image/png\x1f"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(models.ImageContractError):
                    image(**kwargs)

    def test_filename_rejects_path_traversal(self) -> None:
        for name in ("../a.png", "a/b.png", "a\\b.png", ".", "..", "  "):
            with self.subTest(name=name):
                with self.assertRaises(models.ImageContractError) as caught:
                    image(filename=name)
                self.assertEqual(caught.exception.code, "invalid_image")

    def test_filename_and_mime_are_trimmed(self) -> None:
        item = image(filename=" a.png ", mime=" image/png ")
        self.assertEqual(item.filename, "a.png")
        self.assertEqual(item.mime, "image/png")

    def test_repr_hides_bytes(self) -> None:
        self.assertNotIn("img", repr(image(b"img")))


class EditRequestTests(unittest.TestCase):
    def test_accepts_one_to_sixteen_images(self) -> None:
        for count in (1, 16):
            with self.subTest(count=count):
                request = models.build_edit_request(
                    prompt="p", model="m", images=[image() for _ in range(count)]
                )
                self.assertEqual(len(request.images), count)
                self.assertIsInstance(request.images, tuple)

    def test_rejects_zero_or_too_many_images(self) -> None:
        for images in ([], [image() for _ in range(17)], "img", b"img", None, {"a": 1}):
            with self.subTest(images=type(images).__name__):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.build_edit_request(prompt="p", model="m", images=images)
                self.assertEqual(caught.exception.code, "invalid_image")

    def test_rejects_non_image_items(self) -> None:
        with self.assertRaises(models.ImageContractError) as caught:
            models.build_edit_request(prompt="p", model="m", images=[b"img"])
        self.assertEqual(caught.exception.code, "invalid_image")

    def test_mask_at_most_one(self) -> None:
        base = image()
        single = models.build_edit_request(
            prompt="p", model="m", images=[base], mask=base
        )
        self.assertIs(single.mask, base)
        as_tuple = models.build_edit_request(
            prompt="p", model="m", images=[base], mask=[base]
        )
        self.assertIs(as_tuple.mask, base)
        empty = models.build_edit_request(
            prompt="p", model="m", images=[base], mask=[]
        )
        self.assertIsNone(empty.mask)
        for mask in ((base, image(b"other")), [base, base], "mask", 3, {"a": 1}):
            with self.subTest(mask=type(mask).__name__):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.build_edit_request(
                        prompt="p", model="m", images=[base], mask=mask
                    )
                self.assertEqual(caught.exception.code, "invalid_mask")

    def test_response_format_stays_unspecified_by_default(self) -> None:
        request = models.build_edit_request(
            prompt="p", model="m", images=[image()]
        )
        self.assertIsNone(request.response_format)
        explicit = models.build_edit_request(
            prompt="p", model="m", images=[image()], response_format="url"
        )
        self.assertEqual(explicit.response_format, "url")

    def test_edit_accepts_stream_bool_and_rejects_bad_n(self) -> None:
        self.assertTrue(
            models.build_edit_request(
                prompt="p", model="m", images=[image()], stream=True
            ).stream
        )
        with self.assertRaises(models.ImageContractError) as caught:
            models.build_edit_request(prompt="p", model="m", images=[image()], n=True)
        self.assertEqual(caught.exception.code, "invalid_n")

    def test_repr_hides_images_and_mask(self) -> None:
        request = models.build_edit_request(
            prompt="secret", model="m", images=[image(b"secret-bytes")], mask=image(b"secret-mask")
        )
        text = repr(request)
        for marker in ("secret", "secret-bytes", "secret-mask"):
            self.assertNotIn(marker, text)


class ImageResultTests(unittest.TestCase):
    def test_result_carries_only_bytes_and_revised_prompt(self) -> None:
        item = models.GeneratedImage(data=b"png", revised_prompt=" drawn ")
        self.assertEqual(item.data, b"png")
        self.assertEqual(item.revised_prompt, "drawn")
        self.assertEqual(
            {field for field in item.__slots__},
            {"data", "revised_prompt"},
        )
        result = models.ImageResult(images=(item,))
        self.assertEqual(result.images, (item,))

    def test_generated_image_boundaries(self) -> None:
        for data in (b"", bytearray(b"x"), "x", None):
            with self.subTest(data=data):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.GeneratedImage(data=data)
                self.assertEqual(caught.exception.code, "invalid_result")
        for prompt in ("", "a\x00b", 5, "a" * (models.MAX_REVISED_PROMPT_CHARS + 1)):
            with self.subTest(prompt=prompt):
                with self.assertRaises(models.ImageContractError):
                    models.GeneratedImage(data=b"x", revised_prompt=prompt)

    def test_revised_prompt_accepts_multiline_whitespace(self) -> None:
        prompt = "first line\nsecond line\rthird\tline"
        item = models.GeneratedImage(data=b"x", revised_prompt=prompt)
        self.assertEqual(item.revised_prompt, prompt)

    def test_revised_prompt_rejects_disallowed_control_chars(self) -> None:
        for control in ("\x00", "\x1f", "\x7f"):
            with self.subTest(control=repr(control)):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.GeneratedImage(data=b"x", revised_prompt=f"a{control}b")
                self.assertEqual(caught.exception.code, "invalid_result")

    def test_result_payload_uses_result_size_limit(self) -> None:
        self.assertEqual(models.MAX_RESULT_IMAGE_BYTES, 26_214_400)
        models.GeneratedImage(data=b"x" * (models.MAX_IMAGE_BYTES + 1))
        models.GeneratedImage(data=b"x" * models.MAX_RESULT_IMAGE_BYTES)
        with self.assertRaises(models.ImageContractError) as caught:
            models.GeneratedImage(data=b"x" * (models.MAX_RESULT_IMAGE_BYTES + 1))
        self.assertEqual(caught.exception.code, "invalid_result")

    def test_result_count_is_bounded(self) -> None:
        item = models.GeneratedImage(data=b"x")
        for images in ((), [item] * 5, [b"x"], (b"x",)):
            with self.subTest(images=images):
                with self.assertRaises(models.ImageContractError) as caught:
                    models.ImageResult(images=images)
                self.assertEqual(caught.exception.code, "invalid_result")

    def test_result_repr_hides_payload(self) -> None:
        result = models.ImageResult(
            images=(models.GeneratedImage(data=b"secret-bytes", revised_prompt="secret"),)
        )
        self.assertNotIn("secret", repr(result))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
