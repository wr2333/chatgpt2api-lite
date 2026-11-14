"""Phase 5B 包边界：媒体内核无网络/凭据/解密/真实 adapter/假图，且无额外路由。"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
MEDIA = APP / "media"
MEDIA_SOURCES = (
    MEDIA / "__init__.py",
    MEDIA / "models.py",
    MEDIA / "repository.py",
    MEDIA / "storage.py",
    MEDIA / "service.py",
    MEDIA / "admin.py",
    MEDIA / "downloads.py",
    MEDIA / "routes.py",
)
CORE_SOURCES = MEDIA_SOURCES[:-1]

FORBIDDEN_EVERYWHERE = (
    "httpx",
    "requests",
    "urllib",
    "socket",
    "aiohttp",
    "subprocess",
    "accountFile",
    "read_temporary_credentials",
    "decrypt_text",
    "FieldCipher",
    "app.accounts",
    "app.admin",
    "app.api",
    "app.images.adapter",
    "UpstreamImageAdapter",
    "UnconfiguredImageAdapter",
    "field-encryption",
    "field_encryption",
    "FIELD_ENCRYPTION",
    "asyncio",
    "Thread",
    "sleep(",
    "BackgroundTasks",
    "schedule",
)


class MediaPackageBoundaryTests(unittest.TestCase):
    def test_all_media_sources_forbidden_markers(self) -> None:
        for path in MEDIA_SOURCES:
            text = path.read_text(encoding="utf-8")
            for marker in FORBIDDEN_EVERYWHERE:
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_core_modules_have_no_http_framework(self) -> None:
        for path in CORE_SOURCES:
            text = path.read_text(encoding="utf-8")
            for marker in ("fastapi", "starlette", "APIRouter", "@router"):
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_no_logging_or_priting(self) -> None:
        for path in MEDIA_SOURCES:
            text = path.read_text(encoding="utf-8")
            for marker in ("logging", "print(", "logger"):
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_only_store_result_can_produce_media_and_no_route_calls_it(self) -> None:
        service = (MEDIA / "service.py").read_text(encoding="utf-8")
        self.assertIn("def store_result(", service)
        for path in (
            MEDIA / "routes.py",
            APP / "main.py",
            APP / "admin" / "routes.py",
            APP / "api" / "routes.py",
        ):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=str(path)):
                self.assertNotIn("store_result(", text)

    def test_no_fake_image_bytes_outside_magic_detection(self) -> None:
        for path in MEDIA_SOURCES:
            if path.name == "models.py":
                continue
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotIn("\\x89PNG", text)
                self.assertNotIn("image/png", text)
        models = (MEDIA / "models.py").read_text(encoding="utf-8")
        self.assertIn("MIME_TYPES", models)
        self.assertIn('FORMAT_PNG: "image/png"', models)
        # 只允许魔数常量，不存在可返回给客户端的假图字面量
        self.assertIn('PNG_SIGNATURE: Final = b"\\x89PNG', models)

    def test_package_is_declared_without_new_dependencies(self) -> None:
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"app.media"', pyproject)
        # 媒体实现只用标准库 + 现有依赖；不新增第三方包声明
        self.assertNotIn("pillow", pyproject.lower())
        self.assertNotIn("aiofiles", pyproject.lower())

    def test_migration_has_no_blob_or_size_column(self) -> None:
        sql = (APP / "migrations" / "0006_images.sql").read_text(encoding="utf-8")
        self.assertNotIn("BLOB", sql.upper())
        self.assertNotIn("    size", sql)
        self.assertNotIn("size INTEGER", sql.lower())
        self.assertNotIn("INSERT INTO audit_log", sql)
        self.assertNotIn("ALTER TABLE", sql)
        self.assertIn("ON DELETE SET NULL", sql)

    def test_download_token_migration_stores_only_hash(self) -> None:
        sql = (APP / "migrations" / "0007_image_download_tokens.sql").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("BLOB", sql.upper())
        self.assertNotIn("ALTER TABLE", sql)
        self.assertNotIn("DROP TABLE", sql)
        self.assertNotIn("INSERT INTO audit_log", sql)
        self.assertIn("token_hash", sql)
        self.assertIn("ON DELETE CASCADE", sql)
        self.assertIn("purpose = 'download'", sql)
        # 不存在明文/原始令牌列
        for marker in ("raw_token", "token TEXT", "plaintext"):
            self.assertNotIn(marker, sql)

    def test_download_service_never_stores_or_logs_raw_tokens(self) -> None:
        downloads = (MEDIA / "downloads.py").read_text(encoding="utf-8")
        self.assertIn("sealed_digest", downloads)
        self.assertIn("DOWNLOAD_TOKEN_TTL_SECONDS", downloads)
        repository = (MEDIA / "repository.py").read_text(encoding="utf-8")
        self.assertIn("token_hash", repository)
        self.assertNotIn("raw_token", repository)
        for path in (MEDIA / "downloads.py", MEDIA / "admin.py"):
            text = path.read_text(encoding="utf-8")
            for marker in ("print(", "logging", "logger", "FieldCipher"):
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_no_other_router_hub_in_media_package(self) -> None:
        for path in MEDIA_SOURCES:
            text = path.read_text(encoding="utf-8")
            if path.name == "routes.py":
                continue
            with self.subTest(path=path.name):
                self.assertNotIn("@router", text)
                self.assertNotIn("include_router", text)

    def test_media_reads_no_credentials_and_no_upstream_adapter(self) -> None:
        service = (MEDIA / "service.py").read_text(encoding="utf-8")
        storage = (MEDIA / "storage.py").read_text(encoding="utf-8")
        downloads = (MEDIA / "downloads.py").read_text(encoding="utf-8")
        admin = (MEDIA / "admin.py").read_text(encoding="utf-8")
        for text in (service, storage, downloads, admin):
            self.assertNotIn("account_secrets", text)
            self.assertNotIn("access_token", text)
            self.assertNotIn("refresh_token", text)
            self.assertNotIn("app.images.adapter", text)
            self.assertNotIn("UpstreamImageAdapter", text)
            self.assertNotIn("UnconfiguredImageAdapter", text)

    def test_docs_state_phase5c_implemented_and_limits(self) -> None:
        init = (MEDIA / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("Phase 5C", init)
        self.assertIn("一次性下载令牌", init)
        self.assertNotIn("已批准未实施", init)
        # 不声称真实 adapter/假图/恢复能力存在
        self.assertNotIn("真实上游 adapter 已实现", init)
        self.assertIn("批量恢复", init)

    def test_docs_do_not_claim_phase5c_implemented(self) -> None:
        init = (MEDIA / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("Phase 5C", init)
        self.assertNotIn("下载令牌已实现", init)


if __name__ == "__main__":
    unittest.main()
