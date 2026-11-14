from __future__ import annotations

import functools
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import HAS_FASTAPI, settings_for

if HAS_FASTAPI:
    from fastapi.testclient import TestClient

    from app import bootstrap
    from app.main import create_app

ALLOWED_ROUTES = {
    ("/", frozenset({"GET", "HEAD"})),
    ("/admin/login", frozenset({"GET", "HEAD"})),
    ("/admin/login", frozenset({"POST"})),
    ("/admin/logout", frozenset({"POST"})),
    ("/admin/password", frozenset({"GET", "HEAD"})),
    ("/admin/password", frozenset({"POST"})),
    ("/admin/settings", frozenset({"GET", "HEAD"})),
    ("/admin/settings/api-keys", frozenset({"POST"})),
    ("/admin/settings/api-keys/{key_id}/revoke", frozenset({"POST"})),
    ("/admin/settings/runtime", frozenset({"POST"})),
    ("/admin/accounts", frozenset({"GET", "HEAD"})),
    ("/admin/accounts/import", frozenset({"GET", "HEAD"})),
    ("/admin/accounts/import", frozenset({"POST"})),
    ("/admin/accounts/import/confirm", frozenset({"POST"})),
    ("/admin/accounts/import/cancel", frozenset({"POST"})),
    ("/admin/accounts/{account_id}/enable", frozenset({"POST"})),
    ("/admin/accounts/{account_id}/disable", frozenset({"POST"})),
    ("/admin/accounts/{account_id}/delete", frozenset({"POST"})),
    ("/admin/images", frozenset({"GET", "HEAD"})),
    ("/admin/images/{image_id}/content", frozenset({"GET", "HEAD"})),
    ("/admin/images/{image_id}/download", frozenset({"POST"})),
    ("/admin/images/{image_id}/delete", frozenset({"POST"})),
    ("/admin/images/batch-delete", frozenset({"POST"})),
    ("/v1/models", frozenset({"GET", "HEAD"})),
    ("/v1/images/generations", frozenset({"POST"})),
    ("/v1/images/edits", frozenset({"POST"})),
    ("/media/images/{image_id}", frozenset({"GET", "HEAD"})),
    ("/static", frozenset()),
}

FORBIDDEN_PATHS = (
    "/healthz",
    "/health",
    "/v1/chat/completions",
    "/v1/responses",
    "/v1/embeddings",
    "/v1/audio/speech",
    "/v1/images/variations",
    "/media/images/deadbeef",
    "/admin/accounts/export",
    "/admin/images/export",
    "/admin/media",
    "/admin/import",
    "/oauth/callback",
    "/chat",
    "/responses",
    "/anthropic",
)


@unittest.skipUnless(HAS_FASTAPI, "本机未安装 fastapi/httpx（禁止联网安装）")
class AppSkeletonTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = settings_for(Path(self._tmp.name))
        # 生产 create_app 不传 allow_non_posix；本机 Windows fake-data 单测显式放宽。
        patcher = mock.patch(
            "app.main.bootstrap",
            functools.partial(bootstrap.bootstrap, allow_non_posix=os.name != "posix"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = create_app(self.settings)

    def test_docs_redoc_openapi_disabled(self) -> None:
        self.assertIsNone(self.app.docs_url)
        self.assertIsNone(self.app.redoc_url)
        self.assertIsNone(self.app.openapi_url)
        with TestClient(self.app) as client:
            for path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
                self.assertEqual(client.get(path).status_code, 404, msg=path)

    def test_route_whitelist_is_exact(self) -> None:
        actual = set()
        for route in self.app.routes:
            path = getattr(route, "path", None)
            if path is None:
                continue
            methods = getattr(route, "methods", None)
            actual.add((path, frozenset(methods or ())))
        self.assertEqual(actual, ALLOWED_ROUTES)

    def test_no_unexpected_business_or_probe_routes(self) -> None:
        with TestClient(self.app, follow_redirects=False) as client:
            for path in FORBIDDEN_PATHS:
                self.assertEqual(client.get(path).status_code, 404, msg=path)
            self.assertEqual(client.get("/admin").status_code, 404)

    def test_whitelisted_entrypoints_respond(self) -> None:
        with TestClient(self.app, follow_redirects=False) as client:
            root = client.get("/")
            self.assertEqual(root.status_code, 303)
            self.assertEqual(root.headers["location"], "/admin/settings")
            login = client.get("/admin/login")
            self.assertEqual(login.status_code, 200)
            self.assertIn("登录", login.text)
            settings = client.get("/admin/settings")
            self.assertEqual(settings.status_code, 303)
            self.assertEqual(settings.headers["location"], "/admin/login")
            self.assertEqual(client.post("/admin/login").status_code, 403)
            accounts = client.get("/admin/accounts")
            self.assertEqual(accounts.status_code, 303)
            self.assertEqual(accounts.headers["location"], "/admin/login")
            self.assertEqual(accounts.headers["cache-control"], "no-store")
            imports = client.get("/admin/accounts/import")
            self.assertEqual(imports.status_code, 303)
            self.assertEqual(imports.headers["location"], "/admin/login")
            self.assertEqual(imports.headers["cache-control"], "no-store")
            images = client.get("/admin/images")
            self.assertEqual(images.status_code, 303)
            self.assertEqual(images.headers["location"], "/admin/login")
            self.assertEqual(images.headers["cache-control"], "no-store")
            self.assertEqual(
                client.get("/admin/images/" + "b" * 32 + "/content").status_code,
                404,
            )
            self.assertEqual(
                client.post("/admin/images/batch-delete").status_code, 303
            )
            self.assertEqual(
                client.post("/admin/accounts/" + "a" * 32 + "/delete").status_code,
                303,
            )
            self.assertEqual(client.get("/static/app.css").status_code, 200)

    def test_startup_runs_phase0_bootstrap(self) -> None:
        with TestClient(self.app, follow_redirects=False) as client:
            self.assertEqual(client.get("/").status_code, 303)
        paths = self.settings.paths
        for directory in paths.required_dirs():
            self.assertTrue(directory.is_dir(), msg=str(directory))
        for key_name in ("field-encryption.key", "media-signing.key"):
            key_path = paths.secrets_dir / key_name
            self.assertTrue(key_path.is_file())
            self.assertEqual(len(key_path.read_bytes()), 32)
        self.assertTrue(paths.db_path.is_file())
        self.assertIsNotNone(self.app.state.bootstrap)
        self.assertEqual(self.app.state.bootstrap.current_version, 7)

    def test_bootstrap_is_idempotent_across_restarts(self) -> None:
        with TestClient(self.app):
            pass
        first = {
            name: (self.settings.paths.secrets_dir / name).read_bytes()
            for name in ("field-encryption.key", "media-signing.key")
        }
        with TestClient(self.app):
            pass
        second = {
            name: (self.settings.paths.secrets_dir / name).read_bytes()
            for name in ("field-encryption.key", "media-signing.key")
        }
        self.assertEqual(first, second)
        self.assertEqual(self.app.state.bootstrap.applied_migrations, ())


if __name__ == "__main__":
    unittest.main()
