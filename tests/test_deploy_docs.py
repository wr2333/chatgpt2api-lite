"""部署运维文档/包装脚本的静态与行为契约（不联网、不执行 Docker、不读 `.env`）。

覆盖范围：

* ``RUNBOOK.md``：固定容器内调用方式、维护态前置、命令与退出码、快照不含 secrets、
  schema-only 恢复与跨资源非原子限制、密钥卷单独保护（不提供明文归档命令）、
  升级/回滚顺序（目标 tag 先写入 .env 再 build，启动与回滚一律 ``--no-build``），
  不声称 Docker/Linux/HTTPS 已实测；
  禁止出现可复制的破坏性卷删除命令（危险命令行必须同时含“禁止”）。
* ``scripts/ops.sh``：POSIX ``sh`` shebang、固定子命令、快照名严格校验、
  ``--confirm`` 门禁、无动态求值/危险删除/自动启停，且退出码语义可执行验证。
* 行为用例只通过 ``OPS_DRY_RUN=1`` 或非法参数路径验证包装逻辑，不触发 Docker。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNBOOK = REPO_ROOT / "RUNBOOK.md"
OPS = REPO_ROOT / "scripts" / "ops.sh"
COMPOSE = REPO_ROOT / "compose.yaml"

SH = shutil.which("sh")
SNAPSHOT = "snapshot-20260101T000000Z-abcdef12"
ROLLBACK = "rollback-20260101T000000Z-abcdef12"

# 可复制即危险的命令（仅允许出现在“禁止”说明行）。
DANGEROUS_COMMAND = re.compile(
    r"down\s+-v|volume\s+prune|system\s+prune|rm\s+-rf\s+/"
)
SECRET_LIKE = re.compile(
    r"sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{8,}|BEGIN [A-Z ]*PRIVATE KEY|"
    r"(?:password|secret|token)\s*=\s*\S+",
    re.IGNORECASE,
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class RunbookContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = _read(RUNBOOK)
        self.lines = self.text.splitlines()

    def test_container_invocation_is_pinned(self) -> None:
        self.assertIn("docker compose run --rm --no-deps app", self.text)

    def test_maintenance_commands_documented(self) -> None:
        for command in (
            "python -m app.readiness",
            "python -m app.backup create",
            "python -m app.backup verify <snapshot>",
            "python -m app.backup restore <snapshot> --confirm",
        ):
            self.assertIn(command, self.text)

    def test_requiring_maintenance_window(self) -> None:
        self.assertIn("docker compose stop app", self.text)
        self.assertIn("维护态", self.text)

    def test_exit_codes_documented(self) -> None:
        self.assertIn("退出码", self.text)
        for code in ("`0`", "`1`", "`2`"):
            self.assertIn(code, self.text)

    def test_snapshot_scope_and_secrets_exclusion(self) -> None:
        self.assertIn("不包含", self.text)
        self.assertIn("/data/secrets", self.text)
        self.assertIn("media/tmp", self.text)

    def test_schema_and_non_atomic_limits(self) -> None:
        self.assertIn("schema", self.text)
        self.assertIn("不是跨资源崩溃原子", self.text)

    def test_post_snapshot_data_loss_is_stated(self) -> None:
        self.assertIn("快照之后产生的数据在恢复后会丢失", self.text)

    def test_code_rollback_differs_from_data_restore(self) -> None:
        self.assertIn("代码回滚", self.text)
        self.assertIn("数据恢复", self.text)
        self.assertIn("不能互相替代", self.text)

    def test_secrets_volume_backup_is_separate(self) -> None:
        self.assertIn("密钥卷", self.text)
        self.assertIn("单独", self.text)

    def test_does_not_claim_runtime_verification(self) -> None:
        self.assertIn("未在真实 Docker", self.text)

    def test_no_credential_sample_reference(self) -> None:
        self.assertNotIn("accountFile", self.text)

    def test_no_latest_image_tag(self) -> None:
        self.assertNotIn(":latest", self.text)
        self.assertNotIn("APP_IMAGE_TAG=latest", self.text)

    def test_no_secret_like_values(self) -> None:
        self.assertIsNone(SECRET_LIKE.search(self.text))

    def test_destructive_commands_only_in_prohibition_lines(self) -> None:
        offenders = [
            line
            for line in self.lines
            if DANGEROUS_COMMAND.search(line) and "禁止" not in line
        ]
        self.assertEqual(offenders, [])

    # --- 升级/回滚 tag 顺序（阻断 1 契约） ---

    def _section(self, start: str, end: str) -> str:
        begin = self.text.index(start)
        return self.text[begin : self.text.index(end, begin)]

    def test_upgrade_writes_target_tag_before_build(self) -> None:
        block = self._section("### 4.1", "### 4.2")
        self.assertIn("APP_IMAGE_TAG", block)
        self.assertIn(".env", block)
        # 目标固定 tag 必须在 build 之前写入（.env 是 Compose 实际读取的位置）
        self.assertLess(
            block.index(".env"),
            block.index("docker compose build app"),
            "目标固定 tag 必须先写入 .env 再 build，否则旧 tag 会打进新代码",
        )
        # build 之后用同处 tag 启动，且显式禁用隐式 build
        self.assertLess(
            block.index("docker compose build app"),
            block.index("docker compose up -d --no-build app"),
        )

    def test_up_never_implicitly_builds(self) -> None:
        self.assertIn("docker compose up -d --no-build app", self.text)
        offenders = [
            line.strip()
            for line in self.lines
            if re.match(r"docker compose up -d", line.strip())
            and "--no-build" not in line
        ]
        self.assertEqual(
            offenders, [], "所有 up -d 命令行都必须带 --no-build（隐式 build 会污染固定 tag）"
        )

    def test_tag_is_not_switched_per_command(self) -> None:
        self.assertNotRegex(
            self.text,
            r"APP_IMAGE_TAG=\S+\s+docker compose",
            "tag 必须写在 .env，不能用单命令前缀切换",
        )

    def test_rollback_stops_first_and_never_builds(self) -> None:
        block = self._section("### 4.2", "### 4.3")
        self.assertIn("APP_IMAGE_TAG", block)
        self.assertIn(".env", block)
        self.assertLess(
            block.index("docker compose stop app"),
            block.index("docker compose up -d --no-build app"),
            "回滚必须先停 app，再用 --no-build 启动旧固定 tag",
        )
        self.assertIn("禁止", block)
        self.assertIn("pull", block)
        # 回滚命令块内不得出现可复制的 build/pull 行（注释不算）
        commands = [
            line.strip().split("#", 1)[0].replace("--no-build", "").strip()
            for line in block.splitlines()
            if line.strip().startswith("docker compose")
        ]
        self.assertTrue(commands)
        for command in commands:
            self.assertNotRegex(command, r"\b(?:build|pull)\b", command)

    def test_rollback_keeps_data_restore_separate(self) -> None:
        block = self._section("### 4.2", "### 4.3")
        self.assertIn("backup-restore", block)
        self.assertIn("不能互相替代", block)

    # --- 密钥卷不提供明文归档命令（阻断 2 契约） ---

    def test_secrets_section_has_no_copyable_backup_command(self) -> None:
        block = self._section("## 5.", "## 6.")
        for token in ("tar", "--entrypoint", "docker run", "$PWD", "/out"):
            self.assertNotIn(token, block, f"密钥卷章节不得含 {token}")
        # 无可复制的占位符（如 <日期> / <tag>）
        self.assertNotRegex(block, r"<[^>]+>", "密钥卷章节不得含占位符命令")
        self.assertFalse(
            [line for line in block.splitlines() if line.startswith("```")],
            "密钥卷章节不提供可复制的命令块",
        )

    def test_secrets_section_delegates_to_out_of_repo_process(self) -> None:
        block = self._section("## 5.", "## 6.")
        self.assertIn("密钥卷", block)
        self.assertIn("单独", block)
        self.assertIn("仓库外", block)
        self.assertIn("禁止", block)
        self.assertIn("明文", block)
        self.assertIn("不自动化", block)
        self.assertNotIn("accountFile", block)


class OpsScriptContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = _read(OPS)
        self.lines = self.text.splitlines()

    def test_fixed_posix_shebang(self) -> None:
        self.assertEqual(self.lines[0], "#!/bin/sh")

    def test_fixed_subcommands(self) -> None:
        for subcommand in (
            "readiness",
            "backup-create",
            "backup-verify",
            "backup-restore",
        ):
            self.assertIn(f"    {subcommand})", self.text)

    def test_snapshot_name_is_validated(self) -> None:
        self.assertIn("snapshot-[0-9][0-9]", self.text)
        self.assertIn("rollback-[0-9][0-9]", self.text)
        self.assertIn("invalid_snapshot_name", self.text)

    def test_restore_requires_confirm(self) -> None:
        self.assertIn('restore "$1" --confirm', self.text)
        self.assertIn("confirmation_required", self.text)

    def test_pinned_docker_invocation(self) -> None:
        self.assertIn("docker compose run --rm --no-deps app", self.text)

    def test_no_destructive_or_prune_commands(self) -> None:
        self.assertIsNone(DANGEROUS_COMMAND.search(self.text))
        self.assertNotIn("prune", self.text)

    def test_no_auto_start_or_stop(self) -> None:
        self.assertIsNone(
            re.search(
                r"^\s*docker compose (up|start|stop|restart)\b", self.text, re.M
            )
        )
        # 只作提示文本出现，便于操作者手工停机
        self.assertIn("docker compose stop app", self.text)

    def test_no_dynamic_evaluation_or_shell_concat(self) -> None:
        self.assertNotIn("eval", self.text)
        self.assertNotIn("sh -c", self.text)

    def test_no_bash_only_syntax(self) -> None:
        for token in ("[[", "function ", "local "):
            self.assertNotIn(token, self.text)

    def test_no_credential_reference_or_latest_tag(self) -> None:
        self.assertNotIn("accountFile", self.text)
        self.assertNotIn(":latest", self.text)

    def test_script_is_executable(self) -> None:
        self.assertTrue(os.access(OPS, os.X_OK), "scripts/ops.sh 需要可执行位")


@unittest.skipUnless(SH, "本机无 POSIX sh，跳过包装脚本行为用例")
class OpsScriptBehaviourTests(unittest.TestCase):
    def _run(
        self, *args: str, dry_run: bool = False
    ) -> subprocess.CompletedProcess[str]:
        env = {"PATH": os.environ.get("PATH", "")}
        if dry_run:
            env["OPS_DRY_RUN"] = "1"
        return subprocess.run(
            [SH, "scripts/ops.sh", *args],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )

    def test_usage_errors_exit_2(self) -> None:
        cases = (
            (),
            ("unknown-command",),
            ("readiness", "extra"),
            ("backup-create", "extra"),
            ("backup-verify",),
            ("backup-verify", SNAPSHOT, "extra"),
            ("backup-restore",),
        )
        for args in cases:
            with self.subTest(args=args):
                result = self._run(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)

    def test_invalid_snapshot_names_exit_2(self) -> None:
        bad_names = (
            "",
            "../etc/passwd",
            "snapshot-x",
            "snapshot-2026010T000000Z-abcdef12",
            "snapshot-20260101T000000Z-ABCDEF12",
            "snapshot-20260101T000000Z-abcdef12/..",
            "snapshot-20260101T000000Z-abcdef123",
            "./snapshot-20260101T000000Z-abcdef12",
        )
        for name in bad_names:
            with self.subTest(name=name):
                result = self._run("backup-verify", name, dry_run=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("invalid_snapshot_name", result.stderr)
                self.assertNotIn("would run", result.stdout)

    def test_restore_requires_exact_confirm_flag(self) -> None:
        result = self._run("backup-restore", SNAPSHOT, dry_run=True)
        self.assertEqual(result.returncode, 2, result.stderr)

        result = self._run("backup-restore", SNAPSHOT, "--force", dry_run=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("confirmation_required", result.stderr)

    def test_dry_run_emits_fixed_commands(self) -> None:
        cases = {
            ("readiness",): "python -m app.readiness",
            ("backup-create",): "python -m app.backup create",
            ("backup-verify", SNAPSHOT): f"python -m app.backup verify {SNAPSHOT}",
            ("backup-verify", ROLLBACK): f"python -m app.backup verify {ROLLBACK}",
            (
                "backup-restore",
                SNAPSHOT,
                "--confirm",
            ): f"python -m app.backup restore {SNAPSHOT} --confirm",
        }
        prefix = "would run: docker compose run --rm --no-deps app "
        for args, expected in cases.items():
            with self.subTest(args=args):
                result = self._run(*args, dry_run=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, prefix + expected + "\n")

    def test_restore_and_create_warn_about_maintenance(self) -> None:
        create = self._run("backup-create", dry_run=True)
        self.assertEqual(create.returncode, 0, create.stdout)
        self.assertIn("maintenance:", create.stderr)

        restore = self._run("backup-restore", SNAPSHOT, "--confirm", dry_run=True)
        self.assertEqual(restore.returncode, 0, restore.stdout)
        self.assertIn("maintenance:", restore.stderr)
        # 恢复提示必须给出“先停 app”的固定命令（仅提示，不执行）
        self.assertIn("docker compose stop app", restore.stderr)

    def test_dry_run_never_starts_or_stops_the_service(self) -> None:
        for args in (
            ("readiness",),
            ("backup-create",),
            ("backup-verify", SNAPSHOT),
            ("backup-restore", SNAPSHOT, "--confirm"),
        ):
            with self.subTest(args=args):
                result = self._run(*args, dry_run=True)
                self.assertNotRegex(result.stdout, r"\b(?:up|start|stop|restart|down)\b")


class DeploymentLayoutContractTests(unittest.TestCase):
    """compose 数据卷布局与 RUNBOOK/ops 的引用一致性（只读文本）。"""

    def setUp(self) -> None:
        self.compose = _read(COMPOSE)

    def test_data_volumes_match_paths(self) -> None:
        for name in ("db", "media", "config", "secrets", "backup"):
            self.assertIn(
                f"- chatgpt2api_{name}:/data/{name}", self.compose, name
            )

    def test_app_image_tag_is_pinned(self) -> None:
        self.assertIn("${APP_IMAGE_TAG:-0.1.0}", self.compose)
        self.assertNotRegex(self.compose, r"image:\s*\S*:latest")

    def test_privileges_and_log_rotation(self) -> None:
        self.assertEqual(self.compose.count("no-new-privileges:true"), 2)
        self.assertEqual(self.compose.count("logging: *default-logging"), 2)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
