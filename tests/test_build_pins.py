"""构建固定版本与 CI/发布边界的纯静态契约（只读仓库文本；不构建镜像、不联网）。

覆盖范围：

* ``Dockerfile``：基础镜像必须是明确版本 tag（含 version 数字），**不得** ``latest``；
  仍不得 ``COPY`` 整目录或凭据目录。
* ``compose.yaml`` / ``.env.example``：app 默认 tag 与 Caddy tag 固定、非浮动。
* ``deploy/docker-compose.yml``：单文件部署（预构建镜像 + Caddy CLI 自动 HTTPS），
  无 ``build:``、无 Caddy 配置文件挂载、app 不发布宿主端口、7 个具名卷。
* ``.dockerignore``：继续排除 ``accountFile/``、``.env``、``tests/`` 等既有边界。
* ``.github/workflows``：恰好两个 workflow —— ``ci.yml``（门禁 + amd64 构建检查）与
  ``publish-image.yml``（构建并推送 GHCR）。
* ``ci.yml``：触发 ``pull_request`` 与 ``push`` 到 ``main``，Python 3.12，按
  ``pyproject.toml`` 的 ``dev`` extra 安装依赖，运行现有静态门禁 / ``compileall`` /
  项目既有 unittest 门禁，权限最小化（``contents: read``），不使用
  ``pull_request_target``、不读取 secrets；构建检查只用 buildx 构建 ``linux/amd64``
  （**无** QEMU、**无** registry 登录、``push: false``），tag 使用 commit SHA。
* ``publish-image.yml``：``push`` 到 ``main`` / tag 与 ``workflow_dispatch`` 触发，
  ``contents: read`` + ``packages: write``，用 ``GITHUB_TOKEN`` 登录 GHCR，buildx 构建
  ``linux/amd64`` 并 ``push: true`` 到 ``ghcr.io/<repo>``，构建 tag 来自 metadata 输出
  （tag / sha），不使用裸 ``latest`` 作为构建 tag。

这些用例只证明仓库文本满足上述契约，**不代表**本机或仓库已真实执行 Docker 构建、
registry 推送或服务器拉取验证。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = REPO_ROOT / "Dockerfile"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
COMPOSE = REPO_ROOT / "compose.yaml"
SINGLE_FILE_COMPOSE = REPO_ROOT / "deploy" / "docker-compose.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
PYPROJECT = REPO_ROOT / "pyproject.toml"
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOW_DIR / "ci.yml"
PUBLISH_WORKFLOW = WORKFLOW_DIR / "publish-image.yml"
EXPECTED_WORKFLOWS = ["ci.yml", "publish-image.yml"]

# 明确版本 tag：主版本号 + 至少一个点分数字段（如 3.12-slim-bookworm / 2.8.4-alpine）。
PINNED_TAG = re.compile(r"^[A-Za-z0-9._/-]+:\d+(?:\.\d+)+(?:[-_.][A-Za-z0-9][A-Za-z0-9._-]*)?$")
ACTION_REF = re.compile(r"^\s*uses:\s*([A-Za-z0-9._/-]+)@(\S+)\s*$")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _image_refs(dockerfile_text: str) -> list[str]:
    refs: list[str] = []
    for line in dockerfile_text.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith("FROM "):
            refs.append(stripped.split()[1])
    return refs


class _TextAssertions(unittest.TestCase):
    """按多行语义做正/负向文本断言的小工具。"""

    def assertMatches(self, text: str, pattern: str, msg: str | None = None) -> None:
        if not re.search(pattern, text, re.MULTILINE):
            self.fail(msg or f"未匹配预期模式：{pattern}")

    def assertNotMatches(self, text: str, pattern: str, msg: str | None = None) -> None:
        match = re.search(pattern, text, re.MULTILINE)
        if match:
            self.fail(msg or f"命中禁止模式：{pattern} -> {match.group(0)!r}")


class DockerfilePinTests(_TextAssertions):
    def setUp(self) -> None:
        self.text = _read(DOCKERFILE)
        self.refs = _image_refs(self.text)

    def test_base_image_is_explicit_version_tag(self) -> None:
        self.assertEqual(self.refs, ["python:3.12-slim-bookworm"])
        for ref in self.refs:
            with self.subTest(ref=ref):
                self.assertNotIn(":latest", ref)
                self.assertRegex(ref, PINNED_TAG)

    def test_no_floating_tag(self) -> None:
        self.assertNotIn(":latest", self.text)
        self.assertNotMatches(self.text, r"FROM\s+\S+:(?:main|master|stable|edge)\b")

    def test_no_credential_or_whole_dir_copy(self) -> None:
        self.assertNotMatches(self.text, r"COPY\s+[^\n]*accountFile")
        self.assertNotMatches(
            self.text, r"^\s*COPY\s+(?:--\S+\s+)*(?:\.|\./|\.\.|\*)\s"
        )


class DockerignoreBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.patterns = {
            line.strip()
            for line in _read(DOCKERIGNORE).splitlines()
            if line.strip() and not line.strip().startswith("#")
        }

    def test_secrets_and_env_excluded(self) -> None:
        for pattern in ("accountFile/", ".env", ".env.*", "secrets/", "data/"):
            self.assertIn(pattern, self.patterns, f".dockerignore 需继续排除 {pattern}")

    def test_repo_meta_and_tests_excluded(self) -> None:
        for pattern in (".git/", ".github/", "tests/", "__pycache__/"):
            self.assertIn(pattern, self.patterns, f".dockerignore 需继续排除 {pattern}")

    def test_runtime_code_still_included(self) -> None:
        for pattern in ("app/", "pyproject.toml"):
            self.assertNotIn(pattern, self.patterns, f".dockerignore 不应排除 {pattern}")


class ComposePinTests(_TextAssertions):
    def setUp(self) -> None:
        self.text = _read(COMPOSE)
        self.env_text = _read(ENV_EXAMPLE)

    def test_app_image_tag_has_fixed_default(self) -> None:
        self.assertIn("image: chatgpt2api-lite-app:${APP_IMAGE_TAG:-0.1.0}", self.text)
        self.assertIn("APP_IMAGE_TAG=0.1.0", self.env_text)

    def test_caddy_image_is_pinned(self) -> None:
        self.assertMatches(self.text, r"^\s*image: caddy:\d+\.\d+\.\d+-alpine$")

    def test_no_latest_image_tag(self) -> None:
        self.assertNotMatches(self.text, r"image:\s*\S*:latest")
        self.assertNotIn("APP_IMAGE_TAG=latest", self.env_text)


class SingleFileComposeTests(_TextAssertions):
    """``deploy/docker-compose.yml``：只改域名即可在服务器部署的单文件方案。"""

    def setUp(self) -> None:
        self.assertTrue(SINGLE_FILE_COMPOSE.is_file(), "缺少 deploy/docker-compose.yml")
        self.text = _read(SINGLE_FILE_COMPOSE)

    def _block(self, header: str) -> str:
        """取 ``  <service>:`` 段落，直到下一个同级 service。"""
        lines = self.text.splitlines()
        start = lines.index(f"  {header}:")
        block: list[str] = []
        for line in lines[start + 1 :]:
            if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line):
                break
            block.append(line)
        return "\n".join(block)

    def _top_level_keys(self, header: str) -> list[str]:
        lines = self.text.splitlines()
        start = lines.index(f"{header}:")
        keys: list[str] = []
        for line in lines[start + 1 :]:
            if line and not line.startswith((" ", "\t", "#")):
                break
            match = re.match(r"^  ([A-Za-z0-9_.-]+):", line)
            if match:
                keys.append(match.group(1))
        return keys

    def test_project_name_and_domain_anchor(self) -> None:
        self.assertIn("name: chatgpt2api-lite", self.text)
        self.assertIn("x-public-base-url: &public-base-url https://", self.text)

    def test_prebuilt_image_without_build(self) -> None:
        self.assertIn("x-app-image: &app-image ghcr.io/wr2333/chatgpt2api-lite:sha-", self.text)
        self.assertMatches(self.text, r"^\s*image: \*app-image$")
        self.assertNotMatches(self.text, r"^\s*build:")
        self.assertNotIn(":latest", self.text)

    def test_no_caddyfile_mount(self) -> None:
        self.assertNotIn("Caddyfile", self.text)

    def test_app_publishes_no_host_port(self) -> None:
        app = self._block("app")
        self.assertNotMatches(app, r"^\s*ports:")
        self.assertIn('      - "8080"', app)

    def test_caddy_publishes_80_and_443(self) -> None:
        caddy = self._block("caddy")
        self.assertIn('"80:80"', caddy)
        self.assertIn('"443:443"', caddy)

    def test_seven_named_volumes(self) -> None:
        self.assertEqual(
            self._top_level_keys("volumes"),
            [
                "chatgpt2api_db",
                "chatgpt2api_media",
                "chatgpt2api_config",
                "chatgpt2api_secrets",
                "chatgpt2api_backup",
                "caddy_data",
                "caddy_config",
            ],
        )

    def test_three_networks_with_internal(self) -> None:
        self.assertEqual(self._top_level_keys("networks"), ["internal", "edge", "egress"])
        self.assertMatches(self.text, r"^  internal:\n    internal: true$")

    def test_caddy_command_reverse_proxies_to_app(self) -> None:
        command = self._block("caddy")
        self.assertMatches(command, r"^    command:$")
        self.assertIn("reverse-proxy", command)
        self.assertIn("app:8080", command)

    def test_public_base_url_uses_shared_anchor(self) -> None:
        self.assertIn("PUBLIC_BASE_URL: *public-base-url", self.text)
        command = self._block("caddy")
        self.assertIn("- *public-base-url", command)


class WorkflowPresenceTests(unittest.TestCase):
    def test_exactly_two_workflows(self) -> None:
        self.assertTrue(WORKFLOW_DIR.is_dir(), "缺少 .github/workflows/")
        files = sorted(
            path.name for path in WORKFLOW_DIR.iterdir() if path.suffix in {".yml", ".yaml"}
        )
        self.assertEqual(files, EXPECTED_WORKFLOWS, "只允许 ci.yml + publish-image.yml 两个 workflow")

    def test_both_workflow_files_exist(self) -> None:
        for path in (CI_WORKFLOW, PUBLISH_WORKFLOW):
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file(), f"缺少 {path.name}")


class CiWorkflowContractTests(_TextAssertions):
    def setUp(self) -> None:
        self.text = _read(CI_WORKFLOW)

    def test_triggers_pull_request_and_push_to_main(self) -> None:
        self.assertMatches(self.text, r"^on:\s*$")
        self.assertMatches(self.text, r"^  pull_request:\s*$")
        self.assertMatches(self.text, r"^  push:\s*$\n^    branches: \[main\]\s*$")

    def test_uses_python_312(self) -> None:
        self.assertIn('python-version: "3.12"', self.text)
        self.assertIn('requires-python = ">=3.12,<3.13"', _read(PYPROJECT))

    def test_installs_dev_extras_from_pyproject(self) -> None:
        self.assertIn('python -m pip install -e ".[dev]"', self.text)
        pyproject = _read(PYPROJECT)
        self.assertIn("[project.optional-dependencies]", pyproject)
        self.assertMatches(pyproject, r"^dev = \[$")

    def test_runs_existing_gates(self) -> None:
        for command in (
            "bash scripts/verify-phase0.sh",
            "python -m compileall -q app tests",
            "python -m unittest discover -s tests -t .",
        ):
            self.assertIn(command, self.text, f"CI 缺少门禁命令：{command}")

    def test_minimal_permissions(self) -> None:
        self.assertMatches(self.text, r"^permissions:\s*$\n^  contents: read\s*$")
        self.assertNotIn("permissions: write-all", self.text)
        self.assertNotIn("contents: write", self.text)
        self.assertNotIn("packages: write", self.text)

    def test_no_pull_request_target_or_secrets(self) -> None:
        self.assertNotIn("pull_request_target", self.text)
        self.assertNotIn("secrets.", self.text)
        self.assertNotIn("${{ secrets", self.text)
        self.assertNotIn("password", self.text.lower())

    def test_actions_use_stable_major_refs(self) -> None:
        refs = [
            match.group(2)
            for match in (ACTION_REF.match(line) for line in self.text.splitlines())
            if match
        ]
        self.assertTrue(refs, "workflow 未使用任何 action")
        for ref in refs:
            with self.subTest(ref=ref):
                self.assertRegex(ref, r"^v\d+$", "action 必须固定到稳定 major 版本")


class Amd64BuildContractTests(_TextAssertions):
    """CI 的 ``build`` job 只是 amd64 构建检查：无 QEMU、无登录、不推送。"""

    def setUp(self) -> None:
        self.text = _read(CI_WORKFLOW)

    def test_uses_buildx_without_qemu(self) -> None:
        self.assertIn("uses: docker/setup-buildx-action@v3", self.text)
        self.assertIn("uses: docker/build-push-action@v6", self.text)
        self.assertNotIn("setup-qemu-action", self.text, "amd64 本机构建不需要 QEMU")
        self.assertNotIn("qemu", self.text.lower())

    def test_platform_is_amd64_only(self) -> None:
        self.assertMatches(self.text, r"^          platforms: linux/amd64$")
        self.assertNotMatches(self.text, r"^          platforms: .*arm64")

    def test_build_does_not_push(self) -> None:
        self.assertMatches(self.text, r"^          push: false$")
        self.assertNotIn("push: true", self.text)

    def test_no_registry_login_or_secrets(self) -> None:
        for forbidden in (
            "docker/login-action",
            "docker push",
            "username:",
            "registry:",
            "${{ secrets",
            "publish",
            "push: true",
        ):
            self.assertNotIn(forbidden, self.text, f"CI 不得包含 {forbidden}")

    def test_build_tag_is_commit_sha_and_not_latest(self) -> None:
        self.assertIn("tags: chatgpt2api-lite-app:sha-${{ github.sha }}", self.text)
        self.assertNotIn(":latest", self.text)
        self.assertNotIn("APP_IMAGE_TAG=latest", self.text)

    def test_build_uses_repo_dockerfile(self) -> None:
        self.assertIn("context: .", self.text)
        self.assertIn("file: ./Dockerfile", self.text)


class PublishWorkflowContractTests(_TextAssertions):
    """``publish-image.yml``：只在 main/tag 构建并推送 GHCR 的 amd64 镜像。"""

    def setUp(self) -> None:
        self.text = _read(PUBLISH_WORKFLOW)

    def test_triggers_main_tags_and_manual_dispatch(self) -> None:
        self.assertMatches(self.text, r"^on:\s*$")
        self.assertMatches(
            self.text,
            r"^  push:\s*$\n^    branches: \[main\]\s*$\n^    tags: \[\"v\*\"\]\s*$",
        )
        self.assertMatches(self.text, r"^  workflow_dispatch:\s*$")
        self.assertNotIn("pull_request", self.text)
        self.assertNotIn("pull_request_target", self.text)

    def test_permissions_allow_packages_write(self) -> None:
        self.assertMatches(self.text, r"^permissions:\s*$\n^  contents: read\s*$")
        self.assertMatches(self.text, r"^  packages: write\s*$")
        self.assertNotIn("permissions: write-all", self.text)

    def test_logs_into_ghcr_with_github_token(self) -> None:
        self.assertIn("uses: docker/login-action@v3", self.text)
        self.assertMatches(self.text, r"^          registry: ghcr\.io$")
        self.assertIn("secrets.GITHUB_TOKEN", self.text)

    def test_pushes_amd64_image_to_ghcr(self) -> None:
        self.assertIn("uses: docker/build-push-action@v6", self.text)
        self.assertMatches(self.text, r"^          platforms: linux/amd64$")
        self.assertNotMatches(self.text, r"^          platforms: .*arm64")
        self.assertMatches(self.text, r"^          push: true$")
        self.assertIn("images: ghcr.io/${{ github.repository }}", self.text)
        self.assertIn("context: .", self.text)
        self.assertIn("file: ./Dockerfile", self.text)

    def test_build_tag_is_metadata_output_not_bare_latest(self) -> None:
        # 构建 tag 必须来自 metadata（tag / sha），不能把裸 latest 当构建 tag。
        self.assertIn("docker/metadata-action@v5", self.text)
        self.assertIn("tags: ${{ steps.meta.outputs.tags }}", self.text)
        self.assertIn("type=sha", self.text)
        self.assertNotMatches(self.text, r"^          tags:\s*\S*:latest\s*$")
        for line in self.text.splitlines():
            if "value=latest" in line:
                with self.subTest(line=line.strip()):
                    self.assertIn(
                        "enable=", line, "latest 必须受 enable 条件约束，不能无条件下发"
                    )

    def test_standalone_build_contract(self) -> None:
        self.assertIn("runs-on: ubuntu-22.04", self.text)
        self.assertIn('python-version: "3.12"', self.text)
        self.assertIn("pyinstaller --onefile", self.text)
        for resource in ("app/templates", "app/static", "app/migrations"):
            self.assertIn(f'--add-data "{resource}:{resource}"', self.text)
        self.assertIn("app/standalone.py", self.text)
        self.assertIn("--check --config", self.text)
        self.assertIn("actions/upload-artifact@v4", self.text)
        self.assertIn("deploy/standalone/config.example.json", self.text)
        self.assertNotIn("latest", self.text.split("  standalone:", 1)[1])

    def test_actions_use_stable_major_refs(self) -> None:
        refs = [
            match.group(2)
            for match in (ACTION_REF.match(line) for line in self.text.splitlines())
            if match
        ]
        self.assertTrue(refs, "publish workflow 未使用任何 action")
        for ref in refs:
            with self.subTest(ref=ref):
                self.assertRegex(ref, r"^v\d+$", "action 必须固定到稳定 major 版本")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
