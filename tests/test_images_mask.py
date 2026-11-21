"""蒙版合成：只测纯内存逻辑（不联网、不读凭据）。"""

from __future__ import annotations

import unittest
from io import BytesIO

from app.images.mask import compose_mask
from app.images.models import INVALID_MASK, ImageContractError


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


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
