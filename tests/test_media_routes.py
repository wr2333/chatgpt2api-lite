"""Phase 5B 公开媒体读取路由：精确白名单、源码边界与（可选）HTTP 流程。

本机缺 fastapi/httpx 时只跑静态检查并如实 skip HTTP 用例；绝不把 skip 当作
通过，也不访问网络或真实凭据目录。
"""

from __future__ import annotations

import functools
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from app import db, migrate
from app.config import Paths
from app.images import signing
from app.media import repository, storage
from tests.support import HAS_FASTAPI, settings_for

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
ROUTES_SOURCE = APP / "media" / "routes.py"
MAIN_SOURCE = APP / "main.py"
VERIFY_SCRIPT = ROOT / "scripts" / "verify-phase0.sh"
MIGRATION_SOURCE = APP / "migrations" / "0006_images.sql"
MEDIA_SOURCES = (
    APP / "media" / "__init__.py",
    APP / "media" / "models.py",
    APP / "media" / "repository.py",
    APP / "media" / "storage.py",
    APP / "media" / "service.py",
    ROUTES_SOURCE,
)

if HAS_FASTAPI:
    from fastapi.testclient import TestClient

    from app import bootstrap
    from app.main import create_app

ROUTE_DECORATOR_RE = re.compile(r'^@router\.(get|post)\("([^"]+)"\)$', re.MULTILINE)
EXPECTED_ROUTES = {("get", "/media/images/{image_id}")}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
HTTP_KEY = b"\x05" * 32


class MediaRouteStaticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.routes_source = ROUTES_SOURCE.read_text(encoding="utf-8")
        self.main_source = MAIN_SOURCE.read_text(encoding="utf-8")

    def test_decorator_whitelist_is_exact(self) -> None:
        decorators = re.findall(r'^@router\.(?:get|post)\("([^"]+)"\)$', self.routes_source, re.M)
        self.assertEqual(
            {(match.group(1), match.group(2)) for match in ROUTE_DECORATOR_RE.finditer(self.routes_source)},
            EXPECTED_ROUTES,
        )
        self.assertEqual(len(decorators), 1)

    def test_no_upload_list_or_delete_routes(self) -> None:
        for marker in (
            "HTTPMethod",
            '@router.post',
            '@router.put',
            '@router.patch',
            '@router.delete',
            '@router.head',
            '@router.options',
            'methods=',
        ):
            self.assertNotIn(marker, self.routes_source, msg=marker)
        for forbidden in (
            '"/media/images"',
            '"/media/upload"',
            '"/media/images/{image_id}/delete"',
            '"/media/images/{image_id}/content"',
        ):
            self.assertNotIn(forbidden, self.routes_source, msg=forbidden)

    def test_no_api_key_or_host_derivation(self) -> None:
        for marker in (
            "ApiKeyService",
            "app.api",
            "Authorization",
            "x-api-key",
            "api_key",
            "request.headers",
            "headers.get(",
            "host=",
        ):
            self.assertNotIn(marker, self.routes_source, msg=marker)

    def test_signature_is_verified_before_database_lookup(self) -> None:
        self.assertIn("verify_media_path", self.routes_source)
        verify_at = self.routes_source.index("verify_media_path")
        connect_at = self.routes_source.index("conn = connect(")
        self.assertLess(verify_at, connect_at)
        # 带 query 时先验签失败即返回；无 query 时按随机 ID 直接读取。
        self.assertIn("except (MediaSignatureError, ValueError)", self.routes_source)
        self.assertIn("if request.url.query:", self.routes_source)
        self.assertIn("require_image_id(", self.routes_source)

    def test_responses_are_no_store_and_nosniff(self) -> None:
        self.assertIn("no-store", self.routes_source)
        self.assertIn("nosniff", self.routes_source)
        self.assertIn("X-Content-Type-Options", self.routes_source)
        self.assertIn("FileResponse", self.routes_source)
        # 成功响应 MIME 只来自固定映射，不拼接客户端输入
        self.assertIn("mime_for_format(record.format)", self.routes_source)

    def test_no_fake_output_or_logging(self) -> None:
        self.assertNotIn("store_result", self.routes_source)
        for marker in ("logging", "print(", "logger", "open("):
            self.assertNotIn(marker, self.routes_source, msg=marker)

    def test_main_includes_exact_three_routers_and_static(self) -> None:
        includes = re.findall(r"include_router\((\w+)\)", self.main_source)
        self.assertEqual(includes, ["admin_router", "api_router", "tasks_router", "media_router"])
        self.assertIn("from app.media.routes import router as media_router", self.main_source)
        self.assertEqual(self.main_source.count(".mount("), 1)
        self.assertIn('application.mount("/static", StaticFiles', self.main_source)

    def test_verify_script_has_media_whitelist(self) -> None:
        script = VERIFY_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("MEDIA_EXPECTED_ROUTES", script)
        self.assertIn("get /media/images/{image_id}", script)
        self.assertIn("ADMIN_EXPECTED_ROUTES", script)
        self.assertIn("API_EXPECTED_ROUTES", script)

    def test_migration_is_metadata_only(self) -> None:
        sql = MIGRATION_SOURCE.read_text(encoding="utf-8")
        self.assertIn("ON DELETE SET NULL", sql)
        self.assertNotIn("ALTER TABLE", sql)
        self.assertNotIn("INSERT INTO audit_log", sql)
        self.assertNotIn("BLOB", sql.upper())


@unittest.skipUnless(HAS_FASTAPI, "本机未安装 fastapi/httpx（禁止联网安装）")
class MediaHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = settings_for(Path(self._tmp.name))
        patcher = mock.patch(
            "app.main.bootstrap",
            functools.partial(bootstrap.bootstrap, allow_non_posix=os.name != "posix"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        key_patcher = mock.patch(
            "app.media.routes.key_files.load_media_signing_key",
            return_value=HTTP_KEY,
        )
        key_patcher.start()
        self.addCleanup(key_patcher.stop)
        self.app = create_app(self.settings)

    def _seed(self, *, expires_in: int = 300, deleted: bool = False) -> str:
        image_id = "1" * 32
        paths = self.settings.paths
        storage.write_image(
            paths.media_dir, image_id=image_id, format="png", data=PNG
        )
        conn = db.connect(paths.db_path)
        try:
            migrate.run_migrations(conn)
            now = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime())
            future = time.strftime(
                "%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(time.time() + expires_in)
            )
            repository.insert_image(
                conn,
                image_id=image_id,
                account_id=None,
                format="png",
                size_bytes=len(PNG),
                sha256="a" * 64,
                path=f"images/{image_id}.png",
                created_at=now,
                expires_at=future,
            )
            if deleted:
                repository.mark_deleted(conn, image_id, deleted_at=future)
        finally:
            conn.close()
        return image_id

    def _path(self, image_id: str, *, ttl: int = 300) -> str:
        exp = int(time.time()) + ttl
        return signing.build_media_path(HTTP_KEY, image_id, exp)

    def test_valid_signature_serves_fixed_mime_with_headers(self) -> None:
        with TestClient(self.app) as client:
            image_id = self._seed()
            response = client.get(self._path(image_id))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "image/png")
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            self.assertEqual(response.content, PNG)

    def test_invalid_signature_forms_return_unified_404(self) -> None:
        with TestClient(self.app) as client:
            image_id = self._seed()
            path = self._path(image_id)
            parts = urlsplit(path)
            exp = int(parts.query.split("&")[0].split("=")[1])
            bad = (
                f"/media/images/{image_id}?exp={exp}",
                f"/media/images/{image_id}?sig=abc",
                f"/media/images/{image_id}?exp={exp}&sig=" + "A" * 43,
                path + "&extra=1",
                path.replace("exp=", "exp=0&exp="),
                f"/media/images/not-a-valid-id?exp={exp}&sig={'A' * 43}",
            )
            for candidate in bad:
                with self.subTest(candidate=candidate):
                    response = client.get(candidate)
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    self.assertEqual(
                        response.headers["x-content-type-options"], "nosniff"
                    )

    def test_unsigned_id_serves_active_image(self) -> None:
        with TestClient(self.app) as client:
            image_id = self._seed()
            response = client.get(f"/media/images/{image_id}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "image/png")

    def test_expired_signature_returns_404(self) -> None:
        with TestClient(self.app) as client:
            image_id = self._seed(expires_in=300)
            response = client.get(self._path(image_id, ttl=-1))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_deleted_image_returns_404(self) -> None:
        with TestClient(self.app) as client:
            image_id = self._seed(deleted=True)
            response = client.get(self._path(image_id))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_missing_file_returns_404(self) -> None:
        with TestClient(self.app) as client:
            image_id = self._seed()
            (self.settings.paths.media_dir / f"images/{image_id}.png").unlink()
            self.assertEqual(client.get(self._path(image_id)).status_code, 404)

    def test_no_api_key_required(self) -> None:
        with TestClient(self.app) as client:
            image_id = self._seed()
            self.assertEqual(client.get(self._path(image_id)).status_code, 200)
            unauthorised = client.get(self._path(image_id))
            self.assertNotIn("www-authenticate", unauthorised.headers)


if __name__ == "__main__":
    unittest.main()
