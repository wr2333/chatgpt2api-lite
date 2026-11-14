"""``python -m app.backup`` 维护 CLI：固定文案、确认门禁与退出码。"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from app import db, migrate
from app.backup import cli
from app.config import Paths
from tests.support import env_for

REPO_ROOT = Path(__file__).resolve().parent.parent
PNG_A = "a" * 32 + ".png"


class BackupCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.env = env_for(self.tmp)
        self.paths = Paths.from_environment(self.env)
        for directory in self.paths.required_dirs():
            directory.mkdir(parents=True, exist_ok=True)
        conn = db.connect(self.paths.db_path)
        try:
            migrate.run_migrations(conn)
            conn.execute(
                "INSERT INTO settings (key, value_json) VALUES ('marker', '\"v1\"')"
            )
        finally:
            conn.close()
        images = self.paths.media_dir / "images"
        images.mkdir(parents=True, exist_ok=True)
        (images / PNG_A).write_bytes(b"PNG-A")

    def _run(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(args), environ=self.env)
        return code, out.getvalue(), err.getvalue()

    def _create(self) -> str:
        code, out, err = self._run("create")
        self.assertEqual(code, 0, err)
        return Path(out.strip().split(": ", 1)[1]).name

    def _marker(self) -> str:
        conn = db.connect(self.paths.db_path, read_only=True)
        try:
            row = conn.execute(
                "SELECT value_json FROM settings WHERE key='marker'"
            ).fetchone()
        finally:
            conn.close()
        return json.loads(row[0])

    def _set_marker(self, value: str) -> None:
        conn = db.connect(self.paths.db_path)
        try:
            conn.execute(
                "UPDATE settings SET value_json=? WHERE key='marker'",
                (json.dumps(value),),
            )
        finally:
            conn.close()

    def test_create_verify_restore_flow(self) -> None:
        name = self._create()
        code, out, err = self._run("verify", name)
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("verified: "))
        self._set_marker("v2")
        (self.paths.media_dir / "images" / PNG_A).write_bytes(b"PNG-A-LIVE")
        code, out, err = self._run("restore", name, "--confirm")
        self.assertEqual(code, 0, err)
        self.assertIn("maintenance:", err)
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("rollback: "))
        self.assertTrue(lines[1].startswith("restored: "))
        self.assertEqual(self._marker(), "v1")
        self.assertEqual((self.paths.media_dir / "images" / PNG_A).read_bytes(), b"PNG-A")
        rollback = Path(lines[0].split(": ", 1)[1])
        self.assertTrue((rollback / "db" / "app.sqlite3").is_file())

    def test_restore_without_confirm_is_refused(self) -> None:
        name = self._create()
        self._set_marker("v2")
        code, out, err = self._run("restore", name)
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(out, "")
        self.assertIn("maintenance:", err)
        self.assertIn("error: confirmation_required", err)
        self.assertEqual(self._marker(), "v2")
        rollbacks = [
            path.name
            for path in self.paths.backup_dir.iterdir()
            if path.name.startswith("rollback-")
        ]
        self.assertEqual(rollbacks, [])

    def test_restore_with_unknown_flag_is_usage_error(self) -> None:
        name = self._create()
        code, out, err = self._run("restore", name, "--yes")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn(cli.USAGE, err)
        self.assertEqual(self._marker(), "v1")

    def test_restore_tampered_snapshot_leaves_data(self) -> None:
        name = self._create()
        self._set_marker("v2")
        target = self.paths.backup_dir / name / "media" / "images" / PNG_A
        target.write_bytes(b"TAMPERED")
        code, out, err = self._run("restore", name, "--confirm")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("error: snapshot_tampered", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self._marker(), "v2")

    def test_verify_rejects_traversal_name(self) -> None:
        code, out, err = self._run("verify", "../../etc/passwd")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertEqual(out, "")
        self.assertIn("error: invalid_snapshot_name", err)

    def test_verify_missing_snapshot(self) -> None:
        code, out, err = self._run("verify", "snapshot-20260101T000000Z-0123abcd")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("error: snapshot_missing", err)

    def test_usage_errors(self) -> None:
        cases = (
            (),
            ("bogus",),
            ("create", "extra"),
            ("verify",),
            ("verify", "a", "b"),
            ("restore",),
            ("restore", "a", "--confirm", "extra"),
        )
        for args in cases:
            with self.subTest(args=args):
                code, out, err = self._run(*args)
                self.assertEqual(code, cli.EXIT_USAGE)
                self.assertEqual(out, "")
                self.assertIn("usage:", err)

    def test_output_has_no_manifest_or_digest_detail(self) -> None:
        code, out, err = self._run("create")
        self.assertEqual(code, 0, err)
        name = Path(out.strip().split(": ", 1)[1]).name
        _, verify_out, verify_err = self._run("verify", name)
        combined = out + verify_out + verify_err
        for leaked in ("sha256", "manifest", "size", "PNG-A", "marker"):
            self.assertNotIn(leaked, combined)

    def test_module_entrypoint_via_subprocess(self) -> None:
        env = dict(os.environ)
        env.update(self.env)
        env["PYTHONPATH"] = str(REPO_ROOT)
        create = subprocess.run(
            [sys.executable, "-m", "app.backup", "create"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(create.returncode, 0, create.stderr)
        self.assertTrue(create.stdout.startswith("created: "))
        name = Path(create.stdout.strip().split(": ", 1)[1]).name
        verify = subprocess.run(
            [sys.executable, "-m", "app.backup", "verify", name],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertTrue(verify.stdout.startswith("verified: "))


if __name__ == "__main__":
    unittest.main()
