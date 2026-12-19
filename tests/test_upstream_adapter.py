import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.images.catalog import ModelEntry, ResolvedEdit, ResolvedGeneration
from app.images.models import ImageInput
from app.upstream.adapter import ChatGPTImageAdapter
from app.upstream.maintenance import AccountWatcher


class FakeClient:
    def __init__(self, image_bytes=b"image"):
        self.models = []
        self.image_bytes = image_bytes
        self.timeouts = []
        self.uploaded = []

    def prepare(self, *, upstream_model, prompt, timeout=60.0):
        self.timeouts.append(timeout)
        self.models.append(upstream_model)
        return "conversation", "conduit"

    def start_image_generation(self, prompt, *, upstream_model, references, conduit_token, timeout=300.0):
        self.timeouts.append(timeout)
        self.models.append(upstream_model)
        return object()

    def scan_stream(self, response, *, hard_cap_seconds):
        return SimpleNamespace(conversation_id="", file_ids=["file"], sediment_ids=[], blocked=False, message="")

    def resolve_image_urls(self, conversation_id, file_ids, sediment_ids, *, timeout=60.0):
        self.timeouts.append(timeout)
        return ["image"]

    def download_image_bytes(self, urls, *, timeout=120.0):
        self.timeouts.append(timeout)
        return [self.image_bytes]

    def close(self):
        pass

    def upload_image(self, data, filename, *, timeout=120.0):
        self.uploaded.append(data)
        self.timeouts.append(timeout)
        return {"id": "reference"}


class FakeAccounts:
    def __init__(self, client):
        self._client = client

    def ensure_fresh(self, account_id):
        return SimpleNamespace(access_token="token")

    def client(self, token, *, account_id):
        return self._client


class UpstreamAdapterModelTests(unittest.TestCase):
    def setUp(self):
        self.entry = ModelEntry(
            id="gpt-image-2.6-flare", allowed_sizes=("1024x1024",),
            default_response_format="b64_json", supports_edit=True,
        )

    def _run(self, operation, model_id):
        client = FakeClient()
        adapter = ChatGPTImageAdapter(FakeAccounts(client))
        entry = ModelEntry(
            id=model_id, allowed_sizes=("1024x1024",),
            default_response_format="b64_json", supports_edit=True,
        )
        if operation == "generate":
            contract = ResolvedGeneration(entry, "prompt", 1, "1024x1024", "b64_json")
            adapter.generate(contract, account_id="account", timeout=30)
        else:
            contract = ResolvedEdit(
                entry, "prompt", (ImageInput(data=b"input", filename="input.png", mime="image/png"),),
                "b64_json", size="1024x1024",
            )
            adapter.edit(contract, account_id="account", timeout=30)
        return client.models

    def test_generate_passes_resolved_model_to_prepare_and_start(self):
        self.assertEqual(self._run("generate", "gpt-image-2.6-flare"), ["gpt-image-2.6-flare"] * 2)
        self.assertEqual(self._run("generate", "plus-gpt-image-2"), ["gpt-image-2"] * 2)

    def test_edit_passes_resolved_model_to_prepare_and_start(self):
        self.assertEqual(self._run("edit", "gpt-image-2.6-flare"), ["gpt-image-2.6-flare"] * 2)
        self.assertEqual(self._run("edit", "plus-gpt-image-2"), ["gpt-image-2"] * 2)

    def test_generate_and_edit_accept_multiline_prompts(self):
        prompt = "first line\nsecond\tline"
        for operation in ("generate", "edit"):
            with self.subTest(operation=operation):
                client = FakeClient()
                adapter = ChatGPTImageAdapter(FakeAccounts(client))
                if operation == "generate":
                    contract = ResolvedGeneration(
                        self.entry, prompt, 1, "1024x1024", "b64_json"
                    )
                    result = adapter.generate(
                        contract, account_id="account", timeout=30
                    )
                else:
                    contract = ResolvedEdit(
                        self.entry,
                        prompt,
                        (ImageInput(data=b"input", filename="input.png"),),
                        "b64_json",
                        size="1024x1024",
                    )
                    result = adapter.edit(contract, account_id="account", timeout=30)
                self.assertEqual(result.images[0].revised_prompt, prompt)

    def test_adapter_propagates_bounded_step_timeouts(self):
        client = FakeClient()
        adapter = ChatGPTImageAdapter(FakeAccounts(client))
        contract = ResolvedGeneration(self.entry, "prompt", 1, "1024x1024", "b64_json")
        adapter.generate(contract, account_id="account", timeout=20)
        self.assertTrue(client.timeouts)
        self.assertTrue(all(0 < timeout <= 20 for timeout in client.timeouts))

    def test_composed_mask_over_input_limit_is_uploaded_without_imageinput_revalidation(self):
        from app.images.models import MAX_IMAGE_BYTES
        from app.upstream import adapter as adapter_module

        composed = b"p" * (MAX_IMAGE_BYTES + 1)
        client = FakeClient()
        adapter = ChatGPTImageAdapter(FakeAccounts(client))
        contract = ResolvedEdit(
            self.entry,
            "prompt",
            (ImageInput(data=b"input", filename="input.png"),),
            "b64_json",
            size="1024x1024",
            mask=ImageInput(data=b"mask", filename="mask.png"),
        )
        with patch.object(adapter_module, "compose_mask", return_value=composed):
            adapter.edit(contract, account_id="account", timeout=30)
        self.assertEqual(client.uploaded[0], composed)

    def test_generate_and_edit_accept_results_over_8_mib(self):
        image_bytes = b"x" * (8 * 1024 * 1024 + 1)
        for operation in ("generate", "edit"):
            with self.subTest(operation=operation):
                client = FakeClient(image_bytes)
                adapter = ChatGPTImageAdapter(FakeAccounts(client))
                if operation == "generate":
                    contract = ResolvedGeneration(
                        self.entry, "prompt", 1, "1024x1024", "b64_json"
                    )
                    result = adapter.generate(
                        contract, account_id="account", timeout=30
                    )
                else:
                    contract = ResolvedEdit(
                        self.entry,
                        "prompt",
                        (ImageInput(data=b"input", filename="input.png"),),
                        "b64_json",
                        size="1024x1024",
                    )
                    result = adapter.edit(contract, account_id="account", timeout=30)
                self.assertEqual(result.images[0].data, image_bytes)

    def test_watcher_stop_keeps_reference_to_still_live_thread(self):
        watcher = AccountWatcher(None, None)
        thread = Mock()
        thread.is_alive.return_value = True
        watcher._thread = thread
        watcher.stop()
        thread.join.assert_called_once_with(timeout=2.0)
        self.assertIs(watcher._thread, thread)

    def test_watcher_interval_zero_does_not_run_cycle(self):
        watcher = AccountWatcher(None, None)
        watcher._interval_minutes = Mock(return_value=0)
        watcher._stop.wait = Mock(return_value=True)
        watcher._cycle = Mock()
        watcher._run()
        watcher._cycle.assert_not_called()


if __name__ == "__main__":
    unittest.main()
