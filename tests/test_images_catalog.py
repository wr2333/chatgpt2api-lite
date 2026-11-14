"""app/images/catalog：空默认目录、严格模型条目与能力校验。"""

from __future__ import annotations

import unittest
from pathlib import Path

from app.images import catalog, models


def entry(**overrides: object) -> catalog.ModelEntry:
    fields: dict[str, object] = {
        "id": "demo-model",
        "allowed_sizes": ("1024x1024",),
        "max_n": 1,
        "supports_edit": False,
        "default_response_format": "b64_json",
    }
    fields.update(overrides)
    return catalog.ModelEntry(**fields)  # type: ignore[arg-type]


def image(data: bytes = b"img") -> models.ImageInput:
    return models.ImageInput(data=data)


class EmptyCatalogTests(unittest.TestCase):
    def test_default_catalog_is_empty(self) -> None:
        self.assertEqual(catalog.EMPTY_CATALOG.ids(), ())
        self.assertEqual(catalog.ModelCatalog().ids(), ())
        self.assertIsNone(catalog.EMPTY_CATALOG.find("gpt-image-1"))
        self.assertIsNone(catalog.EMPTY_CATALOG.find(7))

    def test_unknown_model_is_model_not_found(self) -> None:
        request = models.build_generation_request(prompt="p", model="unknown")
        with self.assertRaises(models.ImageContractError) as caught:
            catalog.EMPTY_CATALOG.resolve_generation(request)
        self.assertEqual(caught.exception.code, "model_not_found")
        with self.assertRaises(models.ImageContractError) as caught:
            catalog.EMPTY_CATALOG.require("unknown")
        self.assertEqual(caught.exception.code, "model_not_found")

    def test_no_real_model_names_shipped(self) -> None:
        source = Path(catalog.__file__).read_text(encoding="utf-8").lower()  # type: ignore[arg-type]
        for name in ("gpt-image", "dall-e", "dalle", "flux", "stable-diffusion"):
            with self.subTest(name=name):
                self.assertNotIn(name, source)


class ModelEntryTests(unittest.TestCase):
    def test_valid_entry(self) -> None:
        item = entry()
        self.assertEqual(item.id, "demo-model")
        self.assertEqual(item.allowed_sizes, ("1024x1024",))
        self.assertEqual(item.max_n, 1)
        self.assertFalse(item.supports_edit)
        self.assertEqual(item.default_response_format, "b64_json")
        self.assertTrue(item.allows_size("1024x1024"))
        self.assertTrue(item.allows_size(None))
        self.assertFalse(item.allows_size("512x512"))

    def test_id_is_strict_text(self) -> None:
        for value in ("", "  ", None, 7, "a" * (models.MAX_MODEL_ID_CHARS + 1), "a\x00b"):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError):
                    entry(id=value)

    def test_allowed_sizes_are_strict(self) -> None:
        for value in (
            (),
            [],
            "1024x1024",
            b"1024x1024",
            {"1024x1024": 1},
            ("",),
            ("   ",),
            ("a" * (models.MAX_SIZE_CHARS + 1),),
            ("1024x1024", "1024x1024"),
            ("1024x1024", 5),
        ):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError):
                    entry(allowed_sizes=value)

    def test_max_n_and_support_flags_are_strict(self) -> None:
        for value in (0, 5, True, False, 1.0, "2", None):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError):
                    entry(max_n=value)
        for value in (1, "yes", None):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError):
                    entry(supports_edit=value)

    def test_default_response_format_is_required(self) -> None:
        with self.assertRaises(TypeError):
            catalog.ModelEntry(  # type: ignore[call-arg]
                id="demo-model", allowed_sizes=("1024x1024",)
            )

    def test_default_response_format_is_restricted(self) -> None:
        for value in (None, "", "json", "URL", 1):
            with self.subTest(value=value):
                with self.assertRaises(models.ImageContractError) as caught:
                    entry(default_response_format=value)
                self.assertEqual(
                    caught.exception.code, "response_format_unsupported"
                )


class NoImplicitDefaultsTests(unittest.TestCase):
    def test_catalog_ships_no_global_default_format_or_size(self) -> None:
        self.assertFalse(hasattr(catalog, "DEFAULT_RESPONSE_FORMAT"))
        source = Path(catalog.__file__).read_text(encoding="utf-8")  # type: ignore[arg-type]
        for marker in ("b64_json", "1024x1024", "512x512"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, source)


class ModelCatalogTests(unittest.TestCase):
    def test_entries_must_be_unique_and_typed(self) -> None:
        catalog.ModelCatalog(entries=(entry(), entry(id="other-model")))
        for entries in (
            (entry(), entry()),
            (entry(), "x"),
            "x",
            {"a": 1},
            None,
            [entry()],
        ):
            with self.subTest(entries=entries):
                if isinstance(entries, list):
                    self.assertEqual(
                        len(catalog.ModelCatalog(entries=entries).entries), 1
                    )
                    continue
                with self.assertRaises(models.ImageContractError):
                    catalog.ModelCatalog(entries=entries)

    def test_resolve_generation_checks_n_and_size(self) -> None:
        catalog_ = catalog.ModelCatalog(
            entries=(entry(allowed_sizes=("512x512", "1024x1024"), max_n=2),)
        )
        request = models.build_generation_request(
            prompt="p", model="demo-model", n=2, size="1024x1024"
        )
        resolved = catalog_.resolve_generation(request)
        self.assertEqual(resolved.n, 2)
        self.assertEqual(resolved.size, "1024x1024")
        self.assertEqual(resolved.response_format, "b64_json")

        over_n = models.build_generation_request(prompt="p", model="demo-model", n=3)
        with self.assertRaises(models.ImageContractError) as caught:
            catalog_.resolve_generation(over_n)
        self.assertEqual(caught.exception.code, "n_exceeds_model_limit")

        bad_size = models.build_generation_request(
            prompt="p", model="demo-model", size="2048x2048"
        )
        with self.assertRaises(models.ImageContractError) as caught:
            catalog_.resolve_generation(bad_size)
        self.assertEqual(caught.exception.code, "size_unsupported")

    def test_resolve_generation_uses_model_default_format(self) -> None:
        catalog_ = catalog.ModelCatalog(
            entries=(entry(default_response_format="url"),)
        )
        request = models.build_generation_request(prompt="p", model="demo-model")
        self.assertIsNone(request.response_format)
        self.assertEqual(
            catalog_.resolve_generation(request).response_format, "url"
        )
        explicit = models.build_generation_request(
            prompt="p", model="demo-model", response_format="b64_json"
        )
        self.assertEqual(
            catalog_.resolve_generation(explicit).response_format, "b64_json"
        )

    def test_resolve_generation_rejects_other_dto_types(self) -> None:
        for request in (None, "request", {"model": "demo-model"}):
            with self.subTest(request=request):
                with self.assertRaises(models.ImageContractError) as caught:
                    catalog.EMPTY_CATALOG.resolve_generation(request)
                self.assertEqual(caught.exception.code, "invalid_request")

    def test_resolve_edit_uses_model_default_format(self) -> None:
        catalog_ = catalog.ModelCatalog(
            entries=(entry(supports_edit=True, default_response_format="url"),)
        )
        request = models.build_edit_request(
            prompt="p", model="demo-model", images=[image()]
        )
        self.assertIsNone(request.response_format)
        self.assertEqual(catalog_.resolve_edit(request).response_format, "url")
        explicit = models.build_edit_request(
            prompt="p",
            model="demo-model",
            images=[image()],
            response_format="b64_json",
        )
        self.assertEqual(
            catalog_.resolve_edit(explicit).response_format, "b64_json"
        )

    def test_resolve_edit_requires_edit_capability(self) -> None:
        request = models.build_edit_request(
            prompt="p", model="demo-model", images=[image()]
        )
        with self.assertRaises(models.ImageContractError) as caught:
            catalog.ModelCatalog(entries=(entry(),)).resolve_edit(request)
        self.assertEqual(caught.exception.code, "edit_unsupported")

        supporting = catalog.ModelCatalog(
            entries=(
                entry(supports_edit=True, allowed_sizes=("512x512",), max_n=2),
            )
        )
        resolved = supporting.resolve_edit(request)
        self.assertEqual(resolved.entry.id, "demo-model")
        self.assertEqual(len(resolved.images), 1)
        self.assertIsNone(resolved.mask)

    def test_resolve_edit_checks_n_and_size(self) -> None:
        catalog_ = catalog.ModelCatalog(
            entries=(entry(supports_edit=True, max_n=1),)
        )
        over_n = models.build_edit_request(
            prompt="p", model="demo-model", images=[image()], n=2
        )
        with self.assertRaises(models.ImageContractError) as caught:
            catalog_.resolve_edit(over_n)
        self.assertEqual(caught.exception.code, "n_exceeds_model_limit")

        bad_size = models.build_edit_request(
            prompt="p", model="demo-model", images=[image()], size="2048x2048"
        )
        with self.assertRaises(models.ImageContractError) as caught:
            catalog_.resolve_edit(bad_size)
        self.assertEqual(caught.exception.code, "size_unsupported")

        with self.assertRaises(models.ImageContractError) as caught:
            catalog_.resolve_edit("edit")
        self.assertEqual(caught.exception.code, "invalid_request")

    def test_resolved_contracts_are_strict(self) -> None:
        item = entry(supports_edit=True, max_n=2)
        with self.assertRaises(TypeError):
            catalog.ResolvedEdit(  # type: ignore[call-arg]
                entry=item, prompt="p", images=(image(),)
            )
        with self.assertRaises(models.ImageContractError):
            catalog.ResolvedGeneration(
                entry=item, prompt="p", n=3, size=None, response_format="b64_json"
            )
        with self.assertRaises(models.ImageContractError):
            catalog.ResolvedGeneration(
                entry=item, prompt="p", n=1, size="2048x2048", response_format="b64_json"
            )
        with self.assertRaises(models.ImageContractError):
            catalog.ResolvedEdit(
                entry=item,
                prompt="p",
                images=(),
                n=1,
                size=None,
                response_format="b64_json",
            )


class ResolvedContractDirectConstructionTests(unittest.TestCase):
    """public frozen 契约：绕过 resolve_* 直接构造也必须走 DTO 同規校验。"""

    def _generation(self, **overrides: object) -> catalog.ResolvedGeneration:
        fields: dict[str, object] = {
            "entry": entry(max_n=2),
            "prompt": "p",
            "n": 1,
            "size": None,
            "response_format": "b64_json",
        }
        fields.update(overrides)
        return catalog.ResolvedGeneration(**fields)  # type: ignore[arg-type]

    def _edit(self, **overrides: object) -> catalog.ResolvedEdit:
        fields: dict[str, object] = {
            "entry": entry(supports_edit=True, max_n=2),
            "prompt": "p",
            "images": (image(),),
            "response_format": "b64_json",
        }
        fields.update(overrides)
        return catalog.ResolvedEdit(**fields)  # type: ignore[arg-type]

    def test_direct_generation_prompt_matches_dto_rules(self) -> None:
        resolved = self._generation(prompt="  padded  ")
        self.assertEqual(resolved.prompt, "padded")
        for prompt in (
            "",
            "   ",
            None,
            7,
            b"p",
            "bad\x00prompt",
            "a" * (models.MAX_PROMPT_CHARS + 1),
        ):
            with self.subTest(prompt=prompt):
                with self.assertRaises(models.ImageContractError) as dto:
                    models.build_generation_request(prompt=prompt, model="demo-model")
                with self.assertRaises(models.ImageContractError) as direct:
                    self._generation(prompt=prompt)
                self.assertEqual(direct.exception.code, dto.exception.code)
                self.assertEqual(direct.exception.code, "invalid_prompt")

    def test_direct_edit_prompt_matches_dto_rules(self) -> None:
        self.assertEqual(self._edit(prompt="  padded  ").prompt, "padded")
        for prompt in (
            "",
            "   ",
            None,
            7,
            b"p",
            "bad\x00prompt",
            "a" * (models.MAX_PROMPT_CHARS + 1),
        ):
            with self.subTest(prompt=prompt):
                with self.assertRaises(models.ImageContractError) as dto:
                    models.build_edit_request(
                        prompt=prompt, model="demo-model", images=(image(),)
                    )
                with self.assertRaises(models.ImageContractError) as direct:
                    self._edit(prompt=prompt)
                self.assertEqual(direct.exception.code, dto.exception.code)
                self.assertEqual(direct.exception.code, "invalid_prompt")

    def test_direct_edit_images_are_bounded_and_typed(self) -> None:
        max_images = models.MAX_EDIT_IMAGES
        many = tuple(image() for _ in range(max_images))
        self.assertEqual(len(self._edit(images=list(many)).images), max_images)
        self.assertEqual(
            self._edit(images=tuple(image() for _ in range(max_images))).images,
            many,
        )
        for images in (
            (),
            tuple(image() for _ in range(max_images + 1)),
            None,
            7,
            "img",
            b"img",
            {"a": 1},
            (b"img",),
            (image(), b"img"),
            ("img",),
            (None,),
        ):
            with self.subTest(images=images):
                with self.assertRaises(models.ImageContractError) as dto:
                    models.build_edit_request(
                        prompt="p", model="demo-model", images=images
                    )
                with self.assertRaises(models.ImageContractError) as direct:
                    self._edit(images=images)
                self.assertEqual(direct.exception.code, dto.exception.code)
                self.assertEqual(direct.exception.code, "invalid_image")

    def test_direct_edit_mask_matches_dto_rules(self) -> None:
        mask = image(b"mask")
        self.assertIs(self._edit(mask=mask).mask, mask)
        self.assertIs(self._edit(mask=(mask,)).mask, mask)
        self.assertIsNone(self._edit(mask=()).mask)
        for value in (
            b"mask",
            "mask",
            7,
            {"a": 1},
            (mask, mask),
            (b"mask",),
            ("mask",),
        ):
            with self.subTest(mask=value):
                with self.assertRaises(models.ImageContractError) as dto:
                    models.build_edit_request(
                        prompt="p", model="demo-model", images=(image(),), mask=value
                    )
                with self.assertRaises(models.ImageContractError) as direct:
                    self._edit(mask=value)
                self.assertEqual(direct.exception.code, dto.exception.code)
                self.assertEqual(direct.exception.code, "invalid_mask")

    def test_direct_contracts_still_require_typed_entry_and_capabilities(self) -> None:
        with self.assertRaises(models.ImageContractError) as caught:
            self._generation(entry="demo-model")
        self.assertEqual(caught.exception.code, "invalid_request")
        with self.assertRaises(models.ImageContractError) as caught:
            self._edit(entry=entry(supports_edit=False))
        self.assertEqual(caught.exception.code, "edit_unsupported")
        with self.assertRaises(models.ImageContractError) as caught:
            self._generation(n=3)
        self.assertEqual(caught.exception.code, "n_exceeds_model_limit")
        with self.assertRaises(models.ImageContractError) as caught:
            self._generation(n=0)
        self.assertEqual(caught.exception.code, "invalid_n")
        with self.assertRaises(models.ImageContractError) as caught:
            self._generation(response_format=None)
        self.assertEqual(caught.exception.code, "response_format_unsupported")
        with self.assertRaises(models.ImageContractError) as caught:
            self._edit(size="2048x2048")
        self.assertEqual(caught.exception.code, "size_unsupported")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
