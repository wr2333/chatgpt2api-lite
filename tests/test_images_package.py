"""app/images 包边界：无框架/路由/网络/并发/日志/凭据样本与动态导入。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app.images import models

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "app" / "images"

FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(fastapi|starlette|httpx|requests|urllib|urllib3|aiohttp|http|socket|ssl|"
    r"flask|litestar|werkzeug|uvicorn|curl_cffi|asyncio|threading|concurrent|"
    r"multiprocessing|cv2|numpy)\b",
    re.MULTILINE,
)

FORBIDDEN_TOKENS = (
    "fastapi",
    "apirouter",
    "starlette",
    "router",
    "route",
    "socket",
    "httpx",
    "requests",
    "urllib",
    "threading",
    "asyncio",
    "accountfile",
    "captcha",
    "browser",
    "proxy",
    "print",
    "logging",
)


def _sources() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE_DIR.glob("*.py"))
    }


class ImagesPackageBoundaryTests(unittest.TestCase):
    def test_package_has_expected_modules(self) -> None:
        # 严格枚举：不允许任意新增文件，queue.py 是已定格的内部状态机。
        self.assertEqual(
            set(_sources()),
            {
                "__init__.py",
                "adapter.py",
                "catalog.py",
                "models.py",
                "mask.py",
                "queue.py",
                "signing.py",
                "tokens.py",
            },
        )

    def test_package_exports_no_implicit_defaults(self) -> None:
        from app import images

        for name in (
            "DEFAULT_RESPONSE_FORMAT",
            "DEFAULT_TTL_SECONDS",
            "MAX_TTL_SECONDS",
        ):
            with self.subTest(name=name):
                self.assertFalse(hasattr(images, name))

    def test_no_framework_network_concurrency_or_imaging_imports(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                self.assertIsNone(FORBIDDEN_IMPORT.search(source))

    def test_forbidden_vocabulary_absent(self) -> None:
        for name, source in _sources().items():
            lowered = source.lower()
            for token in FORBIDDEN_TOKENS:
                with self.subTest(module=name, token=token):
                    self.assertNotIn(token, lowered)

    def test_no_dynamic_import_or_code_execution(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                for marker in ("importlib", "__import__", "eval(", "exec("):
                    self.assertNotIn(marker, source)

    def test_no_credential_sample_or_db_references(self) -> None:
        for name, source in _sources().items():
            with self.subTest(module=name):
                for marker in (
                    "sqlite3",
                    "accountfile",
                    "password",
                    "BEGIN PRIVATE KEY",
                    "refresh_token",
                    "access_token",
                ):
                    self.assertNotIn(marker, source.lower())

    def test_no_file_or_process_io(self) -> None:
        import re as _re

        for name, source in _sources().items():
            with self.subTest(module=name):
                for marker in ("pathlib", "subprocess", "os.system", "shutil"):
                    self.assertNotIn(marker, source)
                # mask.py 使用 Pillow 的内存 open；仍禁止内建 open()/路径 I/O。
                if _re.search(r"(?<!\.)open\(", source):
                    self.fail(f"{name} 使用了文件 open()")

    def test_result_objects_carry_no_b64_or_url_fields(self) -> None:
        # 结果对象只有 bytes 与可选改写提示词，不含任何编码/链接字段。
        self.assertEqual(
            set(models.GeneratedImage.__slots__), {"data", "revised_prompt"}
        )
        self.assertEqual(set(models.ImageResult.__slots__), {"images"})
        self.assertEqual(
            {field.name for field in models.GeneratedImage.__dataclass_fields__.values()},
            {"data", "revised_prompt"},
        )
        self.assertEqual(
            {field.name for field in models.ImageResult.__dataclass_fields__.values()},
            {"images"},
        )

    def test_pyproject_lists_new_packages(self) -> None:
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        for package in ('"app.api"', '"app.images"'):
            with self.subTest(package=package):
                self.assertIn(package, pyproject)

    def test_no_media_read_or_db_access_in_signing(self) -> None:
        source = _sources()["signing.py"]
        for marker in ("sqlite3", "open(", "pathlib", "shutil", "glob"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, source)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
