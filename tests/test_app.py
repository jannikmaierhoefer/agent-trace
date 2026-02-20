from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from langfuse_cli.app import (
    CLAUDE_SETTINGS,
    HOOKS_DIR,
    POST_TOOL_HOOK_COMMAND,
    SESSION_FILE,
    STOP_HOOK_COMMAND,
    TRACES_DIR,
    disable_command,
    enable_command,
    ensure_hook_entry,
    load_json,
    load_manifests,
    parse_github_commit_url,
    remove_hook_command,
    status_command,
    traces_command,
)


def run(cmd: list[str], cwd: Path) -> str:
    return subprocess.check_output(cmd, cwd=str(cwd), text=True).strip()


class AppTests(unittest.TestCase):
    def test_parse_github_commit_url(self) -> None:
        sha = "abc1234"
        self.assertEqual(
            parse_github_commit_url("git@github.com:org/repo.git", sha),
            "https://github.com/org/repo/commit/abc1234",
        )
        self.assertEqual(
            parse_github_commit_url("https://github.com/org/repo.git", sha),
            "https://github.com/org/repo/commit/abc1234",
        )
        self.assertEqual(
            parse_github_commit_url("ssh://git@github.com/org/repo.git", sha),
            "https://github.com/org/repo/commit/abc1234",
        )
        self.assertIsNone(parse_github_commit_url("git@gitlab.com:org/repo.git", sha))

    def test_hook_entry_idempotent(self) -> None:
        settings: dict = {}
        changed_first = ensure_hook_entry(settings, "Stop", "*", STOP_HOOK_COMMAND)
        changed_second = ensure_hook_entry(settings, "Stop", "*", STOP_HOOK_COMMAND)
        self.assertTrue(changed_first)
        self.assertFalse(changed_second)
        self.assertEqual(len(settings["hooks"]["Stop"]), 1)
        self.assertEqual(len(settings["hooks"]["Stop"][0]["hooks"]), 1)

    def test_remove_hook_command(self) -> None:
        settings = {
            "hooks": {
                "PostToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {"type": "command", "command": POST_TOOL_HOOK_COMMAND},
                            {"type": "command", "command": "./other.py"},
                        ],
                    }
                ]
            }
        }
        changed = remove_hook_command(settings, "PostToolUse", POST_TOOL_HOOK_COMMAND)
        self.assertTrue(changed)
        hooks = settings["hooks"]["PostToolUse"][0]["hooks"]
        self.assertEqual(len(hooks), 1)
        self.assertEqual(hooks[0]["command"], "./other.py")

    def test_enable_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run(["git", "init"], repo)
            run(["git", "config", "user.email", "dev@example.com"], repo)
            run(["git", "config", "user.name", "Dev"], repo)
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            run(["git", "add", "README.md"], repo)
            run(["git", "commit", "-m", "init"], repo)

            args = Namespace(
                host="https://cloud.langfuse.com",
                project=None,
                public_key="pk",
                secret_key="sk",
                yes=True,
                non_interactive=True,
                write_gitignore=False,
                dry_run=False,
            )
            previous = Path.cwd()
            try:
                os.chdir(repo)
                self.assertEqual(enable_command(args), 0)
                self.assertEqual(enable_command(args), 0)
            finally:
                os.chdir(previous)

            settings = load_json(repo / CLAUDE_SETTINGS)
            self.assertEqual(len(settings["hooks"]["Stop"]), 1)
            self.assertEqual(len(settings["hooks"]["PostToolUse"]), 1)
            self.assertEqual(len(settings["hooks"]["Stop"][0]["hooks"]), 1)
            self.assertEqual(len(settings["hooks"]["PostToolUse"][0]["hooks"]), 1)
            self.assertTrue((repo / HOOKS_DIR / "write_session_state.py").exists())
            self.assertTrue((repo / HOOKS_DIR / "link_git_commit.py").exists())
            self.assertTrue((repo / TRACES_DIR).exists())
            self.assertTrue((repo / SESSION_FILE.parent).exists())

    def test_disable_keeps_traces_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run(["git", "init"], repo)
            run(["git", "config", "user.email", "dev@example.com"], repo)
            run(["git", "config", "user.name", "Dev"], repo)
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            run(["git", "add", "README.md"], repo)
            run(["git", "commit", "-m", "init"], repo)
            (repo / TRACES_DIR).mkdir(parents=True, exist_ok=True)
            (repo / TRACES_DIR / "session-1.json").write_text("{}", encoding="utf-8")

            enable_args = Namespace(
                host="https://cloud.langfuse.com",
                project=None,
                public_key="pk",
                secret_key="sk",
                yes=True,
                non_interactive=True,
                write_gitignore=False,
                dry_run=False,
            )
            disable_args = Namespace(remove_files=False, purge=False)
            previous = Path.cwd()
            try:
                os.chdir(repo)
                self.assertEqual(enable_command(enable_args), 0)
                self.assertEqual(disable_command(disable_args), 0)
            finally:
                os.chdir(previous)

            settings = load_json(repo / CLAUDE_SETTINGS)
            self.assertFalse(settings.get("hooks", {}).get("Stop"))
            self.assertFalse(settings.get("hooks", {}).get("PostToolUse"))
            self.assertTrue((repo / TRACES_DIR / "session-1.json").exists())

    def test_load_manifests_sorted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / TRACES_DIR).mkdir(parents=True, exist_ok=True)
            older = {
                "session_id": "a",
                "created_at": "2026-02-20T10:00:00Z",
                "trace_url": "https://example.com/1",
            }
            newer = {
                "session_id": "b",
                "created_at": "2026-02-20T11:00:00Z",
                "trace_url": "https://example.com/2",
            }
            (repo / TRACES_DIR / "a.json").write_text(json.dumps(older), encoding="utf-8")
            (repo / TRACES_DIR / "b.json").write_text(json.dumps(newer), encoding="utf-8")
            manifests = load_manifests(repo)
            self.assertEqual(manifests[0]["session_id"], "b")
            self.assertEqual(manifests[1]["session_id"], "a")

    def test_status_and_traces_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run(["git", "init"], repo)
            run(["git", "config", "user.email", "dev@example.com"], repo)
            run(["git", "config", "user.name", "Dev"], repo)
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            run(["git", "add", "README.md"], repo)
            run(["git", "commit", "-m", "init"], repo)

            enable_args = Namespace(
                host="https://cloud.langfuse.com",
                project=None,
                public_key="pk",
                secret_key="sk",
                yes=True,
                non_interactive=True,
                write_gitignore=False,
                dry_run=False,
            )
            previous = Path.cwd()
            try:
                os.chdir(repo)
                self.assertEqual(enable_command(enable_args), 0)
                manifest = {
                    "session_id": "abc123",
                    "trace_url": "https://cloud.langfuse.com/project/x/traces/t",
                    "trace_id": "trace_1",
                    "commit_sha": "deadbeef",
                    "commit_url": "https://github.com/org/repo/commit/deadbeef",
                    "branch": "main",
                    "commit_message": "Add feature",
                    "created_at": "2026-02-20T10:06:00Z",
                }
                (repo / TRACES_DIR / "abc123.json").write_text(json.dumps(manifest), encoding="utf-8")

                status_buf = StringIO()
                with redirect_stdout(status_buf):
                    self.assertEqual(status_command(Namespace(json=True)), 0)
                status_payload = json.loads(status_buf.getvalue())
                self.assertTrue(status_payload["in_git_repo"])
                self.assertTrue(status_payload["hooks_installed"])
                self.assertTrue(status_payload["langfuse_config_ok"])

                traces_buf = StringIO()
                with redirect_stdout(traces_buf):
                    self.assertEqual(
                        traces_command(Namespace(limit=20, since=None, open=None, json=True)),
                        0,
                    )
                traces_payload = json.loads(traces_buf.getvalue())
                self.assertEqual(len(traces_payload), 1)
                self.assertEqual(traces_payload[0]["session_id"], "abc123")
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
