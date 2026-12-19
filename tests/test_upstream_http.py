from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace

from app.upstream.client import ChatGPTClient
from app.upstream.http import HttpSession, Response, ResponseTooLargeError


class RawResponse:
    def __init__(self, *, content=b"", headers=None, stream=None, chunks=None):
        self.status_code = 200
        self.headers = headers or {}
        self.content = content
        self.stream = stream
        self.chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size=65536):
        if self.chunks is not None:
            yield from self.chunks

    def iter_lines(self):
        return iter(())

    def close(self):
        self.closed = True


class ResponseLifecycleTests(unittest.TestCase):
    def test_read_all_handles_stream_content_and_content_length_limit(self):
        self.assertEqual(Response(RawResponse(chunks=[b"ab", b"cd"])).read_all(max_bytes=4), b"abcd")
        raw = RawResponse(chunks=[b"abc", b"def"])
        response = Response(raw)
        with self.assertRaises(ResponseTooLargeError):
            response.read_all(max_bytes=5)
        self.assertTrue(raw.closed)
        raw = RawResponse(content=b"tiny", headers={"Content-Length": "8"})
        with self.assertRaises(ResponseTooLargeError):
            Response(raw).read_all(max_bytes=7)
        self.assertTrue(raw.closed)

    def test_context_manager_closes_response(self):
        raw = RawResponse(content=b"ok")
        with Response(raw) as response:
            self.assertEqual(response.content, b"ok")
        self.assertTrue(raw.closed)

    def test_external_upload_and_download_have_no_chatgpt_auth_headers(self):
        calls = []
        raw_responses = []
        client = ChatGPTClient("bearer-secret")

        default_headers = client._session.headers()
        self.assertFalse(any(key.lower() == "authorization" for key in default_headers))
        self.assertFalse(any(key.lower().startswith("oai-") for key in default_headers))
        self.assertFalse(any(key.lower().startswith("sec-fetch-") for key in default_headers))

        class Session:
            def __init__(self):
                self.headers = dict(default_headers)

            def _headers(self, kwargs):
                return {**self.headers, **kwargs.get("headers", {})}

            def _response(self, **kwargs):
                raw = RawResponse(**kwargs)
                raw_responses.append(raw)
                return Response(raw)

            def post(self, url, **kwargs):
                calls.append(("POST", url, self._headers(kwargs)))
                if url.endswith("/backend-api/files"):
                    payload = b'{"file_id":"file-test","upload_url":"https://upload.example/signed"}'
                else:
                    payload = b"{}"
                return self._response(content=payload)

            def put(self, url, **kwargs):
                calls.append(("PUT", url, self._headers(kwargs)))
                return self._response()

            def get(self, url, **kwargs):
                calls.append(("GET", url, self._headers(kwargs)))
                return self._response(chunks=[b"image-bytes"])

            def close(self):
                pass

        client._session = Session()
        # Minimal valid PNG header accepted by image_info.
        png = b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + (1).to_bytes(4, "big") * 2 + b"\x08\x06\x00\x00\x00"
        client.upload_image(png)
        self.assertEqual(client.download_image_bytes(["https://download.example/signed"]), [b"image-bytes"])
        external = [call for call in calls if "example" in call[1]]
        self.assertEqual({call[0] for call in external}, {"PUT", "GET"})
        for _, _, headers in external:
            lowered = {key.lower(): value for key, value in headers.items()}
            self.assertNotIn("authorization", lowered)
            self.assertFalse(any(key.startswith("oai-") for key in lowered))
        self.assertTrue(raw_responses)
        self.assertTrue(all(raw.closed for raw in raw_responses))
        client.close()


class WatchdogTests(unittest.TestCase):
    def test_watchdog_closes_blocked_sse_response(self):
        class Blocked:
            def __init__(self):
                self.closed = threading.Event()

            def iter_lines(self):
                self.closed.wait(3)
                if self.closed.is_set():
                    raise OSError("transport closed")
                yield b"data: late"

            def close(self):
                self.closed.set()

        raw = Blocked()
        response = Response(raw)
        client = ChatGPTClient("token")
        started = time.monotonic()
        result = client.scan_stream(response, hard_cap_seconds=1.0)
        elapsed = time.monotonic() - started
        client.close()
        self.assertTrue(raw.closed.is_set())
        self.assertLess(elapsed, 2.0)
        self.assertEqual(result.conversation_id, "")


if __name__ == "__main__":
    unittest.main()
