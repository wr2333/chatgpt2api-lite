"""蒙版合成与图片用量：只测纯内存逻辑（不联网、不读凭据）。"""

from __future__ import annotations

import unittest
from io import BytesIO

from app.images.mask import compose_mask
from app.images.models import INVALID_MASK, ImageContractError
from app.images.tokens import (
    count_generated_image_tokens,
    estimate_text_tokens,
    image_usage,
    parse_image_size,
)


def _png(width: int = 64, height: int = 48, color=(255, 0, 0, 255), mode="RGBA") -> bytes:
    from PIL import Image

    image = Image.new(mode, (width, height), color)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _alpha_at(data: bytes, x: int, y: int) -> int:
    from PIL import Image

    with Image.open(BytesIO(data)) as image:
        return image.convert("RGBA").getpixel((x, y))[3]


class ComposeMaskTests(unittest.TestCase):
    def test_mask_alpha_is_applied_to_first_image(self) -> None:
        first = _png()
        mask = _png(color=(0, 0, 0, 0))
        composed = compose_mask(first, mask)
        self.assertEqual(_alpha_at(composed, 1, 1), 0)
        self.assertTrue(composed.startswith(b"\x89PNG"))

    def test_opaque_mask_keeps_image(self) -> None:
        first = _png()
        mask = _png(color=(255, 255, 255, 255), mode="RGBA")
        composed = compose_mask(first, mask)
        self.assertEqual(_alpha_at(composed, 1, 1), 255)

    def test_mask_is_resized_to_first_image(self) -> None:
        first = _png(width=32, height=32)
        mask = _png(width=128, height=128, color=(0, 0, 0, 0))
        composed = compose_mask(first, mask)
        self.assertEqual(_alpha_at(composed, 31, 31), 0)

    def test_invalid_mask_is_fixed_contract_error(self) -> None:
        with self.assertRaises(ImageContractError) as caught:
            compose_mask(_png(), b"not-an-image")
        self.assertEqual(caught.exception.code, INVALID_MASK)

    def test_invalid_first_image_is_fixed_contract_error(self) -> None:
        with self.assertRaises(ImageContractError):
            compose_mask(b"not-an-image", _png())


class TokenTests(unittest.TestCase):
    def test_parse_image_size(self) -> None:
        self.assertEqual(parse_image_size("1024x1536"), (1024, 1536))
        self.assertEqual(parse_image_size("auto"), (1024, 1024))
        self.assertEqual(parse_image_size(None), (1024, 1024))

    def test_generated_tokens_grow_with_quality(self) -> None:
        low = count_generated_image_tokens(1024, 1024, "low")
        auto = count_generated_image_tokens(1024, 1024, "auto")
        high = count_generated_image_tokens(1024, 1024, "high")
        self.assertLess(low, auto)
        self.assertLess(auto, high)

    def test_estimate_text_tokens_is_positive(self) -> None:
        self.assertGreater(estimate_text_tokens("a cat"), 0)
        self.assertGreaterEqual(estimate_text_tokens("戴墨镜的橘猫"), 4)
        self.assertEqual(estimate_text_tokens(""), 0)

    def test_image_usage_shape(self) -> None:
        usage = image_usage(input_text_tokens=5, input_image_tokens=7, output_tokens=100)
        self.assertEqual(usage["input_tokens"], 12)
        self.assertEqual(usage["output_tokens"], 100)
        self.assertEqual(usage["total_tokens"], 112)
        self.assertEqual(usage["output_tokens_details"]["image_tokens"], 100)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
