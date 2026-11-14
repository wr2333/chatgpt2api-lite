"""app/images/adapter：Protocol 形状、未配置固定失败与本地账号/超时判定。"""

from __future__ import annotations

import unittest
from pathlib import Path

from app.images import adapter, catalog, models

ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


def _plan() -> catalog.ResolvedGeneration:
    catalog_ = catalog.ModelCatalog(
        entries=(
            catalog.ModelEntry(
                id="demo",
                allowed_sizes=("1024x1024",),
                default_response_format=models.RESPONSE_FORMAT_B64_JSON,
            ),
        )
    )
    request = models.build_generation_request(prompt="p", model="demo")
    return catalog_.resolve_generation(request)


class FakeAdapter:
    """仅测试内使用的 fake；生产包没有任何假图实现。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object, str, float]] = []

    def generate(
        self,
        contract: catalog.ResolvedGeneration,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> models.ImageResult:
        self.calls.append(("generate", contract, account_id, timeout))
        return models.ImageResult(images=(models.GeneratedImage(data=b"fake"),))

    def edit(
        self,
        contract: catalog.ResolvedEdit,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> models.ImageResult:
        self.calls.append(("edit", contract, account_id, timeout))
        return models.ImageResult(images=(models.GeneratedImage(data=b"fake"),))


class ProtocolShapeTests(unittest.TestCase):
    def test_unconfigured_adapter_satisfies_protocol(self) -> None:
        self.assertIsInstance(adapter.UnconfiguredImageAdapter(), adapter.UpstreamImageAdapter)

    def test_fake_adapter_satisfies_protocol(self) -> None:
        fake = FakeAdapter()
        self.assertIsInstance(fake, adapter.UpstreamImageAdapter)
        result = fake.generate(_plan(), account_id=ACCOUNT_ID, timeout=1.0)
        self.assertIsInstance(result, models.ImageResult)
        self.assertEqual(fake.calls[0][2], ACCOUNT_ID)

    def test_partial_objects_are_not_protocol_instances(self) -> None:
        class OnlyGenerate:
            def generate(self, contract, /, *, account_id, timeout): ...

        self.assertNotIsInstance(OnlyGenerate(), adapter.UpstreamImageAdapter)
        self.assertNotIsInstance(object(), adapter.UpstreamImageAdapter)

    def test_protocol_declares_generate_and_edit_only(self) -> None:
        public = {
            name
            for name in adapter.UpstreamImageAdapter.__dict__
            if not name.startswith("_")
        }
        self.assertEqual(public, {"generate", "edit"})


class UnconfiguredAdapterTests(unittest.TestCase):
    def test_generate_always_raises_fixed_error(self) -> None:
        with self.assertRaises(adapter.UpstreamNotConfigured) as caught:
            adapter.UnconfiguredImageAdapter().generate(
                _plan(), account_id=ACCOUNT_ID, timeout=1.0
            )
        error = caught.exception
        self.assertEqual(error.code, "upstream_not_configured")
        self.assertEqual(str(error), "upstream_not_configured")
        self.assertEqual(
            repr(error), "UpstreamNotConfigured(code='upstream_not_configured')"
        )

    def test_edit_always_raises_fixed_error(self) -> None:
        catalog_ = catalog.ModelCatalog(
            entries=(
                catalog.ModelEntry(
                    id="demo",
                    allowed_sizes=("1024x1024",),
                    default_response_format=models.RESPONSE_FORMAT_B64_JSON,
                    supports_edit=True,
                ),
            )
        )
        request = models.build_edit_request(
            prompt="p", model="demo", images=[models.ImageInput(data=b"img")]
        )
        plan = catalog_.resolve_edit(request)
        with self.assertRaises(adapter.UpstreamNotConfigured) as caught:
            adapter.UnconfiguredImageAdapter().edit(
                plan, account_id=ACCOUNT_ID, timeout=1.0
            )
        self.assertEqual(caught.exception.code, "upstream_not_configured")

    def test_error_does_not_echo_inputs(self) -> None:
        with self.assertRaises(adapter.UpstreamNotConfigured) as caught:
            adapter.UnconfiguredImageAdapter().generate(
                _plan(), account_id=ACCOUNT_ID, timeout=2.5
            )
        text = str(caught.exception) + repr(caught.exception)
        self.assertNotIn(ACCOUNT_ID, text)
        self.assertNotIn("2.5", text)


class HelperTests(unittest.TestCase):
    def test_local_account_id(self) -> None:
        self.assertTrue(adapter.is_local_account_id(ACCOUNT_ID))
        for value in (
            ACCOUNT_ID.upper(),
            ACCOUNT_ID[:-1],
            ACCOUNT_ID + "0",
            "g" * 32,
            "",
            None,
            7,
            b"0123456789abcdef0123456789abcdef",
        ):
            with self.subTest(value=value):
                self.assertFalse(adapter.is_local_account_id(value))

    def test_timeout_bounds(self) -> None:
        for value in (1, 0.5, adapter.MAX_TIMEOUT_SECONDS):
            with self.subTest(value=value):
                self.assertTrue(adapter.is_valid_timeout(value))
        for value in (0, -1, True, "1", None, float("inf"), float("nan"), adapter.MAX_TIMEOUT_SECONDS + 1):
            with self.subTest(value=value):
                self.assertFalse(adapter.is_valid_timeout(value))


class NoTransportTests(unittest.TestCase):
    def test_adapter_module_imports_no_network_libraries(self) -> None:
        source = Path(adapter.__file__).read_text(encoding="utf-8").lower()  # type: ignore[arg-type]
        for name in (
            "httpx",
            "requests",
            "urllib",
            "socket",
            "aiohttp",
            "ssl",
            "http.client",
        ):
            with self.subTest(name=name):
                self.assertNotIn(f"import {name}", source)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
