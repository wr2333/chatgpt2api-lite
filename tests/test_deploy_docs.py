import os
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class DeployDocsTests(unittest.TestCase):
    def test_runbook_standalone_deployment_content(self):
        runbook = (ROOT / "RUNBOOK.md").read_text(encoding="utf-8").lower()
        for phrase in (
            "artifact", "scp", "config.json", "screen", "更新", "卸载",
            "data/secrets", "https", "未实测",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, runbook)

    def test_runbook_has_no_removed_deployment_references(self):
        runbook = (ROOT / "RUNBOOK.md").read_text(encoding="utf-8").lower()
        for phrase in (
            "docker compose", "ghcr", "app_image_tag", "caddyfile",
            "entrypoint", "ops.sh",
        ):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, runbook)

    def test_static_verifier_checks_standalone_scope(self):
        path = ROOT / "scripts/verify-phase0.sh"
        script = path.read_text(encoding="utf-8")
        if os.name != "nt":
            self.assertTrue(path.stat().st_mode & 0o100)
        for phrase in (
            "app/standalone.py", "deploy/standalone/config.example.json",
            "0001_init.sql", "0011_remote_sources.sql", "build-standalone.yml",
            "upload-artifact", "Dockerfile", "deploy/docker-compose.yml",
            "accountfile", "PHASE0-STATIC-CHECKS: PASS", "PHASE0-STATIC-CHECKS: FAIL",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase.lower(), script.lower())


if __name__ == "__main__":
    unittest.main()
