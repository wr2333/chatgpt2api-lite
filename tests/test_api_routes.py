"""Phase 4D 图片 API transport shell：路由白名单、错误/头契约与 multipart 解析。

本机缺 fastapi/httpx 时只运行静态与纯解析检查，并如实 skip HTTP 流程；绝不把
skip 当作通过，也不访问任何真实凭据目录或网络。
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.api.multipart import FormPart, MultipartError, parse_multipart
from app.images import models as image_models
from tests.support import HAS_FASTAPI, settings_for

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
ROUTES_SOURCE = APP / "api" / "routes.py"
MULTIPART_SOURCE = APP / "api" / "multipart.py"
MAIN_SOURCE = APP / "main.py"

if HAS_FASTAPI:
    from fastapi.testclient import TestClient

    from app import bootstrap
    from app.api_keys.service import ApiKeyService
    from app.db import connect
    from app.main import create_app
    from app.security.aead import FieldCipher

ROUTE_DECORATOR_RE = re.compile(r'^@router\.(get|post)\("([^"]+)"\)$', re.MULTILINE)
EXPECTED_ROUTES = {
    ("get", "/v1/models"),
    ("post", "/v1/images/generations"),
    ("post", "/v1/images/edits"),
}

FORBIDDEN_PATH_LITERALS = (
    "/media",
    "/health",
    "/chat",
    "/responses",
    "/anthropic",
    "/oauth",
    "WebSocket",
)

FORBIDDEN_SOURCE_MARKERS = (
    "add_api_route",
    "add_route",
    "include_router",
    "APIRouter(prefix",
    "@router.put",
    "@router.patch",
    "@router.delete",
    "@router.head",
    "@router.options",
    "accountFile",
    "read_temporary_credentials",
    "httpx",
    "requests",
    "curl_cffi",
    "urllib",
    "socket",
    "subprocess",
    "media_dir",
    "media_tmp_dir",
    "write_bytes",
    "write_text",
    "print(",
)

REQUIRED_SOURCE_MARKERS = (
    "from app.upstream.gateway import GenerationOutcome, ImageGateway",
    "from app.upstream.models import IMAGE_CATALOG",
    "from app.upstream.errors import UpstreamError, api_error_code",
    "IMAGE_CATALOG.resolve_generation(",
    "IMAGE_CATALOG.resolve_edit(",
    "run_in_threadpool(",
    "ImageGateway(",
    "Cache-Control",
    "X-Content-Type-Options",
    "api_errors.error_spec(",
    "api_errors.error_body(",
)

FORBIDDEN_HTTP_PATHS = (
    "/v1/chat/completions",
    "/v1/responses",
    "/v1/embeddings",
    "/v1/audio/speech",
    "/v1/images/variations",
    "/media/images/deadbeef",
    "/healthz",
    "/health",
    "/chat",
    "/responses",
    "/anthropic",
    "/oauth/callback",
)

BOUNDARY = "phase4d-boundary-0123456789"


def _part(
    name: str,
    *,
    data: bytes = b"",
    filename: str | None = None,
    mime: str | None = None,
) -> bytes:
    disposition = f'form-data; name="{name}"'
    if filename is not None:
        disposition += f'; filename="{filename}"'
    lines = [f"Content-Disposition: {disposition}"]
    if mime is not None:
        lines.append(f"Content-Type: {mime}")
    head = "\r\n".join(lines).encode("utf-8")
    return b"--" + BOUNDARY.encode() + b"\r\n" + head + b"\r\n\r\n" + data + b"\r\n"


def _multipart(*parts: bytes, closing: bool = True) -> bytes:
    tail = b"--" + BOUNDARY.encode() + (b"--\r\n" if closing else b"\r\n")
    return b"".join(parts) + tail


def _content_type() -> str:
    return f"multipart/form-data; boundary={BOUNDARY}"


def _routes():
    """导入 ``app.api.routes`` 的纯解析 helper。

    本机缺 fastapi 时注入最小 stub（只提供 APIRouter/Request/Response），
    不注册路由、不启动应用，因此可以直接测试纯解析函数；依赖可用时走真实
    FastAPI。无论哪种情况，HTTP 流程仍由 ``ApiHttpTests`` 在缺依赖时 skip。
    """
    cached = sys.modules.get("app.api.routes")
    if cached is not None:
        return cached
    if HAS_FASTAPI:
        from app.api import routes as routes_module

        return routes_module

    class _Router:
        def get(self, *args, **kwargs):
            return lambda function: function

        post = get

    class _Response:
        def __init__(self, *args, **kwargs) -> None:
            self.headers: dict[str, str] = {}

    class _Request:
        pass

    fastapi_stub = types.ModuleType("fastapi")
    fastapi_stub.APIRouter = _Router
    fastapi_stub.Request = _Request
    responses_stub = types.ModuleType("fastapi.responses")
    responses_stub.JSONResponse = _Response
    responses_stub.Response = _Response
    fastapi_stub.responses = responses_stub
    saved = {name: sys.modules.get(name) for name in ("fastapi", "fastapi.responses")}
    sys.modules["fastapi"] = fastapi_stub
    sys.modules["fastapi.responses"] = responses_stub
    try:
        from app.api import routes as routes_module
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    return routes_module


class ApiRouteStaticTests(unittest.TestCase):
    def test_route_decorators_are_exact_whitelist(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        actual = set(ROUTE_DECORATOR_RE.findall(source))
        self.assertEqual(actual, EXPECTED_ROUTES)

    def test_no_other_route_registration_helpers(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        for forbidden in FORBIDDEN_SOURCE_MARKERS:
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_no_streaming_or_media_path_literals(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        for forbidden in FORBIDDEN_PATH_LITERALS:
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_main_wires_exactly_admin_and_api_routers_with_static(self) -> None:
        source = MAIN_SOURCE.read_text(encoding="utf-8")
        self.assertIn("from app.admin.routes import router as admin_router", source)
        self.assertIn("from app.api.routes import router as api_router", source)
        self.assertIn("from app.api.tasks import router as tasks_router", source)
        self.assertIn("from app.media.routes import router as media_router", source)
        self.assertIn("application.include_router(admin_router)", source)
        self.assertIn("application.include_router(api_router)", source)
        self.assertIn("application.include_router(tasks_router)", source)
        self.assertIn("application.include_router(media_router)", source)
        self.assertEqual(source.count("include_router("), 4)
        self.assertEqual(source.count(".mount("), 1)
        self.assertIn('application.mount("/static", StaticFiles(', source)
        self.assertIn("docs_url=None", source)
        self.assertIn("redoc_url=None", source)
        self.assertIn("openapi_url=None", source)

    def test_responses_are_no_store_and_nosniff_from_fixed_error_table(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.assertIn('response.headers["Cache-Control"] = "no-store"', source)
        self.assertIn('response.headers["X-Content-Type-Options"] = "nosniff"', source)
        self.assertIn("api_errors.error_spec(", source)
        self.assertIn("api_errors.error_body(", source)
        self.assertIn("api_errors.MEDIA_STORAGE_FULL", source)
        self.assertIn("api_errors.PAYLOAD_TOO_LARGE", source)
        self.assertIn("authenticate(", source)
        self.assertIn("FieldCipher.from_secrets_dir(", source)
        self.assertIn("ApiKeyService(", source)
        # 只在 finally 关闭连接，不把连接/密钥放进 app.state。
        self.assertIn("finally:", source)
        self.assertIn("conn.close()", source)
        self.assertNotIn("app.state.api", source)

    def test_router_delegates_to_upstream_gateway(self) -> None:
        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        for marker in REQUIRED_SOURCE_MARKERS:
            with self.subTest(marker=marker):
                self.assertIn(marker, source)

    def test_error_catalog_exposes_payload_too_large_413(self) -> None:
        from app.api import errors

        spec = errors.error_spec(errors.PAYLOAD_TOO_LARGE)
        self.assertEqual(spec.code, "payload_too_large")
        self.assertEqual(spec.status, 413)
        self.assertEqual(spec.error_type, "invalid_request_error")
        self.assertIsNone(spec.param)
        self.assertEqual(errors.error_body("payload_too_large").code, "payload_too_large")

    def test_multipart_parser_has_no_framework_or_io(self) -> None:
        source = MULTIPART_SOURCE.read_text(encoding="utf-8")
        for forbidden in (
            "fastapi",
            "starlette",
            "httpx",
            "requests",
            "socket",
            "sqlite3",
            "open(",
            "pathlib",
            "subprocess",
            "logging",
            "print(",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


class MultipartParserTests(unittest.TestCase):
    def test_parses_repeated_image_fields_in_order(self) -> None:
        body = _multipart(
            _part("prompt", data="hello".encode()),
            _part("model", data="test-model".encode()),
            _part("image", data=b"aaa", filename="a.png", mime="image/png"),
            _part("image[]", data=b"bbbb", filename="b.png", mime="image/png"),
            _part("mask", data=b"cccc", filename="m.png", mime="image/png"),
        )
        parts = parse_multipart(_content_type(), body)
        self.assertEqual(
            [(part.name, part.data) for part in parts],
            [
                ("prompt", b"hello"),
                ("model", b"test-model"),
                ("image", b"aaa"),
                ("image[]", b"bbbb"),
                ("mask", b"cccc"),
            ],
        )
        self.assertEqual(parts[0].is_file, False)
        self.assertEqual(parts[2].is_file, True)
        self.assertEqual(parts[2].filename, "a.png")
        self.assertEqual(parts[2].mime, "image/png")

    def test_empty_filename_is_normalized_to_text_part(self) -> None:
        parts = parse_multipart(
            _content_type(),
            _multipart(_part("mask", filename="", data=b"")),
        )
        self.assertEqual(len(parts), 1)
        self.assertIsNone(parts[0].filename)
        self.assertFalse(parts[0].is_file)

    def test_no_parts_is_valid(self) -> None:
        self.assertEqual(parse_multipart(_content_type(), _multipart()), ())

    def test_rejects_non_multipart_content_type(self) -> None:
        for content_type in (
            "application/json",
            "multipart/form-data",
            "multipart/form-data; boundary=",
            "",
            None,
            7,
        ):
            with self.subTest(content_type=content_type):
                with self.assertRaises(MultipartError):
                    parse_multipart(content_type, _multipart())

    def test_rejects_duplicate_or_malformed_boundary_parameter(self) -> None:
        body = _multipart(_part("prompt", data=b"x"))
        for content_type in (
            f"multipart/form-data; boundary={BOUNDARY}; boundary={BOUNDARY}",
            f'multipart/form-data; boundary="{BOUNDARY}"x',
            "multipart/form-data; boundary=" + "a" * 71,
        ):
            with self.subTest(content_type=content_type):
                with self.assertRaises(MultipartError):
                    parse_multipart(content_type, body)

    def test_accepts_quoted_boundary(self) -> None:
        body = _multipart(_part("prompt", data=b"x"))
        parts = parse_multipart(f'multipart/form-data; boundary="{BOUNDARY}"', body)
        self.assertEqual(parts[0].data, b"x")

    def test_rejects_missing_closing_delimiter(self) -> None:
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), _multipart(closing=False))

    def test_rejects_lf_only_body(self) -> None:
        body = _multipart(_part("prompt", data=b"x")).replace(b"\r\n", b"\n")
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), body)

    def test_rejects_missing_or_duplicate_disposition_headers(self) -> None:
        missing = (
            b"--"
            + BOUNDARY.encode()
            + b"\r\nContent-Type: text/plain\r\n\r\nx\r\n"
            + b"--"
            + BOUNDARY.encode()
            + b"--\r\n"
        )
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), missing)

        duplicated = (
            b"--"
            + BOUNDARY.encode()
            + b'\r\nContent-Disposition: form-data; name="prompt"\r\n'
            + b'Content-Disposition: form-data; name="prompt"\r\n\r\nx\r\n'
            + b"--"
            + BOUNDARY.encode()
            + b"--\r\n"
        )
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), duplicated)

    def test_rejects_folded_or_invalid_headers(self) -> None:
        folded = (
            b"--"
            + BOUNDARY.encode()
            + b'\r\nContent-Disposition: form-data;\r\n name="prompt"\r\n\r\nx\r\n'
            + b"--"
            + BOUNDARY.encode()
            + b"--\r\n"
        )
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), folded)
        bad_name = _multipart(_part("bad name!", data=b"x"))
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), bad_name)
        control = _multipart(_part("prompt", data=b"x")).replace(
            b'name="prompt"', b'name="pro\x01mpt"'
        )
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), control)

    def test_part_limit_is_enforced(self) -> None:
        body = _multipart(*[_part("prompt", data=b"x") for _ in range(3)])
        with self.assertRaises(MultipartError):
            parse_multipart(_content_type(), body, max_parts=2)

    def test_rejects_non_bytes_body(self) -> None:
        for body in ("text", 7, None, bytearray(b"x")):
            with self.subTest(body=body):
                with self.assertRaises(MultipartError):
                    parse_multipart(_content_type(), body)

    def test_repr_never_shows_filename_or_content(self) -> None:
        part = FormPart(name="image", filename="secret.png", data=b"payload")
        text = repr(part)
        self.assertNotIn("secret.png", text)
        self.assertNotIn("payload", text)


class GenerationPayloadParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.routes = _routes()

    def test_parses_json_object_and_ignores_unknown_fields(self) -> None:
        payload = self.routes._parse_generation_payload(
            b'{"prompt":"a cat","model":"m","unknown":{"nested":[1,2]}}'
        )
        self.assertEqual(payload["prompt"], "a cat")
        self.assertEqual(payload["unknown"], {"nested": [1, 2]})

    def test_deeply_nested_json_is_folded_to_invalid_request(self) -> None:
        # 40001 字节 < MAX_BODY_BYTES 65536；深层嵌套可能触发 RecursionError，
        # 即使解析成功也不是 object，两种结果都必须固定 invalid_request。
        depth = 20_000
        body = b"[" * depth + b"0" + b"]" * depth
        self.assertLessEqual(len(body), 65536)
        with self.assertRaises(image_models.ImageContractError) as caught:
            self.routes._parse_generation_payload(body)
        self.assertEqual(caught.exception.code, image_models.INVALID_REQUEST)
        self.assertEqual(str(caught.exception), image_models.INVALID_REQUEST)

    def test_recursion_error_is_folded_without_leak(self) -> None:
        with mock.patch.object(
            self.routes.json, "loads", side_effect=RecursionError("secret-value")
        ):
            with self.assertRaises(image_models.ImageContractError) as caught:
                self.routes._parse_generation_payload(b"{}")
        self.assertEqual(caught.exception.code, image_models.INVALID_REQUEST)
        self.assertEqual(str(caught.exception), image_models.INVALID_REQUEST)
        self.assertNotIn("secret-value", repr(caught.exception))

    def test_any_parse_value_error_is_folded_without_leak(self) -> None:
        for error in (ValueError("secret-value"), json.JSONDecodeError("secret", "x", 0)):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(self.routes.json, "loads", side_effect=error):
                    with self.assertRaises(image_models.ImageContractError) as caught:
                        self.routes._parse_generation_payload(b"{}")
                self.assertEqual(caught.exception.code, image_models.INVALID_REQUEST)
                self.assertEqual(str(caught.exception), image_models.INVALID_REQUEST)
                self.assertNotIn("secret", repr(caught.exception))

    def test_programming_errors_are_not_swallowed(self) -> None:
        # 只折叠 UnicodeDecodeError/ValueError/RecursionError：内存或属性类缺陷必须暴露。
        for error_type in (MemoryError, AttributeError):
            with self.subTest(error=error_type.__name__):
                with mock.patch.object(
                    self.routes.json, "loads", side_effect=error_type("secret-value")
                ):
                    with self.assertRaises(error_type):
                        self.routes._parse_generation_payload(b"{}")

    def test_bad_bodies_are_invalid_request(self) -> None:
        for body in (b"", b"{", b"[]", b"null", b'"text"', b"not json", b"\xff"):
            with self.subTest(body=body):
                with self.assertRaises(image_models.ImageContractError) as caught:
                    self.routes._parse_generation_payload(body)
                self.assertEqual(caught.exception.code, image_models.INVALID_REQUEST)

    def test_base_exception_is_not_swallowed(self) -> None:
        with mock.patch.object(self.routes.json, "loads", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.routes._parse_generation_payload(b"{}")


class FormIntParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.routes = _routes()

    def test_missing_defaults_to_one(self) -> None:
        self.assertEqual(self.routes._form_int(None), 1)

    def test_accepts_small_digits_with_leading_zeros(self) -> None:
        for text, expected in (("1", 1), ("4", 4), ("0002", 2), ("0000000001", 1)):
            with self.subTest(text=text):
                self.assertEqual(self.routes._form_int(text), expected)

    def test_rejects_non_ascii_signs_and_whitespace_without_leak(self) -> None:
        cases = (
            "",
            " ",
            " 1",
            "1 ",
            "+1",
            "-1",
            "1.0",
            "0x10",
            "\u0661",
            "\uff11",
            "1_0",
            "nine",
            "\t1",
        )
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(image_models.ImageContractError) as caught:
                    self.routes._form_int(text)
                self.assertEqual(caught.exception.code, image_models.INVALID_N)
                self.assertEqual(str(caught.exception), image_models.INVALID_N)
                self.assertNotIn("nine", repr(caught.exception))

    def test_overlong_digits_never_raise_bare_value_error(self) -> None:
        # CPython 3.11+ 对 >4300 位的 int(str) 抛 ValueError：必须在 helper 内折叠。
        for digits in (4300, 4301, 10_000):
            with self.subTest(digits=digits):
                value = "9" * digits
                with self.assertRaises(image_models.ImageContractError) as caught:
                    self.routes._form_int(value)
                self.assertEqual(caught.exception.code, image_models.INVALID_N)
                self.assertEqual(str(caught.exception), image_models.INVALID_N)
                self.assertNotIn(value, repr(caught.exception))

    def test_edit_form_n_overlong_or_malformed_is_invalid_n(self) -> None:
        for text in (b"9" * 5000, b"+" + b"2", b" 2", b"2.0"):
            with self.subTest(text=text[:16]):
                parts = (
                    FormPart("prompt", data=b"x"),
                    FormPart("model", data=b"m"),
                    FormPart("image", filename="a.png", data=b"\x89PNG"),
                    FormPart("n", data=text),
                )
                with self.assertRaises(image_models.ImageContractError) as caught:
                    self.routes._build_edit_request(parts)
                self.assertEqual(caught.exception.code, image_models.INVALID_N)
                self.assertEqual(str(caught.exception), image_models.INVALID_N)


class _BodyRequest:
    def __init__(
        self, *, declared: str | None = None, chunks: tuple[bytes, ...] = ()
    ) -> None:
        self.headers = {} if declared is None else {"content-length": declared}
        self._chunks = chunks

    async def stream(self):
        for chunk in self._chunks:
            yield chunk


class RequestBodyLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.routes = _routes()

    def test_overlong_declared_length_is_fixed_413_not_value_error(self) -> None:
        request = _BodyRequest(declared="9" * 5000)
        with self.assertRaises(self.routes._PayloadTooLarge):
            asyncio.run(self.routes._read_body(request, 1024))

    def test_declared_length_with_leading_zeroes_still_reads_body(self) -> None:
        request = _BodyRequest(declared="0004", chunks=(b"abcd",))
        self.assertEqual(asyncio.run(self.routes._read_body(request, 4)), b"abcd")

    def test_malformed_declared_length_is_fixed_413_not_bare_error(self) -> None:
        # ``"\xb2".isdigit()`` 为 True 但 ``int`` 抛 ValueError；Unicode 数字、
        # 符号、空白、混合输入都必须固定 413，绝不漏出裸异常或输入文本。
        cases = (
            "\xb2",  # ² 上标数字：isdigit 为真、int 抛 ValueError
            "\u0661",  # ١ Arabic-Indic
            "\uff11",  # １ 全角
            "\u00bd",  # ½
            "+4",
            "-4",
            "4.0",
            "0x4",
            " 4",
            "4 ",
            "4\t",
            "\t4",
            "4 4",
            "4,5",
            "1_0",
            "",
            "four",
            "²0",
        )
        for declared in cases:
            with self.subTest(declared=declared):
                request = _BodyRequest(declared=declared, chunks=(b"abcd",))
                with self.assertRaises(self.routes._PayloadTooLarge) as caught:
                    asyncio.run(self.routes._read_body(request, 1024))
                self.assertEqual(str(caught.exception), "")
                if declared:
                    self.assertNotIn(declared, repr(caught.exception))

    def test_declared_length_over_limit_is_fixed_413(self) -> None:
        request = _BodyRequest(declared="1025", chunks=(b"abcd",))
        with self.assertRaises(self.routes._PayloadTooLarge):
            asyncio.run(self.routes._read_body(request, 1024))

    def test_declared_length_exactly_at_limit_is_accepted(self) -> None:
        request = _BodyRequest(declared="01024", chunks=(b"abcd",))
        self.assertEqual(asyncio.run(self.routes._read_body(request, 1024)), b"abcd")

    def test_streamed_total_over_limit_is_payload_too_large(self) -> None:
        request = _BodyRequest(chunks=(b"abc", b"de"))
        with self.assertRaises(self.routes._PayloadTooLarge):
            asyncio.run(self.routes._read_body(request, 4))


@unittest.skipUnless(HAS_FASTAPI, "本机未安装 fastapi/httpx（禁止联网安装）")
class ApiHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = settings_for(Path(self._tmp.name), MAX_BODY_BYTES="65536")
        patcher = mock.patch(
            "app.main.bootstrap",
            functools.partial(bootstrap.bootstrap, allow_non_posix=os.name != "posix"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        from app.api import routes as api_routes

        self.routes_module = api_routes
        cipher_patcher = mock.patch.object(
            api_routes,
            "_open_cipher",
            lambda paths: FieldCipher.from_secrets_dir(
                paths.secrets_dir, allow_non_posix=os.name != "posix"
            ),
        )
        cipher_patcher.start()
        self.addCleanup(cipher_patcher.stop)
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.token = self._create_key("test-key")

    def _fake_outcome(self, count: int = 1):
        from app.media.models import StoredImage
        from app.upstream.gateway import GenerationOutcome

        images = tuple(
            StoredImage(
                id=f"{index:032x}",
                account_id=None,
                format="png",
                bytes=8,
                sha256="a" * 64,
                path=f"images/{index:032x}.png",
                created_at="2026-01-01T00:00:00.000000Z",
                expires_at=None,
                deleted_at=None,
            )
            for index in range(1, count + 1)
        )
        return GenerationOutcome(
            images=images,
            payloads=tuple(b"PNGDATA" for _ in images),
            urls=tuple(
                f"https://api.example.test/media/images/{item.id}" for item in images
            ),
            account_id="f" * 32,
        )

    def _patch_gateway(self, *, outcome=None, error=None):
        fake = mock.Mock(return_value=outcome or self._fake_outcome(), side_effect=error)
        patcher = mock.patch.object(self.routes_module, "_run_gateway", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def _create_key(self, name: str) -> str:
        conn = connect(self.settings.paths.db_path)
        try:
            cipher = FieldCipher.from_secrets_dir(
                self.settings.paths.secrets_dir, allow_non_posix=os.name != "posix"
            )
            return ApiKeyService(conn, cipher).create(name).token
        finally:
            conn.close()

    def _auth_headers(self, token: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token or self.token}"}

    def _post_json(self, path: str, payload: object, *, token: str | None = None):
        return self.client.post(
            path,
            content=json.dumps(payload).encode("utf-8"),
            headers={**self._auth_headers(token), "Content-Type": "application/json"},
        )

    def _assert_secure_headers(self, response) -> None:
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")

    def _assert_error(self, response, status: int, code: str) -> None:
        self.assertEqual(response.status_code, status, msg=response.text)
        self._assert_secure_headers(response)
        body = response.json()
        self.assertEqual(set(body), {"error"})
        self.assertEqual(body["error"]["code"], code)
        self.assertIsInstance(body["error"]["message"], str)
        self.assertTrue(body["error"]["message"])
        self.assertNotIn("data", body)
        self.assertNotIn("sqlite", response.text.lower())

    def test_models_and_generations_require_api_key(self) -> None:
        fake = "sk-not-a-real-key"
        for method, path in (
            ("get", "/v1/models"),
            ("post", "/v1/images/generations"),
            ("post", "/v1/images/edits"),
        ):
            with self.subTest(path=path):
                response = getattr(self.client, method)(path)
                self._assert_error(response, 401, "authentication_failed")
                self.assertNotIn(fake, response.text)
                denied = getattr(self.client, method)(
                    path, headers={"Authorization": f"Bearer {fake}"}
                )
                self._assert_error(denied, 401, "authentication_failed")
                self.assertNotIn(fake, denied.text)

    def test_models_returns_image_catalog(self) -> None:
        response = self.client.get("/v1/models", headers=self._auth_headers())
        self.assertEqual(response.status_code, 200)
        self._assert_secure_headers(response)
        body = response.json()
        self.assertEqual(body["object"], "list")
        ids = [item["id"] for item in body["data"]]
        self.assertIn("gpt-image-2", ids)
        self.assertEqual(ids.count("gpt-image-2"), 1)
        for model_id in (
            "gpt-image-2.5-flare",
            "gpt-image-2.5-sunburst",
            "gpt-image-2.5",
            "gpt-image-2.6-flare",
            "gpt-image-2.6-sunburst",
            "gpt-image-2.6",
        ):
            self.assertIn(model_id, ids)
            self.assertEqual(ids.count(model_id), 1)

    def test_cors_allows_cross_origin_reads(self) -> None:
        response = self.client.get(
            "/v1/models",
            headers={**self._auth_headers(), "Origin": "https://app.example.test"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("access-control-allow-origin"), "*")

    def test_generations_valid_request_returns_urls(self) -> None:
        self._patch_gateway(outcome=self._fake_outcome(2))
        response = self._post_json(
            "/v1/images/generations",
            {
                "prompt": "a cat",
                "model": "gpt-image-2",
                "n": 2,
                "size": "1024x1024",
                "quality": "high",
                "response_format": "url",
                "stream": False,
                "unknown_field": {"ignored": True},
            },
        )
        self.assertEqual(response.status_code, 200, msg=response.text)
        self._assert_secure_headers(response)
        body = response.json()
        self.assertEqual(len(body["data"]), 2)
        for item in body["data"]:
            self.assertTrue(
                item["url"].startswith("https://api.example.test/media/images/")
            )
            self.assertEqual(set(item), {"url", "revised_prompt"})

    def test_image_output_parameters_propagate_for_json_and_multipart_routes(self) -> None:
        captured = self._patch_gateway()
        generation = self._post_json(
            "/v1/images/generations",
            {
                "prompt": "p", "model": "gpt-image-2", "output_format": "webp",
                "output_compression": 60, "background": "transparent", "moderation": "low",
            },
        )
        self.assertEqual(generation.status_code, 200, msg=generation.text)
        contract = captured.call_args.args[2]
        self.assertEqual(
            (contract.output_format, contract.output_compression, contract.background, contract.moderation),
            ("webp", 60, "transparent", "low"),
        )

        import base64

        image_data = b"\x89PNG\r\n\x1a\nimage"
        json_edit = self._post_json(
            "/v1/images/edits",
            {
                "prompt": "p", "model": "gpt-image-2",
                "image": base64.b64encode(image_data).decode("ascii"),
                "output_format": "png", "output_compression": 25,
                "background": "auto", "moderation": "auto",
            },
        )
        self.assertEqual(json_edit.status_code, 200, msg=json_edit.text)
        contract = captured.call_args.args[2]
        self.assertEqual(
            (contract.output_format, contract.output_compression, contract.background, contract.moderation),
            ("png", 25, "auto", "auto"),
        )

        multipart_body = _multipart(
            _part("prompt", data=b"p"),
            _part("model", data=b"gpt-image-2"),
            _part("image", data=image_data, filename="input.png", mime="image/png"),
            _part("output_format", data=b"jpeg"),
            _part("output_compression", data=b"80"),
            _part("background", data=b"opaque"),
            _part("moderation", data=b"low"),
        )
        multipart_edit = self.client.post(
            "/v1/images/edits", content=multipart_body,
            headers={**self._auth_headers(), "Content-Type": _content_type()},
        )
        self.assertEqual(multipart_edit.status_code, 200, msg=multipart_edit.text)
        contract = captured.call_args.args[2]
        self.assertEqual(
            (contract.output_format, contract.output_compression, contract.background, contract.moderation),
            ("jpeg", 80, "opaque", "low"),
        )

    def test_generations_b64_json_returns_base64_payload(self) -> None:
        self._patch_gateway()
        response = self._post_json(
            "/v1/images/generations",
            {
                "prompt": "a cat",
                "model": "gpt-image-2",
                "response_format": "b64_json",
            },
        )
        self.assertEqual(response.status_code, 200, msg=response.text)
        self.assertEqual(len(response.json()["data"]), 1)
        self.assertIn("b64_json", response.json()["data"][0])

    def test_generations_stream_returns_sse_chunks(self) -> None:
        from app.api import routes as api_routes

        class FakeGateway:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def generate(self, contract, *, progress=None):
                time.sleep(0.05)
                if progress is not None:
                    progress("generating")
                return self._fake_outcome()

            def _fake_outcome(self):
                return ApiHttpTests._fake_outcome(self)

        fake = FakeGateway()
        with mock.patch.object(api_routes, "_SSE_HEARTBEAT_SECONDS", 0.005):
            with mock.patch.object(api_routes, "ImageGateway", lambda *a, **k: fake):
                response = self._post_json(
                    "/v1/images/generations",
                {
                    "prompt": "a cat",
                    "model": "gpt-image-2",
                    "stream": True,
                    "response_format": "url",
                    },
                )
        self.assertEqual(response.status_code, 200, msg=response.text)
        self.assertIn("text/event-stream", response.headers.get("content-type", ""))
        self.assertIn(": keepalive", response.text)
        self.assertIn("image.generation.chunk", response.text)
        self.assertIn("image.generation.result", response.text)
        self.assertIn("[DONE]", response.text)

    def test_stream_generator_close_cancels_worker_without_runtime_error(self) -> None:
        from app.api import routes as api_routes

        contract = api_routes.IMAGE_CATALOG.resolve_generation(
            image_models.build_generation_request(
                prompt="a cat", model="gpt-image-2", stream=True, response_format="url"
            )
        )
        request = mock.Mock()
        request.app.state.settings = self.settings
        cancelled = threading.Event()
        release = threading.Event()

        class SlowGateway:
            def __init__(self, *args, **kwargs):
                pass

            def generate(self, contract, *, progress=None):
                release.wait(2)
                raise RuntimeError("private prompt/token/url")

        async def exercise():
            with mock.patch.object(api_routes, "_SSE_HEARTBEAT_SECONDS", 0.001):
                with mock.patch.object(api_routes, "ImageGateway", SlowGateway):
                    with mock.patch.object(api_routes.threading, "Event", return_value=cancelled):
                        response = api_routes._stream_images(
                            request, "generate", contract, SimpleNamespace(id="id", name="name")
                        )
                        iterator = response.body_iterator
                        first = await anext(iterator)
                        self.assertIn(": keepalive", first)
                        await iterator.aclose()
                        self.assertTrue(cancelled.is_set())
            release.set()
            # Let the daemon worker finish its best-effort call-log write before
            # the test's temporary database directory is removed.
            time.sleep(0.1)

        with self.assertLogs(api_routes.logger, level="WARNING") as captured:
            asyncio.run(exercise())
        self.assertIn("/v1/images/generations", captured.output[0])
        self.assertIn("RuntimeError", captured.output[0])
        self.assertNotIn("private prompt/token/url", captured.output[0])

    def test_generations_upstream_errors_are_fixed(self) -> None:
        from app.media.models import DISK_LOW, MediaStorageError
        from app.upstream.errors import UpstreamContentPolicy, UpstreamError

        cases = (
            (UpstreamContentPolicy(), 400, "content_policy_violation"),
            (UpstreamError(), 502, "upstream_error"),
            (MediaStorageError(DISK_LOW), 507, "media_storage_full"),
            (MediaStorageError("db_failed"), 500, "media_storage_failed"),
            (RuntimeError("raw upstream text"), 500, "internal_error"),
        )
        for error, status, code in cases:
            with self.subTest(code=code):
                fake = mock.Mock(side_effect=error)
                with mock.patch.object(self.routes_module, "_run_gateway", fake):
                    response = self._post_json(
                        "/v1/images/generations",
                        {"prompt": "a cat", "model": "gpt-image-2"},
                    )
                self._assert_error(response, status, code)
                self.assertNotIn("raw upstream text", response.text)

    def test_unexpected_route_errors_log_only_redacted_metadata(self) -> None:
        secret = "prompt-token-url-secret"
        for path, body, content_type in (
            ("/v1/images/generations", {"prompt": secret, "model": "gpt-image-2"}, "application/json"),
            ("/v1/images/edits", None, _content_type()),
        ):
            with self.subTest(path=path):
                fake = mock.Mock(side_effect=RuntimeError(secret))
                with self.assertLogs(self.routes_module.logger, level="WARNING") as captured:
                    with mock.patch.object(self.routes_module, "_run_gateway", fake):
                        if body is not None:
                            response = self._post_json(path, body)
                        else:
                            response = self.client.post(
                                path,
                                content=_multipart(
                                    _part("prompt", data=secret.encode()),
                                    _part("model", data=b"gpt-image-2"),
                                    _part("image", data=b"\\x89PNG\\r\\n\\x1a\\n", filename="x.png", mime="image/png"),
                                ),
                                headers={**self._auth_headers(), "Content-Type": content_type},
                            )
                self._assert_error(response, 500, "internal_error")
                line = captured.output[0]
                self.assertIn(path, line)
                self.assertIn("RuntimeError", line)
                self.assertNotIn(secret, line)

    def test_insufficient_quota_sets_retry_after(self) -> None:
        from app.upstream.errors import UpstreamNoQuota

        fake = mock.Mock(side_effect=UpstreamNoQuota(retry_after=42))
        with mock.patch.object(self.routes_module, "_run_gateway", fake):
            response = self._post_json(
                "/v1/images/generations",
                {"prompt": "a cat", "model": "gpt-image-2"},
            )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers.get("retry-after"), "42")
        self.assertEqual(response.json()["error"]["code"], "insufficient_quota")

    def test_generations_contract_errors_are_fixed_400(self) -> None:
        cases = (
            ({}, "invalid_prompt"),
            ({"prompt": "a cat"}, "invalid_model"),
            ({"prompt": "", "model": "gpt-image-2"}, "invalid_prompt"),
            ({"prompt": "a cat", "model": "", "n": 1}, "invalid_model"),
            ({"prompt": "a cat", "model": "unknown-model"}, "model_not_found"),
            ({"prompt": "a cat", "model": "gpt-image-2", "n": 0}, "invalid_n"),
            ({"prompt": "a cat", "model": "gpt-image-2", "n": 5}, "invalid_n"),
            ({"prompt": "a cat", "model": "gpt-image-2", "n": True}, "invalid_n"),
            (
                {"prompt": "a cat", "model": "gpt-image-2", "stream": "yes"},
                "invalid_request",
            ),
            (
                {
                    "prompt": "a cat",
                    "model": "gpt-image-2",
                    "response_format": "png",
                },
                "response_format_unsupported",
            ),
        )
        for payload, code in cases:
            with self.subTest(payload=payload):
                self._assert_error(
                    self._post_json("/v1/images/generations", payload), 400, code
                )

    def test_generations_rejects_non_json_object_body(self) -> None:
        headers = {**self._auth_headers(), "Content-Type": "application/json"}
        for body in (b"", b"{", b"[]", b"null", b'"text"', b"not json"):
            with self.subTest(body=body):
                response = self.client.post(
                    "/v1/images/generations", content=body, headers=headers
                )
                self._assert_error(response, 400, "invalid_request")

    def test_generations_deeply_nested_json_is_fixed_400(self) -> None:
        headers = {**self._auth_headers(), "Content-Type": "application/json"}
        depth = 20_000
        body = b"[" * depth + b"0" + b"]" * depth
        self.assertLessEqual(len(body), 65536)
        response = self.client.post(
            "/v1/images/generations", content=body, headers=headers
        )
        self._assert_error(response, 400, "invalid_request")
        self.assertNotIn("Traceback", response.text)
        self.assertNotIn("RecursionError", response.text)

    def test_generations_rejects_oversized_body_with_413(self) -> None:
        headers = {**self._auth_headers(), "Content-Type": "application/json"}
        body = b'{"prompt":"' + b"a" * 70_000 + b'","model":"m"}'
        response = self.client.post(
            "/v1/images/generations", content=body, headers=headers
        )
        self._assert_error(response, 413, "payload_too_large")

    def test_edits_valid_multipart_returns_urls(self) -> None:
        self._patch_gateway()
        body = _multipart(
            _part("prompt", data="make it blue".encode()),
            _part("model", data="gpt-image-2".encode()),
            _part("response_format", data=b"url"),
            _part("image", data=b"\x89PNG-first", filename="a.png", mime="image/png"),
            _part("image[]", data=b"\x89PNG-second", filename="b.png", mime="image/png"),
        )
        response = self.client.post(
            "/v1/images/edits",
            content=body,
            headers={**self._auth_headers(), "Content-Type": _content_type()},
        )
        self.assertEqual(response.status_code, 200, msg=response.text)
        self.assertEqual(len(response.json()["data"]), 1)
        self.assertIn("url", response.json()["data"][0])
        self.assertIn("revised_prompt", response.json()["data"][0])

    def test_edits_contract_errors_are_fixed_400(self) -> None:
        image = _part("image", data=b"\x89PNG-data", filename="a.png", mime="image/png")
        cases = (
            (
                _multipart(
                    _part("model", data=b"gpt-image-2"),
                    _part("image", data=b"\x89PNG", filename="a.png"),
                ),
                "invalid_prompt",
            ),
            (
                _multipart(_part("prompt", data=b"x"), image),
                "invalid_model",
            ),
            (
                _multipart(
                    _part("prompt", data=b"x"),
                    _part("model", data=b"unknown-model"),
                    _part("image", data=b"\x89PNG", filename="a.png"),
                ),
                "model_not_found",
            ),
            (
                _multipart(_part("prompt", data=b"x"), _part("model", data=b"gpt-image-2")),
                "invalid_image",
            ),
            (
                _multipart(
                    _part("prompt", data=b"x"),
                    _part("model", data=b"gpt-image-2"),
                    _part("image", data=b"https://example.test/a.png"),
                ),
                "invalid_image",
            ),
            (
                _multipart(
                    _part("prompt", data=b"x"),
                    _part("model", data=b"gpt-image-2"),
                    _part("image", data=b"\x89PNG", filename="a.png"),
                    _part("mask", data=b"\x89PNG", filename="m1.png"),
                    _part("mask", data=b"\x89PNG", filename="m2.png"),
                ),
                "invalid_mask",
            ),
            (
                _multipart(
                    _part("prompt", data=b"x"),
                    _part("model", data=b"gpt-image-2"),
                    _part("image", data=b"\x89PNG", filename="a.png"),
                    _part("n", data=b"many"),
                ),
                "invalid_n",
            ),
        )
        for body, code in cases:
            with self.subTest(code=code):
                response = self.client.post(
                    "/v1/images/edits",
                    content=body,
                    headers={**self._auth_headers(), "Content-Type": _content_type()},
                )
                self._assert_error(response, 400, code)

    def test_edits_overlong_n_is_fixed_400(self) -> None:
        body = _multipart(
            _part("prompt", data=b"x"),
            _part("model", data=b"gpt-image-2"),
            _part("image", data=b"\x89PNG", filename="a.png"),
            _part("n", data=b"9" * 5000),
        )
        response = self.client.post(
            "/v1/images/edits",
            content=body,
            headers={**self._auth_headers(), "Content-Type": _content_type()},
        )
        self._assert_error(response, 400, "invalid_n")
        self.assertNotIn("9" * 32, response.text)

    def test_edits_rejects_more_than_sixteen_images(self) -> None:
        body = _multipart(
            _part("prompt", data=b"x"),
            _part("model", data=b"gpt-image-2"),
            *[
                _part("image[]", data=b"p", filename=f"{index}.png")
                for index in range(17)
            ],
        )
        response = self.client.post(
            "/v1/images/edits",
            content=body,
            headers={**self._auth_headers(), "Content-Type": _content_type()},
        )
        self._assert_error(response, 400, "invalid_image")

    def test_edits_json_without_images_is_invalid_image(self) -> None:
        response = self._post_json(
            "/v1/images/edits", {"prompt": "x", "model": "gpt-image-2"}
        )
        self._assert_error(response, 400, "invalid_image")

    def test_edits_accepts_json_data_url(self) -> None:
        import base64

        self._patch_gateway()
        png = bytes([137, 80, 78, 71, 13, 10, 26, 10]) + b"payload"
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        response = self._post_json(
            "/v1/images/edits",
            {
                "prompt": "make it blue",
                "model": "gpt-image-2",
                "images": [{"image_url": data_url}],
                "response_format": "b64_json",
            },
        )
        self.assertEqual(response.status_code, 200, msg=response.text)
        self.assertIn("b64_json", response.json()["data"][0])

    def test_edits_rejects_oversized_body_with_413(self) -> None:
        body = _multipart(
            _part("prompt", data=b"x"),
            _part("model", data=b"gpt-image-2"),
            _part("image", data=b"a" * 70_000, filename="a.png"),
        )
        response = self.client.post(
            "/v1/images/edits",
            content=body,
            headers={**self._auth_headers(), "Content-Type": _content_type()},
        )
        self._assert_error(response, 413, "payload_too_large")

    def test_unregistered_paths_are_not_routed(self) -> None:
        for path in FORBIDDEN_HTTP_PATHS:
            with self.subTest(path=path):
                self.assertEqual(
                    self.client.get(path, headers=self._auth_headers()).status_code,
                    404,
                )
        # 已注册路径的错误方法由路由层拒绝（405），不会落进处理函数。
        self.assertEqual(
            self.client.post("/v1/models", headers=self._auth_headers()).status_code,
            405,
        )
        self.assertEqual(
            self.client.get(
                "/v1/images/generations", headers=self._auth_headers()
            ).status_code,
            405,
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
