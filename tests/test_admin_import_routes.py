"""账号导入后台入口（S1–S4）：路由/模板静态约束、模板渲染、服务层流程与 HTTP。

本机缺少 fastapi/httpx 时只运行静态、模板与纯服务层用例，HTTP 流程如实 skip；
绝不把 skip 当作通过；不读取/列出任何真实凭据目录，无网络。
"""

from __future__ import annotations

import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import HAS_FASTAPI

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
ROUTES_SOURCE = APP / "admin" / "routes.py"
ACCOUNTS_TEMPLATE = APP / "templates" / "admin_accounts.html"
IMPORT_TEMPLATE = APP / "templates" / "admin_import.html"

IMPORT_ROUTES = {
    ("get", "/admin/accounts/import"),
    ("post", "/admin/accounts/import"),
    ("post", "/admin/accounts/import/confirm"),
    ("post", "/admin/accounts/import/cancel"),
    ("post", "/admin/accounts/import/remote"),
    ("get", "/admin/accounts/import/browser"),
    ("post", "/admin/accounts/import/browser"),
    ("post", "/admin/accounts/import/oauth/start"),
    ("post", "/admin/accounts/import/oauth/finish"),
}
ROUTE_DECORATOR_RE = re.compile(r'^@router\.(get|post)\("([^"]+)"\)$', re.MULTILINE)


def function_source(name: str) -> str:
    """取 ``def <name>`` 到下一个顶层 ``def`` 之间的源码。"""
    source = ROUTES_SOURCE.read_text(encoding="utf-8")
    match = re.search(rf"^def {re.escape(name)}\(", source, re.MULTILINE)
    if match is None:  # pragma: no cover - 防御性
        raise AssertionError(f"缺少函数 {name}")
    following = re.search(r"^def ", source[match.end() :], re.MULTILINE)
    end = match.end() + following.start() if following else len(source)
    return source[match.start() : end]


class ImportRouteStaticTests(unittest.TestCase):
    """源码级契约：精确 4 条路由、认证/CSRF/must_change 顺序与固定安全错误。"""

    def setUp(self) -> None:
        self.source = ROUTES_SOURCE.read_text(encoding="utf-8")

    def test_import_routes_are_exactly_four_and_no_preview_route(self) -> None:
        actual = set(ROUTE_DECORATOR_RE.findall(self.source))
        import_routes = {
            (method, path) for method, path in actual if path.startswith("/admin/accounts/import")
        }
        self.assertEqual(import_routes, IMPORT_ROUTES)
        self.assertEqual(len(actual), 50)
        # 不新增 GET 预览路由，也不接受任意 /import/ 后缀。
        for method, path in actual:
            if path.startswith("/admin/accounts/import") or path.startswith(
                "/admin/sources"
            ):
                continue
            self.assertNotIn("/import", path)
        self.assertNotIn("/import/{", self.source)
        self.assertNotIn("preview", {
            path.rsplit("/", 1)[-1] for _method, path in actual
        })

    def test_password_login_refreshes_account_best_effort_and_marks_totp(self) -> None:
        body = function_source("password_login_account")
        self.assertIn("source_type=SourceType.TOTP", body)
        self.assertIn("accounts.create_accounts([candidate], actor=\"admin\")[0]", body)
        self.assertIn("PASSWORD_LOGIN_JOB.start(settings.paths, settings, entries, formatted_failures)", body)
        self.assertIn('"/admin/accounts/import?pw_job=1"', body)
        self.assertIn("refresh_account(paths, settings, local_id)", ROUTES_SOURCE.read_text(encoding="utf-8"))
        self.assertIn("source_type=SourceType.TOTP", function_source("_login_candidate"))

    def test_oauth_finish_refreshes_created_or_updated_account_best_effort(self) -> None:
        body = function_source("oauth_login_finish")
        self.assertIn("local_id", body)
        self.assertIn("refresh_account(settings.paths, settings, local_id)", body)
        refresh_start = body.index("refresh_account(settings.paths, settings, local_id)")
        self.assertIn("except Exception:", body[refresh_start:])
        self.assertIn("pass", body[refresh_start:])

    def test_import_page_authenticates_before_sliding_cookie(self) -> None:
        body = function_source("import_page")
        self.assertIn("admin.authenticate(token)", body)
        self.assertIn("except AdminSessionInvalid:", body)
        self.assertIn('_redirect("/admin/login")', body)
        self.assertIn('_slide_session(_redirect("/admin/password"), token)', body)
        self.assertIn("_slide_session(_render_import(request, auth, password_batch_snapshot=snapshot", body)
        self.assertLess(body.index("admin.authenticate(token)"), body.index("_slide_session("))
        self.assertNotIn("authenticate_csrf", body)

    def test_import_mutations_use_csrf_and_must_change_gate(self) -> None:
        for name in ("import_upload", "import_confirm", "import_cancel"):
            body = function_source(name)
            with self.subTest(function=name):
                self.assertIn("admin.authenticate_csrf(token, csrf)", body)
                self.assertIn('return _fixed(403, "请求被拒绝")', body)
                self.assertIn("auth.must_change", body)
                self.assertIn('_slide_session(_redirect("/admin/password"), token)', body)
                self.assertLess(
                    body.index("admin.authenticate_csrf(token, csrf)"),
                    body.index("auth.must_change"),
                )

    def test_upload_reads_no_bytes_and_requires_optional_fields(self) -> None:
        body = function_source("import_upload")
        self.assertIn('kind: str = Form("")', body)
        self.assertIn('mode: str = Form("")', body)
        self.assertIn('csrf: str = Form("")', body)
        self.assertIn("upload: UploadFile | None = File(None)", body)
        # 文件流只交给受限暂存；路由不自己 read/打印/落盘。
        self.assertIn("staging.stage(upload.file)", body)
        for forbidden in (
            "upload.filename",
            "upload.read(",
            "print(",
            "write_bytes",
            "write_text",
            "logging",
        ):
            self.assertNotIn(forbidden, body)
        self.assertIn("ImportKind.parse(kind)", body)
        self.assertIn("ParseMode.parse(mode)", body)
        self.assertIn("LocalImportStaging(paths.media_tmp_dir)", body)
        self.assertIn("service.prepare_staged(", body)
        self.assertIn('return _fixed(400, "请求无效")', body)
        self.assertIn("except ImportFailure:", body)
        # 预览直接渲染在当前 POST 响应，不重定向（不把令牌放进 URL）。
        self.assertIn("confirmation_token=preview.confirmation_token", body)
        # 成功路径直接回渲染响应（滑动 cookie），绝不重定向（不把令牌放进 URL）。
        self.assertTrue(body.rstrip().endswith("token,\n    )"))

    def test_confirm_requires_token_and_imports_all_valid(self) -> None:
        body = function_source("import_confirm")
        self.assertIn("_import_staged_fields(staged_id, confirmation_token, kind, mode)", body)
        self.assertIn("service.prepare_staged(", body)
        self.assertIn("service.confirm_staged(", body)
        self.assertIn("confirmation_token=confirmation_token", body)
        self.assertIn('actor="admin"', body)
        self.assertIn("ip=None", body)
        # 不提供逐项选择：确认路径绝不传 selected/索引集合。
        self.assertNotIn("selected", body)
        self.assertIn('return _fixed(400, "请求无效")', body)
        self.assertLess(
            body.index("service.prepare_staged("), body.index("service.confirm_staged(")
        )

    def test_cancel_removes_staged_only_after_binding_check(self) -> None:
        body = function_source("import_cancel")
        self.assertIn("service.prepare_staged(", body)
        self.assertIn("service.cancel_staged(", body)
        self.assertIn("confirmation_token=confirmation_token", body)
        self.assertIn("except ImportFailure:", body)
        self.assertIn('return _fixed(400, "请求无效")', body)
        self.assertIn("_slide_session(_redirect(ACCOUNTS_PATH), token)", body)
        self.assertLess(
            body.index("service.prepare_staged("), body.index("service.cancel_staged(")
        )
        # 失败路径固定 400，绝不把原始异常文本写进响应。
        self.assertNotIn("str(exc)", body)
        self.assertNotIn("repr(exc)", body)

    def test_staged_fields_are_strictly_validated(self) -> None:
        body = function_source("_import_staged_fields")
        self.assertIn("_IMPORT_STAGED_ID_RE.fullmatch(staged_id)", body)
        self.assertIn("_IMPORT_CONFIRMATION_TOKEN_RE.fullmatch(confirmation_token)", body)
        self.assertIn("ImportKind.parse(kind)", body)
        self.assertIn("ParseMode.parse(mode)", body)
        self.assertIn('re.compile(r"^[0-9a-f]{32}$")', self.source)
        self.assertIn('re.compile(r"^[0-9a-f]{64}$")', self.source)

    def test_no_credentials_state_or_network_in_import_handlers(self) -> None:
        for name in (
            "_import_service",
            "_render_import",
            "import_page",
            "import_upload",
            "import_confirm",
            "import_cancel",
        ):
            body = function_source(name)
            with self.subTest(function=name):
                for forbidden in (
                    "app.state",
                    "state.cipher",
                    "state.staging",
                    "state.token",
                    "account_secrets",
                    "decrypt_text",
                    "read_temporary_credentials",
                    "httpx",
                    "requests",
                    "urllib",
                    "socket",
                    "print(",
                    "logging",
                ):
                    self.assertNotIn(forbidden, body)
        # 只渲染固定标签与计数：候选/凭据/路径字段绝不进入模板上下文。
        render = function_source("_render_import")
        for forbidden in ("candidate", "access_token", "email", "raw_path", "records"):
            self.assertNotIn(forbidden, render)

    def test_template_is_listed_in_static_skeleton(self) -> None:
        script = (ROOT / "scripts" / "verify-phase0.sh").read_text(encoding="utf-8")
        self.assertIn("app/templates/admin_import.html", script)

    def test_label_whitelists_cover_all_six_kinds_and_four_modes(self) -> None:
        from app.imports import DUPLICATE_REASONS, INVALID_RECORD_CODES, ImportKind, ParseMode

        kinds = self.source[
            self.source.index("IMPORT_KIND_LABELS = {") : self.source.index("PARSE_MODE_LABELS = {")
        ]
        modes = self.source[
            self.source.index("PARSE_MODE_LABELS = {") : self.source.index(
                "# 预览原因码的安全中文标签"
            )
        ]
        self.assertEqual(kinds.count("ImportKind."), 6)
        self.assertEqual(modes.count("ParseMode."), 4)
        for kind in ImportKind:
            self.assertIn(f"ImportKind.{kind.name}.value:", kinds)
        for mode in ParseMode:
            self.assertIn(f"ParseMode.{mode.name}.value:", modes)
        # 原因标签只映射既有固定 code，不新造原因码。
        for block, codes in (
            (self.source[self.source.index("DUPLICATE_REASON_LABELS = {") : self.source.index("INVALID_REASON_LABELS = {")], DUPLICATE_REASONS),
            (self.source[self.source.index("INVALID_REASON_LABELS = {") : self.source.index("_IMPORT_STAGED_ID_RE")], INVALID_RECORD_CODES),
        ):
            found = set(re.findall(r'^    "([a-z_]+)":', block, re.MULTILINE))
            self.assertEqual(found, set(codes))


class ImportReasonCountTests(unittest.TestCase):
    """不依赖 FastAPI：执行 ``_import_reason_counts`` 真实源码。"""

    LABELS = {"account_id": "账号标识已存在", "batch": "本次文件内重复"}

    @staticmethod
    def _load():
        import ast

        source = ROUTES_SOURCE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = next(
            (
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == "_import_reason_counts"
            ),
            None,
        )
        namespace: dict[str, object] = {}
        module = ast.Module(body=[target], type_ignores=[])  # type: ignore[list-item]
        exec(compile(module, str(ROUTES_SOURCE), "exec"), namespace)
        return namespace["_import_reason_counts"]

    def test_counts_follow_fixed_label_order_and_ignore_other_codes(self) -> None:
        from types import SimpleNamespace

        count = self._load()
        records = (
            SimpleNamespace(state="duplicate", reason="batch"),
            SimpleNamespace(state="duplicate", reason="account_id"),
            SimpleNamespace(state="duplicate", reason="batch"),
            SimpleNamespace(state="valid", reason=None),
            SimpleNamespace(state="invalid", reason="account_id"),
        )
        preview = SimpleNamespace(records=records)
        self.assertEqual(
            count(preview, "duplicate", self.LABELS),
            (("账号标识已存在", 1), ("本次文件内重复", 2)),
        )
        self.assertEqual(count(preview, "invalid", self.LABELS), (("账号标识已存在", 1),))
        self.assertEqual(count(preview, "valid", self.LABELS), ())


class ImportTemplateStaticTests(unittest.TestCase):
    """模板静态约束：无 |safe/内联 JS、无网络/凭据/样本目录字样。"""

    def setUp(self) -> None:
        self.template = IMPORT_TEMPLATE.read_text(encoding="utf-8")

    def test_forms_and_hidden_fields_are_fixed(self) -> None:
        self.assertIn('enctype="multipart/form-data"', self.template)
        self.assertIn('action="/admin/accounts/import"', self.template)
        self.assertIn('name="upload"', self.template)
        self.assertIn('type="file"', self.template)
        self.assertIn('action="/admin/accounts/import/confirm"', self.template)
        self.assertIn('action="/admin/accounts/import/cancel"', self.template)
        for field in ("csrf", "staged_id", "kind", "mode", "confirmation_token"):
            self.assertIn(f'name="{field}"', self.template)

    def test_merged_page_contains_text_oauth_and_password_forms(self) -> None:
        """浏览器/文本导入、OAuth 与密码登录已合并在同一导入页（标签切换）。"""
        self.assertIn("data-tabs", self.template)
        self.assertIn('role="tablist"', self.template)
        self.assertIn('aria-controls="panel-token"', self.template)
        self.assertIn('id="password-login-precheck"', self.template)
        self.assertIn('id="password-login-progress"', self.template)
        self.assertIn('id="password-login-failures"', self.template)
        for tab in ("token", "session", "codex", "account"):
            self.assertIn(f'data-tab-target="{tab}"', self.template)
            self.assertIn(f'data-tab-panel="{tab}"', self.template)
            self.assertIn(f'value="{tab}"', self.template)
        # 四个浏览器/文本导入表单各自提交到同一固定路由。
        self.assertEqual(
            self.template.count('action="/admin/accounts/import/browser"'), 4
        )
        self.assertEqual(self.template.count('name="content"'), 5)
        self.assertEqual(self.template.count(">预览导入</button>"), 4)
        self.assertNotIn("预览并导入", self.template)
        self.assertIn('action="/admin/accounts/import/oauth/start"', self.template)
        self.assertIn('action="/admin/accounts/import/oauth/finish"', self.template)
        self.assertIn('action="/admin/accounts/password-login"', self.template)
        # 所有表单 action 都是本地固定路由，无外部/恶意端点。
        actions = re.findall(r'action="([^"]+)"', self.template)
        self.assertTrue(actions)
        for action in actions:
            with self.subTest(action=action):
                self.assertTrue(action.startswith("/admin/"))

    def test_confirm_is_hidden_when_no_valid_record(self) -> None:
        self.assertIn("{% if preview.valid %}", self.template)
        body = self.template[self.template.index("{% if preview.valid %}") :]
        self.assertIn('action="/admin/accounts/import/confirm"', body)
        cancel_at = self.template.index('action="/admin/accounts/import/cancel"')
        confirm_at = self.template.index('action="/admin/accounts/import/confirm"')
        self.assertLess(confirm_at, cancel_at)

    def test_no_dangerous_markup_or_network_or_secret_words(self) -> None:
        for forbidden in (
            "|safe",
            "<script",
            "onclick=",
            "javascript:",
            "http://",
            "accountFile",
            "account_file",
            "jwt_sub",
            "email_hash",
            "account_id",
            "id_token",
            "/v1",
            "/media",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, self.template)
        # 合并后的导入页允许合法的字段名与 https/代理占位符。
        for allowed in (
            'name="content"',
            "access_token",
            "refresh_token",
            "password",
            "email",
            "https://platform.openai.com",
        ):
            with self.subTest(allowed=allowed):
                self.assertIn(allowed, self.template)
        # 字段名只作为 JSON 示例/输入框名出现，绝不预填任何 secret 值。
        for field in ("access_token", "refresh_token", "password", "email"):
            with self.subTest(field=field):
                self.assertNotIn(f'name="{field}" value=', self.template)
        # 允许的 https 占位符只能是上游固定域名，不引入其它外部端点。
        hosts = set(re.findall(r"https://([A-Za-z0-9.-]+)", self.template))
        self.assertEqual(hosts, {"platform.openai.com"})
        action_hosts = [
            value for value in re.findall(r'action="([^"]+)"', self.template)
            if "://" in value
        ]
        self.assertEqual(action_hosts, [])

    def test_accounts_page_links_to_import_entry(self) -> None:
        listing = ACCOUNTS_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn('href="/admin/accounts/import"', listing)
        # 账号页不再有 details 折叠区、密码登录与远端导入表单。
        self.assertNotIn("<details", listing)
        self.assertNotIn("更多导入方式", listing)
        self.assertNotIn("/admin/accounts/password-login", listing)
        self.assertNotIn("/admin/accounts/import/remote", listing)


class ImportTemplateRenderTests(unittest.TestCase):
    """不依赖 FastAPI 的模板渲染：三种状态只输出安全计数与隐藏令牌。"""

    CSRF = "c" * 64
    TOKEN = "d" * 64
    STAGED = "e" * 32
    KIND_LABELS = {
        "cpa": "CPA",
        "sub2api": "Sub2API",
        "generic_json": "通用 JSON",
        "txt": "TXT",
        "session": "Session",
        "codex": "Codex",
    }
    MODE_LABELS = {
        "auto": "自动识别",
        "cpa": "CPA",
        "sub2api": "Sub2API",
        "generic_json": "通用 JSON",
    }

    def _render(self, **context: object) -> str:
        try:
            from jinja2 import Environment, FileSystemLoader, select_autoescape
        except ImportError:  # pragma: no cover - 依赖缺失时如实 skip
            self.skipTest("本机未安装 jinja2（禁止联网安装）")
        environment = Environment(
            loader=FileSystemLoader(str(APP / "templates")),
            autoescape=select_autoescape(("html",)),
        )
        payload = {
            # base.html 统一导航需要 request.url.path 计算高亮。
            "request": SimpleNamespace(
                url=SimpleNamespace(path="/admin/accounts/import")
            ),
            "csrf_token": self.CSRF,
            "kind_labels": self.KIND_LABELS,
            "mode_labels": self.MODE_LABELS,
            "kind_value": "",
            "mode_value": "",
            "preview": None,
            "staged_id": "",
            "confirmation_token": "",
            "duplicate_labels": (),
            "invalid_labels": (),
            "result": None,
        }
        payload.update(context)
        return environment.get_template("admin_import.html").render(**payload)

    @staticmethod
    def _preview(total: int, valid: int, duplicate: int, invalid: int) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(
            total=total, valid=valid, duplicate=duplicate, invalid=invalid
        )

    def test_upload_state_renders_fixed_choices_only(self) -> None:
        html = self._render()
        self.assertIn('action="/admin/accounts/import"', html)
        self.assertIn('enctype="multipart/form-data"', html)
        self.assertIn(f'name="csrf" value="{self.CSRF}"', html)
        for value in self.KIND_LABELS:
            self.assertIn(f'value="{value}"', html)
        for value in self.MODE_LABELS:
            self.assertIn(f'value="{value}"', html)
        # 上传状态不含暂存 ID/确认令牌。
        self.assertNotIn('name="staged_id"', html)
        self.assertNotIn('name="confirmation_token"', html)

    def test_preview_state_renders_counts_and_hidden_token(self) -> None:
        html = self._render(
            preview=self._preview(4, 2, 1, 1),
            kind_value="generic_json",
            mode_value="auto",
            staged_id=self.STAGED,
            confirmation_token=self.TOKEN,
            duplicate_labels=(("账号标识已存在", 1),),
            invalid_labels=(("访问令牌非法", 1),),
        )
        self.assertIn("可导入", html)
        self.assertIn(">2<", html.replace("\n", ""))
        self.assertIn("账号标识已存在 1", html)
        self.assertIn("访问令牌非法 1", html)
        self.assertIn('action="/admin/accounts/import/confirm"', html)
        self.assertIn('action="/admin/accounts/import/cancel"', html)
        self.assertIn(f'name="staged_id" value="{self.STAGED}"', html)
        self.assertIn(f'name="confirmation_token" value="{self.TOKEN}"', html)
        # 令牌只作为两个受控表单的隐藏字段出现，不在 URL/普通文本中。
        self.assertEqual(html.count(self.TOKEN), 2)
        self.assertNotIn("?" + "confirmation_token", html)
        self.assertNotIn("/admin/accounts/import/confirm?", html)

    def test_preview_without_valid_record_offers_cancel_only(self) -> None:
        html = self._render(
            preview=self._preview(2, 0, 1, 1),
            kind_value="txt",
            mode_value="auto",
            staged_id=self.STAGED,
            confirmation_token=self.TOKEN,
            duplicate_labels=(("本次文件内重复", 1),),
            invalid_labels=(("缺少访问令牌", 1),),
        )
        self.assertNotIn('action="/admin/accounts/import/confirm"', html)
        self.assertIn('action="/admin/accounts/import/cancel"', html)
        self.assertEqual(html.count(self.TOKEN), 1)

    def test_result_state_shows_counts_only(self) -> None:
        from types import SimpleNamespace

        html = self._render(
            result=SimpleNamespace(created=2, skipped_duplicate=1, skipped_invalid=3)
        )
        self.assertIn("已导入 2 个账号", html)
        self.assertIn("跳过重复 1 个", html)
        self.assertIn("跳过无效 3 个", html)
        self.assertIn('href="/admin/accounts"', html)
        self.assertNotIn('name="staged_id"', html)
        self.assertNotIn('name="confirmation_token"', html)


class ImportServiceStepTests(unittest.TestCase):
    """不依赖 FastAPI：按路由的实际调用顺序验证暂存→预览→确认/取消。"""

    PAYLOAD = json.dumps(
        {
            "accounts": [
                {"access_token": "fake-import-token-alpha"},
                {"access_token": "fake-import-token-bravo", "email": "bravo@example.test"},
                {"access_token": ""},
            ]
        },
        ensure_ascii=False,
    ).encode("utf-8")
    BAD_TOKEN = "0" * 64

    def setUp(self) -> None:
        from app.accounts.service import AccountService
        from app.imports import ImportService, LocalImportStaging, ParseMode, ImportKind
        from tests.test_accounts_support import make_cipher, open_migrated_db

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.conn = open_migrated_db(self.tmp / "db")
        self.addCleanup(self.conn.close)
        self.cipher = make_cipher()
        self.accounts = AccountService(self.conn, self.cipher)
        self.staging = LocalImportStaging(self.tmp / "media")
        self.service = ImportService(
            self.accounts, self.cipher, staging=self.staging
        )
        self.kind = ImportKind.GENERIC_JSON
        self.mode = ParseMode.AUTO

    def staged_names(self) -> list[str]:
        imports = self.tmp / "media" / "imports"
        return sorted(path.name for path in imports.iterdir())

    def account_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])

    def _upload(self):
        staged = self.staging.stage(io.BytesIO(self.PAYLOAD))
        preview, prepared = self.service.prepare_staged(
            staged.opaque_id, self.kind, self.mode
        )
        return staged, preview, prepared

    def test_preview_counts_are_safe_and_bound_to_staged_id(self) -> None:
        staged, preview, prepared = self._upload()
        self.assertEqual((preview.total, preview.valid, preview.duplicate), (3, 2, 0))
        self.assertEqual(preview.invalid, 1)
        self.assertEqual(prepared.staged_id, staged.opaque_id)
        self.assertEqual(preview.confirmation_token, prepared.confirmation_token)
        self.assertRegex(preview.confirmation_token, r"^[0-9a-f]{64}$")
        # 预览不删除暂存（确认/取消成功前必须保留）。
        self.assertEqual(self.staged_names(), [staged.opaque_id])
        self.assertEqual(self.account_count(), 0)

    def test_confirm_imports_all_valid_and_consumes_staged(self) -> None:
        staged, preview, prepared = self._upload()
        result = self.service.confirm_staged(
            prepared,
            confirmation_token=preview.confirmation_token,
            actor="admin",
            ip=None,
        )
        self.assertEqual(result.created, preview.valid)
        self.assertEqual(result.skipped_invalid, 1)
        self.assertEqual(result.skipped_duplicate, 0)
        self.assertEqual(self.account_count(), preview.valid)
        self.assertEqual(self.staged_names(), [])
        self.assertFalse(self.staging.exists(staged.opaque_id))

    def test_cancel_requires_bound_token_then_removes_staged(self) -> None:
        from app.imports import ImportCommitFailure

        staged, preview, prepared = self._upload()
        with self.assertRaises(ImportCommitFailure):
            self.service.cancel_staged(prepared, confirmation_token=self.BAD_TOKEN)
        # 令牌不通过时绝不删除暂存、绝不入库。
        self.assertEqual(self.staged_names(), [staged.opaque_id])
        self.assertEqual(self.account_count(), 0)
        self.assertTrue(
            self.service.cancel_staged(
                prepared, confirmation_token=preview.confirmation_token
            )
        )
        self.assertEqual(self.staged_names(), [])
        self.assertFalse(self.staging.exists(staged.opaque_id))
        self.assertEqual(self.account_count(), 0)


if HAS_FASTAPI:
    import functools  # noqa: F401  (保持与既有测试相同的可选依赖导入形态)
    import os
    from unittest import mock

    from fastapi.testclient import TestClient

    from app.admin import initial
    from app.admin import routes as admin_routes
    from app.main import create_app
    from app.security.aead import FieldCipher
    from tests.support import bootstrap_for_tests

    NEW_PASSWORD = "changed-password-0123456789"
    NEW_USERNAME = "admin"
    CSRF_RE = re.compile(r'name="csrf" value="([0-9a-f]{64})"')
    STAGED_RE = re.compile(r'name="staged_id" value="([0-9a-f]{32})"')
    TOKEN_RE = re.compile(r'name="confirmation_token" value="([0-9a-f]{64})"')
    PAYLOAD = json.dumps(
        {"accounts": [{"access_token": "fake-import-token-alpha"}]},
        ensure_ascii=False,
    ).encode("utf-8")


@unittest.skipUnless(HAS_FASTAPI, "本机未安装 fastapi/httpx（禁止联网安装）")
class AdminImportHttpTests(unittest.TestCase):
    """HTTP 流程：上传预览 → 一次性确认/取消；CSRF/固定错误/无路由泄漏。"""

    def setUp(self) -> None:
        from tests.support import settings_for

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = settings_for(Path(self._tmp.name))
        bootstrap_patcher = mock.patch(
            "app.main.bootstrap", lambda paths: bootstrap_for_tests(paths)
        )
        bootstrap_patcher.start()
        self.addCleanup(bootstrap_patcher.stop)
        cipher_patcher = mock.patch.object(
            admin_routes,
            "_open_cipher",
            lambda paths: FieldCipher.from_secrets_dir(
                paths.secrets_dir, allow_non_posix=os.name != "posix"
            ),
        )
        cipher_patcher.start()
        self.addCleanup(cipher_patcher.stop)
        self.app = create_app(self.settings)
        self.client = TestClient(
            self.app, base_url="https://testserver", follow_redirects=False
        )
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.paths = self.settings.paths
        self.initial_password = initial.read_initial_password(
            self.paths.admin_initial_password_path,
            allow_non_posix=os.name != "posix",
        )

    # ------------------------------------------------------------ 辅助
    def _csrf(self, response) -> str:
        match = CSRF_RE.search(response.text)
        self.assertIsNotNone(match, msg=response.text)
        return match.group(1)

    def _login(self, password: str):
        page = self.client.get("/admin/login")
        self.assertEqual(page.status_code, 200)
        return self.client.post(
            "/admin/login",
            data={"username": "admin", "password": password, "csrf": self._csrf(page)},
        )

    def _sign_in(self) -> str:
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        page = self.client.get("/admin/password")
        changed = self.client.post(
            "/admin/password",
            data={
                "current_password": self.initial_password,
                "new_username": NEW_USERNAME,
                "new_password": NEW_PASSWORD,
                "csrf": self._csrf(page),
            },
        )
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(self._login(NEW_PASSWORD).status_code, 303)
        page = self.client.get("/admin/accounts/import")
        self.assertEqual(page.status_code, 200, msg=page.text)
        return self._csrf(page)

    def staged_names(self) -> list[str]:
        directory = self.paths.media_tmp_dir / "imports"
        return sorted(path.name for path in directory.iterdir())

    def _account_count(self) -> int:
        page = self.client.get("/admin/accounts")
        self.assertEqual(page.status_code, 200, msg=page.text)
        match = re.search(r"共 (\d+) 个账号", page.text)
        self.assertIsNotNone(match, msg=page.text)
        return int(match.group(1))

    def _upload(self, csrf: str, **overrides: str):
        data = {"kind": "generic_json", "mode": "auto", "csrf": csrf}
        data.update(overrides)
        return self.client.post(
            "/admin/accounts/import",
            data=data,
            files={"upload": ("accounts.json", PAYLOAD, "application/json")},
        )

    # ------------------------------------------------------------ 用例
    def test_unauthenticated_and_must_change_are_redirected(self) -> None:
        unauth = self.client.get("/admin/accounts/import")
        self.assertEqual(unauth.status_code, 303)
        self.assertEqual(unauth.headers["location"], "/admin/login")
        self.assertEqual(self._login(self.initial_password).status_code, 303)
        forced = self.client.get("/admin/accounts/import")
        self.assertEqual(forced.status_code, 303)
        self.assertEqual(forced.headers["location"], "/admin/password")

    def test_upload_preview_then_confirm_imports_all_valid(self) -> None:
        csrf = self._sign_in()
        preview = self._upload(csrf)
        self.assertEqual(preview.status_code, 200, msg=preview.text)
        self.assertIn('action="/admin/accounts/import/confirm"', preview.text)
        self.assertNotIn("fake-import-token-alpha", preview.text)
        staged = STAGED_RE.search(preview.text)
        token = TOKEN_RE.search(preview.text)
        self.assertIsNotNone(staged, msg=preview.text)
        self.assertIsNotNone(token, msg=preview.text)
        self.assertEqual(self.staged_names(), [staged.group(1)])

        confirmed = self.client.post(
            "/admin/accounts/import/confirm",
            data={
                "csrf": csrf,
                "staged_id": staged.group(1),
                "kind": "generic_json",
                "mode": "auto",
                "confirmation_token": token.group(1),
            },
        )
        self.assertEqual(confirmed.status_code, 200, msg=confirmed.text)
        self.assertIn("已导入 1 个账号", confirmed.text)
        self.assertNotIn(token.group(1), confirmed.text)
        self.assertEqual(self.staged_names(), [])
        self.assertEqual(self._account_count(), 1)

        # 同一份令牌/暂存 ID 不能第二次确认（一次性，不重复入库）。
        replay = self.client.post(
            "/admin/accounts/import/confirm",
            data={
                "csrf": csrf,
                "staged_id": staged.group(1),
                "kind": "generic_json",
                "mode": "auto",
                "confirmation_token": token.group(1),
            },
        )
        self.assertEqual(replay.status_code, 400)
        self.assertEqual(self._account_count(), 1)

    def test_cancel_deletes_staged_and_returns_to_accounts(self) -> None:
        csrf = self._sign_in()
        preview = self._upload(csrf)
        staged = STAGED_RE.search(preview.text)
        token = TOKEN_RE.search(preview.text)
        self.assertIsNotNone(staged, msg=preview.text)
        self.assertIsNotNone(token, msg=preview.text)
        cancelled = self.client.post(
            "/admin/accounts/import/cancel",
            data={
                "csrf": csrf,
                "staged_id": staged.group(1),
                "kind": "generic_json",
                "mode": "auto",
                "confirmation_token": token.group(1),
            },
        )
        self.assertEqual(cancelled.status_code, 303)
        self.assertEqual(cancelled.headers["location"], "/admin/accounts")
        self.assertEqual(self.staged_names(), [])
        self.assertEqual(self._account_count(), 0)

    def test_fixed_errors_never_echo_input(self) -> None:
        csrf = self._sign_in()
        missing = self.client.post(
            "/admin/accounts/import",
            data={"kind": "generic_json", "mode": "auto", "csrf": csrf},
        )
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.text, "请求无效")

        bad_kind = self._upload(csrf, kind="not-a-kind")
        self.assertEqual(bad_kind.status_code, 400)
        self.assertEqual(bad_kind.text, "请求无效")
        self.assertNotIn("not-a-kind", bad_kind.text)

        bad_mode = self._upload(csrf, mode="not-a-mode")
        self.assertEqual(bad_mode.status_code, 400)
        self.assertEqual(bad_mode.text, "请求无效")

        # 畸形暂存 ID/令牌：固定 400，且不回显回传值。
        bad_staged = self.client.post(
            "/admin/accounts/import/confirm",
            data={
                "csrf": csrf,
                "staged_id": "not-an-id",
                "kind": "generic_json",
                "mode": "auto",
                "confirmation_token": "0" * 64,
            },
        )
        self.assertEqual(bad_staged.status_code, 400)
        self.assertEqual(bad_staged.text, "请求无效")
        self.assertNotIn("not-an-id", bad_staged.text)

    def test_csrf_is_required_for_mutations(self) -> None:
        self._sign_in()
        for path in (
            "/admin/accounts/import",
            "/admin/accounts/import/confirm",
            "/admin/accounts/import/cancel",
        ):
            with self.subTest(path=path):
                denied = self.client.post(path, data={"csrf": "0" * 64})
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(denied.text, "请求被拒绝")

    def test_password_login_parser_handles_batch_formats_safely(self) -> None:
        from app.admin.routes import _parse_password_login_lines

        sample = "wider-spotter4l+f06dfb@icloud.com----SSZc#mAPxJn7#t----CR5RN4GBKPUIYUC3SHJP5CWICCNBKFE3"
        entries, failures, count = _parse_password_login_lines(
            "\nuser@example.com----plain#pass\n\nsecond@example.com----password----\n"
            + sample
            + "\nmalformed\nempty@example.com----\n"
        )
        self.assertEqual(count, 5)
        self.assertEqual(failures, [(6, "", "格式错误"), (7, "empty@example.com", "格式错误")])
        self.assertEqual(entries[0], (2, "user@example.com", "plain#pass", None))
        self.assertEqual(entries[1], (4, "second@example.com", "password", None))
        self.assertEqual(entries[2], (5, "wider-spotter4l+f06dfb@icloud.com", "SSZc#mAPxJn7#t", "CR5RN4GBKPUIYUC3SHJP5CWICCNBKFE3"))

    def test_password_login_batch_imports_safely_and_reports_counts(self) -> None:
        from app.accounts.models import AccountCandidate, SourceType
        from app.accounts.service import AccountService
        from app.db import connect

        csrf = self._sign_in()
        conn = connect(self.paths.db_path)
        try:
            cipher = FieldCipher.from_secrets_dir(
                self.paths.secrets_dir, allow_non_posix=os.name != "posix"
            )
            account_service = AccountService(conn, cipher)
            account_service.create_accounts([
                AccountCandidate(source_type=SourceType.TOTP, access_token="seed-access-token", email="existing@example.test", password="before-secret")
            ], actor="admin")
        finally:
            conn.close()

        from app.upstream.password_login import PasswordLoginError
        passwords = {"new@example.test": "new-password-private", "existing@example.test": "updated-password-private"}
        totp = "CR5RN4GBKPUIYUC3SHJP5CWICCNBKFE3"
        def fake_login(_settings, email, password, totp_secret):
            if email == "failed@example.test":
                raise PasswordLoginError("invalid_password")
            return AccountCandidate(
                source_type=SourceType.TOTP, access_token="fresh-access-" + email,
                email=email, password=password, totp_secret=totp_secret,
            )
        refreshed = []
        with mock.patch.object(admin_routes, "_login_candidate", side_effect=fake_login), mock.patch.object(
            admin_routes, "refresh_account", side_effect=lambda _paths, _settings, local_id: refreshed.append(local_id)
        ):
            response = self.client.post(
                "/admin/accounts/password-login",
                data={"csrf": csrf, "content": "\n".join([
                    f"new@example.test----{passwords['new@example.test']}----{totp}",
                    f"existing@example.test----{passwords['existing@example.test']}----{totp}",
                    "broken-line",
                    "failed@example.test----wrong-private-password----" + totp,
                ])},
            )
            self.assertEqual(response.status_code, 303, msg=response.text)
            self.assertEqual(response.headers["location"], "/admin/accounts/import?pw_job=1")
            progress = self.client.get("/admin/accounts/password-login/progress")
            for _ in range(100):
                snapshot = progress.json()
                if not snapshot["running"]:
                    break
                import time
                time.sleep(0.01)
                progress = self.client.get("/admin/accounts/password-login/progress")
        self.assertEqual((snapshot["created"], snapshot["updated"], snapshot["failed"]), (1, 1, 2))
        self.assertEqual(snapshot["done"], 4)
        self.assertEqual([item["line_no"] for item in snapshot["failures"]], [3, 4])
        page = self.client.get("/admin/accounts/import?pw_job=1")
        for secret in (*passwords.values(), "wrong-private-password", totp):
            self.assertNotIn(secret, page.text)
            self.assertNotIn(secret, progress.text)
        self.assertEqual(len(refreshed), 2)
        conn = connect(self.paths.db_path)
        try:
            cipher = FieldCipher.from_secrets_dir(
                self.paths.secrets_dir, allow_non_posix=os.name != "posix"
            )
            accounts = AccountService(conn, cipher)
            views = accounts.list_accounts(page=1).items
            self.assertEqual(len(views), 2)
            stored = {
                accounts.read_temporary_credentials(view.id, fields=["password", "totp_secret"])["password"]
                for view in views
            }
            self.assertEqual(stored, set(passwords.values()))
            for view in views:
                creds = accounts.read_temporary_credentials(view.id, fields=["password", "totp_secret"])
                self.assertEqual(creds["totp_secret"], totp)
        finally:
            conn.close()

    def test_password_login_empty_batch_returns_fixed_400_and_legacy_still_works(self) -> None:
        from app.accounts.models import AccountCandidate, SourceType

        csrf = self._sign_in()
        empty = self.client.post("/admin/accounts/password-login", data={"csrf": csrf, "content": "  \n"})
        self.assertEqual((empty.status_code, empty.text), (400, "请求无效"))
        with mock.patch.object(
            admin_routes, "_login_candidate",
            return_value=AccountCandidate(source_type=SourceType.TOTP, access_token="legacy-access", email="legacy@example.test", password="legacy-private"),
        ):
            legacy = self.client.post("/admin/accounts/password-login", data={
                "csrf": csrf, "email": "legacy@example.test", "password": "legacy-private",
            })
        self.assertEqual(legacy.status_code, 303)
        self.assertEqual(legacy.headers["location"], "/admin/accounts")

    def test_no_preview_or_extra_import_route(self) -> None:
        self._sign_in()
        # 旧书签 GET /browser 只重定向到合并后的导入页，不再是独立页面。
        legacy = self.client.get("/admin/accounts/import/browser")
        self.assertEqual(legacy.status_code, 303)
        self.assertEqual(legacy.headers["location"], "/admin/accounts/import")
        for path in (
            "/admin/accounts/import/preview",
            "/admin/accounts/import/1",
            "/admin/accounts/import/cancel/extra",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path, data={}).status_code, 404)

    def test_import_page_merges_forms_and_accounts_page_has_no_legacy_panels(self) -> None:
        self._sign_in()
        page = self.client.get("/admin/accounts/import")
        self.assertEqual(page.status_code, 200, msg=page.text)
        for action in (
            "/admin/accounts/import/browser",
            "/admin/accounts/import/oauth/start",
            "/admin/accounts/password-login",
        ):
            with self.subTest(action=action):
                self.assertIn(f'action="{action}"', page.text)
        self.assertIn("data-tabs", page.text)
        listing = self.client.get("/admin/accounts")
        self.assertEqual(listing.status_code, 200, msg=listing.text)
        self.assertNotIn('action="/admin/accounts/password-login"', listing.text)
        self.assertNotIn('action="/admin/accounts/import/remote"', listing.text)
        self.assertNotIn("<details", listing.text)
        self.assertNotIn("更多导入方式", listing.text)
