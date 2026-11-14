"""构建固定版本与 CI/发布边界的纯静态契约（只读仓库文本；不构建镜像、不联网）。

覆盖范围：

* ``Dockerfile``：基础镜像必须是明确版本 tag（含 version 数字），**不得** ``latest``；
  仍不得 ``COPY`` 整目录或凭据目录。
* ``compose.yaml`` / ``.env.example``：app 默认 tag 与 Caddy tag 固定、非浮动。
* ``.dockerignore``：继续排除 ``accountFile/``、``.env``、``tests/`` 等既有边界。
* ``.github/workflows``：存在**唯一** workflow（``ci.yml``），触发 ``pull_request`` 与
  ``push`` 到 ``main``，Python 3.12，按 ``pyproject.toml`` 的 ``dev`` extra 安装依赖，
  运行现有静态门禁 / ``compileall`` / 项目既有 unittest 门禁，权限最小化
  （``contents: read``），不使用 ``pull_request_target``、不读取 secrets。
* multiarch：使用官方 QEMU + buildx action，平台矩阵固定 ``linux/amd64,linux/arm64``，
  构建验证 ``push: false``，**无** registry 登录、``docker push``、发布 secret 或自动发布
  步骤；构建 tag 使用 commit SHA，不使用 ``latest``。

这些用例只证明仓库文本满足上述契约，**不代表**本机或仓库已真实执行 Docker 构建、
registry 推送或 arm64 运行验证。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = REPO_ROOT / "Dockerfile"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
COMPOSE = REPO_ROOT / "compose.yaml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
PYPROJECT = REPO_ROOT / "pyproject.toml"
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOW_DIR / "ci.yml"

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


class WorkflowPresenceTests(unittest.TestCase):
    def test_exactly_one_workflow(self) -> None:
        self.assertTrue(WORKFLOW_DIR.is_dir(), "缺少 .github/workflows/")
        files = sorted(
            path.name for path in WORKFLOW_DIR.iterdir() if path.suffix in {".yml", ".yaml"}
        )
        self.assertEqual(files, ["ci.yml"], "只允许一个清晰命名的 workflow")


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


class MultiarchBuildContractTests(_TextAssertions):
    def setUp(self) -> None:
        self.text = _read(CI_WORKFLOW)

    def test_uses_official_qemu_and_buildx(self) -> None:
        for action in (
            "uses: docker/setup-qemu-action@v3",
            "uses: docker/setup-buildx-action@v3",
            "uses: docker/build-push-action@v6",
        ):
            self.assertIn(action, self.text)

    def test_platform_matrix_is_explicit(self) -> None:
        self.assertMatches(self.text, r"^          platforms: linux/amd64,linux/arm64$")

    def test_build_does_not_push(self) -> None:
        self.assertMatches(self.text, r"^          push: false$")
        self.assertNotIn("push: true", self.text)

    def test_no_registry_login_or_push_step(self) -> None:
        for forbidden in (
            "docker/login-action",
            "docker push",
            "username:",
            "registry:",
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


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
