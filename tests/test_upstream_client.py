"""上游客户端纯逻辑：SSE 扫描、提示词、PoW、turnstile、图片头解析。"""

from __future__ import annotations

import json
import unittest

from app.upstream import client as upstream_client
from app.upstream import pow as pow_module
from app.upstream.imageinfo import detect_mime, image_dimensions, image_info
from app.upstream.turnstile import solve_turnstile_token


class FakeResponse:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines
        self.closed = False

    def iter_lines(self):
        yield from self._lines

    def close(self) -> None:
        self.closed = True


def _sse(payload: object) -> bytes:
    return ("data: " + json.dumps(payload)).encode()


class ScanPayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = upstream_client._ScanState()

    def _feed(self, payload: object) -> None:
        upstream_client.scan_payload(
            payload if isinstance(payload, str) else json.dumps(payload), self.state
        )

    def test_extracts_conversation_id_and_tool_file_ids(self) -> None:
        self._feed(
            {
                "conversation_id": "conv-1",
                "message": {
                    "author": {"role": "tool"},
                    "metadata": {"async_task_type": "image_gen"},
                    "content": {
                        "content_type": "multimodal_text",
                        "parts": [
                            {
                                "content_type": "image_asset_pointer",
                                "asset_pointer": "file-service://file_00000000aaaaaaaaaaaaaaaa",
                            },
                            {"content_type": "image_asset_pointer", "asset_pointer": "sediment://sed-1"},
                        ],
                    },
                },
            }
        )
        scan = self.state.scan
        self.assertEqual(scan.conversation_id, "conv-1")
        self.assertIn("file_00000000aaaaaaaaaaaaaaaa", scan.file_ids)
        self.assertIn("sed-1", scan.sediment_ids)

    def test_user_message_pointers_are_not_results(self) -> None:
        self._feed(
            {
                "conversation_id": "conv-2",
                "message": {
                    "author": {"role": "user"},
                    "content": {
                        "content_type": "multimodal_text",
                        "parts": [
                            {
                                "content_type": "image_asset_pointer",
                                "asset_pointer": "file-service://uploaded-input",
                            }
                        ],
                    },
                },
            }
        )
        self.assertEqual(self.state.scan.conversation_id, "conv-2")
        self.assertEqual(self.state.scan.file_ids, [])

    def test_patch_event_after_tool_invoked_is_accepted(self) -> None:
        self._feed(
            {
                "type": "server_ste_metadata",
                "conversation_id": "conv-3",
                "metadata": {"tool_invoked": True, "turn_use_case": "image gen"},
            }
        )
        self._feed(
            {
                "o": "patch",
                "v": [
                    {
                        "p": "/message/content/parts/0",
                        "v": {"asset_pointer": "file-service://file_00000000bbbbbbbbbbbbbbbb"},
                    }
                ],
            }
        )
        scan = self.state.scan
        self.assertTrue(scan.tool_invoked)
        self.assertEqual(scan.turn_use_case, "image gen")
        self.assertIn("file_00000000bbbbbbbbbbbbbbbb", scan.file_ids)

    def test_moderation_blocked_is_recorded(self) -> None:
        self._feed(
            {
                "type": "moderation",
                "conversation_id": "conv-4",
                "moderation_response": {"blocked": True},
            }
        )
        self.assertTrue(self.state.scan.blocked)

    def test_hidden_or_non_final_assistant_text_is_ignored(self) -> None:
        self._feed(
            {
                "conversation_id": "conv-5",
                "message": {
                    "author": {"role": "assistant"},
                    "metadata": {"is_visually_hidden_from_conversation": True},
                    "content": {"content_type": "text", "parts": ["hidden text"]},
                },
            }
        )
        self.assertEqual(self.state.scan.message, "")
        self._feed(
            {
                "conversation_id": "conv-5",
                "message": {
                    "author": {"role": "assistant"},
                    "channel": "analysis",
                    "content": {"content_type": "text", "parts": ["analysis text"]},
                },
            }
        )
        self.assertEqual(self.state.scan.message, "")
        self._feed(
            {
                "conversation_id": "conv-5",
                "message": {
                    "author": {"role": "assistant"},
                    "channel": "final",
                    "recipient": "all",
                    "content": {"content_type": "text", "parts": ["final text"]},
                },
            }
        )
        self.assertEqual(self.state.scan.message, "final text")

    def test_annotation_markers_are_stripped(self) -> None:
        self._feed(
            {
                "conversation_id": "conv-6",
                "message": {
                    "author": {"role": "assistant"},
                    "content": {
                        "content_type": "text",
                        "parts": ["hello\ue200cite\ue201 world"],
                    },
                },
            }
        )
        self.assertEqual(self.state.scan.message, "hello world")

    def test_non_json_payload_still_records_ids(self) -> None:
        self._feed('{"conversation_id":"conv-7"} trailing junk with sediment://sed-9')
        self.assertEqual(self.state.scan.conversation_id, "conv-7")
        self.assertIn("sed-9", self.state.scan.sediment_ids)


class ScanStreamTests(unittest.TestCase):
    def test_scan_stream_reads_until_done_and_closes(self) -> None:
        response = FakeResponse(
            [
                _sse({"conversation_id": "conv-8"}),
                b"",
                _sse({"type": "server_ste_metadata", "metadata": {"tool_invoked": True}}),
                _sse(
                    {
                        "message": {
                            "author": {"role": "tool"},
                            "metadata": {"async_task_type": "image_gen"},
                            "content": {
                                "content_type": "multimodal_text",
                                "parts": [
                                    {
                                        "content_type": "image_asset_pointer",
                                        "asset_pointer": "file-service://file_00000000cccccccccccccccc",
                                    }
                                ],
                            },
                        }
                    }
                ),
                b"data: [DONE]",
                b"data: ignored-after-done",
            ]
        )
        client = upstream_client.ChatGPTClient("fake-token")
        try:
            scan = client.scan_stream(response, hard_cap_seconds=5)
        finally:
            client.close()
        self.assertEqual(scan.conversation_id, "conv-8")
        self.assertIn("file_00000000cccccccccccccccc", scan.file_ids)
        self.assertTrue(response.closed)


class PromptTests(unittest.TestCase):
    def test_build_image_prompt_appends_size_and_quality(self) -> None:
        self.assertEqual(
            upstream_client.build_image_prompt("a cat", "1024x1024", "high"),
            "a cat\n\n输出图片尺寸为 1024x1024。输出图片质量为 high。",
        )
        self.assertEqual(upstream_client.build_image_prompt(" a cat ", None, "auto"), "a cat")

    def test_upstream_model_strips_plan_prefix(self) -> None:
        self.assertEqual(upstream_client.upstream_model_for("plus-gpt-image-2", "auto"), "gpt-image-2")
        self.assertEqual(upstream_client.upstream_model_for("gpt-image-2", "auto"), "gpt-image-2")
        self.assertEqual(upstream_client.upstream_model_for("gpt-image-2.6-flare", "auto"), "gpt-image-2.6-flare")
        self.assertEqual(upstream_client.upstream_model_for("gpt-image-2.6", "auto"), "gpt-image-2.6")
        self.assertEqual(upstream_client.upstream_model_for("", "m"), "m")

    def test_content_policy_detection(self) -> None:
        self.assertTrue(upstream_client.is_content_policy_message("抱歉，我不能生成这个"))
        self.assertFalse(upstream_client.is_content_policy_message("这是生成的图片描述"))


class PowTests(unittest.TestCase):
    def test_legacy_requirements_token_has_expected_prefix(self) -> None:
        token = pow_module.build_legacy_requirements_token("ua-test")
        self.assertTrue(token.startswith("gAAAAAC"))
        self.assertGreater(len(token), 32)

    def test_proof_token_solves_easy_difficulty(self) -> None:
        token = pow_module.build_proof_token("seed-value", "00", "ua-test")
        self.assertTrue(token.startswith("gAAAAAB"))

    def test_proof_token_rejects_bad_difficulty(self) -> None:
        for difficulty in ("zz", "", "0"):
            with self.subTest(difficulty=difficulty):
                with self.assertRaises(RuntimeError):
                    pow_module.build_proof_token("seed", difficulty, "ua-test")

    def test_parse_pow_resources_extracts_script_and_build(self) -> None:
        html = (
            '<html data-build="c/abc/_">'
            '<script src="/backend-api/sentinel/sdk.js?build=1"></script>'
            "</html>"
        )
        sources, data_build = pow_module.parse_pow_resources(html)
        self.assertIn("/backend-api/sentinel/sdk.js?build=1", sources)
        self.assertEqual(data_build, "c/abc/_")

    def test_parse_pow_resources_falls_back_on_garbage(self) -> None:
        sources, data_build = pow_module.parse_pow_resources("<html")
        self.assertEqual(sources, [pow_module.DEFAULT_POW_SCRIPT])
        self.assertEqual(data_build, "")


class TurnstileTests(unittest.TestCase):
    def test_garbage_input_returns_none(self) -> None:
        for value in ("", "not-base64", "eA=="):
            with self.subTest(value=value):
                self.assertIsNone(solve_turnstile_token(value, "token"))


class ImageInfoTests(unittest.TestCase):
    def _png(self, width: int = 640, height: int = 480) -> bytes:
        return (
            b"\x89PNG\r\n\x1a\n"
            + (13).to_bytes(4, "big")
            + b"IHDR"
            + width.to_bytes(4, "big")
            + height.to_bytes(4, "big")
            + b"\x08\x06\x00\x00\x00"
        )

    def _jpeg(self, width: int = 320, height: int = 200) -> bytes:
        return (
            b"\xff\xd8"
            + b"\xff\xc0\x00\x11\x08"
            + height.to_bytes(2, "big")
            + width.to_bytes(2, "big")
            + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        )

    def _webp(self, width: int = 512, height: int = 300) -> bytes:
        return (
            b"RIFF"
            + (30).to_bytes(4, "little")
            + b"WEBP"
            + b"VP8X"
            + (10).to_bytes(4, "little")
            + b"\x00\x00\x00\x00"
            + (width - 1).to_bytes(3, "little")
            + (height - 1).to_bytes(3, "little")
        )

    def test_detects_formats_and_dimensions(self) -> None:
        self.assertEqual(detect_mime(self._png()), "image/png")
        self.assertEqual(image_dimensions(self._png()), (640, 480))
        self.assertEqual(detect_mime(self._jpeg()), "image/jpeg")
        self.assertEqual(image_dimensions(self._jpeg()), (320, 200))
        self.assertEqual(detect_mime(self._webp()), "image/webp")
        self.assertEqual(image_dimensions(self._webp()), (512, 300))

    def test_unknown_binary_returns_none(self) -> None:
        self.assertIsNone(detect_mime(b"not-an-image"))
        self.assertIsNone(image_dimensions(b"not-an-image"))
        self.assertIsNone(image_info(b"not-an-image"))

    def test_image_info_falls_back_to_one_pixel(self) -> None:
        mime, width, height = image_info(b"\x89PNG\r\n\x1a\nshort", filename="a.png")
        self.assertEqual((mime, width, height), ("image/png", 1, 1))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
