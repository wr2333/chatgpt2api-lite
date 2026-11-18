"""静态验证 GitHub Actions 与独立程序构建契约。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOW_DIR / "ci.yml"
BUILD_WORKFLOW = WORKFLOW_DIR / "build-standalone.yml"
PYPROJECT = REPO_ROOT / "pyproject.toml"
EXPECTED_WORKFLOWS = ["build-standalone.yml", "ci.yml"]


class WorkflowTests(unittest.TestCase):
    def test_exactly_two_workflows(self) -> None:
        files = sorted(
            path.name for path in WORKFLOW_DIR.iterdir() if path.suffix in {".yml", ".yaml"}
        )
        self.assertEqual(files, EXPECTED_WORKFLOWS)

    def test_ci_contract(self) -> None:
        text = CI_WORKFLOW.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^on:\s*\n  pull_request:\s*\n  push:\s*\n    branches: \[main\]")
        self.assertIn('python-version: "3.12"', text)
        self.assertIn('python -m pip install -e ".[dev]"', text)
        self.assertIn("bash scripts/verify-phase0.sh", text)
        self.assertIn("python -m compileall -q app tests", text)
        self.assertIn("python -m unittest discover -s tests -t .", text)
        self.assertRegex(text, r"(?m)^permissions:\s*\n  contents: read\s*$")
        self.assertNotIn("secrets", text.lower())
        self.assertNotRegex(text.lower(), r"docker|buildx")

    def test_standalone_build_contract(self) -> None:
        text = BUILD_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("name: Build standalone", text)
        self.assertRegex(
            text,
            r'(?m)^on:\s*\n  push:\s*\n    branches: \[main\]\s*\n    tags: \["v\*"\]\s*\n  workflow_dispatch:\s*$',
        )
        self.assertRegex(text, r"(?m)^permissions:\s*\n  contents: read\s*$")
        self.assertIn("runs-on: ubuntu-22.04", text)
        self.assertIn('python-version: "3.12"', text)
        self.assertIn("pyinstaller --onefile", text)
        for resource in ("app/templates", "app/static", "app/migrations"):
            self.assertIn(f'--add-data "{resource}:{resource}"', text)
        self.assertIn("app/standalone.py", text)
        self.assertIn("--check --config", text)
        self.assertIn("actions/upload-artifact@v4", text)
        self.assertIn("config.example.json", text)
        self.assertIn(".tar.gz", text)
        self.assertNotRegex(text.lower(), r"docker|ghcr|login|buildx|build-push|packages:\s*write")
        self.assertNotRegex(text.lower(), r"(?m)^\s*push:\s*(?:true|false)\s*$")
        self.assertNotIn("latest", text.lower())

    def test_python_version_in_project(self) -> None:
        text = PYPROJECT.read_text(encoding="utf-8")
        self.assertIn('requires-python = ">=3.12,<3.13"', text)
        self.assertIn("[project.optional-dependencies]", text)
        self.assertRegex(text, r"(?m)^dev = \[$")

    def test_removed_deployment_files(self) -> None:
        removed = (
            "Dockerfile",
            ".dockerignore",
            "compose.yaml",
            ".env.example",
            "deploy/Caddyfile",
            "deploy/docker-compose.yml",
            "scripts/entrypoint.sh",
            "scripts/ops.sh",
        )
        for relative in removed:
            with self.subTest(path=relative):
                self.assertFalse((REPO_ROOT / relative).exists(), f"仍存在 {relative}")

    def test_actions_use_major_refs(self) -> None:
        for workflow in (CI_WORKFLOW, BUILD_WORKFLOW):
            text = workflow.read_text(encoding="utf-8")
            refs = re.findall(r"(?m)^\s*uses:\s*\S+@(\S+)\s*$", text)
            self.assertTrue(refs, f"{workflow.name} 未使用 action")
            for ref in refs:
                with self.subTest(workflow=workflow.name, ref=ref):
                    self.assertRegex(ref, r"^v\d+$")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
