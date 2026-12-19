from __future__ import annotations

import base64
import io
import socket
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from app.api import image_inputs, routes
from app.images import models
from app.images.catalog import ModelCatalog, ModelEntry
from app.images.mask import transcode_image
from app.upstream import client as upstream_client
from app.upstream.http import ResponseTooLargeError


def _png(*, alpha: bool = False) -> bytes:
    image = Image.new("RGBA" if alpha else "RGB", (2, 2), (10, 20, 30, 80) if alpha else (10, 20, 30))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _public_dns(host: str, port: int, *, type: int):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]


class RemoteFetchSafetyTests(unittest.TestCase):
    def test_rejects_non_global_ip_literals_including_mapped_ipv4(self) -> None:
        for host in (
            "127.0.0.1", "10.0.0.1", "169.254.169.254", "::1",
            "::ffff:127.0.0.1",
        ):
            with self.subTest(host=host), self.assertRaises(models.ImageContractError):
                image_inputs._validate_remote_host(host, 443)

    @mock.patch.object(image_inputs.socket, "getaddrinfo", side_effect=_public_dns)
    def test_rejects_userinfo_and_non_http_schemes(self, _resolve) -> None:
        settings = SimpleNamespace(
            upstream_proxy=None, upstream_impersonate="chrome110", upstream_verify_tls=True
        )
        for url in ("file://example.com/image.png", "https://user:pass@example.com/x.png"):
            with self.subTest(url=url), self.assertRaises(models.ImageContractError):
                image_inputs._download_remote(url, settings)

    @mock.patch.object(image_inputs.socket, "getaddrinfo", side_effect=_public_dns)
    def test_public_redirect_to_private_address_is_blocked_and_closed(self, _resolve) -> None:
        redirect = mock.Mock(status_code=302, headers={"Location": "http://127.0.0.1/x"})
        session = mock.Mock()
        session.get.return_value = redirect
        session_type = mock.patch.object(image_inputs, "HttpSession", return_value=session)
        settings = SimpleNamespace(
            upstream_proxy=None, upstream_impersonate="chrome110", upstream_verify_tls=True
        )
        with session_type, self.assertRaises(models.ImageContractError):
            image_inputs._download_remote("https://public.example/image.png", settings)
        redirect.close.assert_called_once()
        session.get.assert_called_once()
        session.close.assert_called_once()

    @mock.patch.object(image_inputs.socket, "getaddrinfo", side_effect=_public_dns)
    def test_excessive_redirects_are_rejected(self, _resolve) -> None:
        response = mock.Mock(status_code=302, headers={"Location": "/next"})
        session = mock.Mock()
        session.get.return_value = response
        settings = SimpleNamespace(
            upstream_proxy=None, upstream_impersonate="chrome110", upstream_verify_tls=True
        )
        with mock.patch.object(image_inputs, "HttpSession", return_value=session):
            with self.assertRaises(models.ImageContractError):
                image_inputs._download_remote("https://public.example/image.png", settings)
        self.assertEqual(session.get.call_count, 4)
        self.assertEqual(response.close.call_count, 4)

    @mock.patch.object(image_inputs.socket, "getaddrinfo", side_effect=_public_dns)
    def test_streamed_oversize_response_is_rejected(self, _resolve) -> None:
        response = mock.Mock(status_code=200, headers={"Content-Type": "image/png"})
        response.__enter__ = mock.Mock(return_value=response)
        response.__exit__ = mock.Mock(return_value=False)
        response.read_all.side_effect = ResponseTooLargeError()
        session = mock.Mock()
        session.get.return_value = response
        settings = SimpleNamespace(
            upstream_proxy=None, upstream_impersonate="chrome110", upstream_verify_tls=True
        )
        with mock.patch.object(image_inputs, "HttpSession", return_value=session):
            with self.assertRaises(models.ImageContractError) as caught:
                image_inputs._download_remote("https://public.example/image.png", settings)
        self.assertEqual(caught.exception.code, models.INVALID_IMAGE)
        response.read_all.assert_called_once_with(max_bytes=models.MAX_IMAGE_BYTES)
        response.__exit__.assert_called_once()


class ImageParameterParityTests(unittest.TestCase):
    def test_parameter_validation_and_transparent_jpeg_conflict(self) -> None:
        for fmt in ("png", "jpeg", "webp"):
            self.assertEqual(
                models.build_generation_request(prompt="p", model="m", output_format=fmt).output_format,
                fmt,
            )
        for supplied, normalized in (("JPG", "jpeg"), ("PNG", "png"), ("WebP", "webp"), (" JPEG ", "jpeg")):
            self.assertEqual(
                models.build_generation_request(
                    prompt="p", model="m", output_format=supplied
                ).output_format,
                normalized,
            )
        with self.assertRaises(models.ImageContractError) as caught:
            models.build_generation_request(prompt="p", model="m", output_format="gif")
        self.assertEqual(caught.exception.code, models.INVALID_REQUEST)
        for value in (0, 100):
            self.assertEqual(
                models.build_generation_request(prompt="p", model="m", output_compression=value).output_compression,
                value,
            )
        for value in (True, False, -1, 101, 1.0, "50"):
            with self.subTest(compression=value), self.assertRaises(models.ImageContractError):
                models.build_generation_request(prompt="p", model="m", output_compression=value)
        for field, valid in (("background", ("transparent", "opaque", "auto")), ("moderation", ("low", "auto"))):
            for value in valid:
                models.build_generation_request(prompt="p", model="m", **{field: value})
            with self.subTest(field=field), self.assertRaises(models.ImageContractError):
                models.build_generation_request(prompt="p", model="m", **{field: "invalid"})
        with self.assertRaises(models.ImageContractError):
            models.build_generation_request(
                prompt="p", model="m", background="transparent", output_format="jpeg"
            )

    def test_resolved_contract_preserves_options_and_prompt_mentions_transparency(self) -> None:
        entry = ModelEntry("m", ("1024x1024",), "b64_json", supports_edit=True)
        catalog = ModelCatalog((entry,))
        request = models.build_generation_request(
            prompt="p", model="m", output_format="webp", output_compression=70,
            background="transparent", moderation="low",
        )
        resolved = catalog.resolve_generation(request)
        self.assertEqual((resolved.output_format, resolved.output_compression), ("webp", 70))
        self.assertEqual((resolved.background, resolved.moderation), ("transparent", "low"))
        self.assertIn("透明", upstream_client.build_image_prompt("p", None, None, background="transparent"))

    def test_pillow_transcoding_and_passthrough(self) -> None:
        source = _png(alpha=True)
        jpeg = transcode_image(source, output_format="jpeg")
        webp = transcode_image(source, output_format="webp", output_compression=70)
        self.assertTrue(jpeg.startswith(b"\xff\xd8\xff"))
        self.assertTrue(webp.startswith(b"RIFF") and webp[8:12] == b"WEBP")
        self.assertEqual(transcode_image(source), source)

    def test_json_edit_options_are_wired_into_contract(self) -> None:
        # Inline image parsing enforces the normal magic-byte path and returns the DTO.
        payload = {
            "prompt": "p", "model": "m", "image": base64.b64encode(_png()).decode(),
            "output_format": "webp", "output_compression": 50,
            "background": "opaque", "moderation": "low",
        }
        settings = SimpleNamespace(
            upstream_proxy=None, upstream_impersonate="chrome110", upstream_verify_tls=True
        )
        edit = image_inputs.build_json_edit_request(payload, settings)
        self.assertEqual((edit.output_format, edit.output_compression), ("webp", 50))
        self.assertEqual((edit.background, edit.moderation), ("opaque", "low"))


if __name__ == "__main__":
    unittest.main()
