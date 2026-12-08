#!/usr/bin/env python3
"""Offline regression checks: preserve failures, cap output, and deduplicate real usage."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).with_name("claude-usage.py")
SPEC = importlib.util.spec_from_file_location("claude_usage", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class UsageTests(unittest.TestCase):
    """Exercise hook contracts and command outcomes without invoking Claude or GitHub."""

    def invoke(self, arguments, stdin=None):
        """Isolate logs in a temporary home so tests cannot touch personal files."""
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run([sys.executable, str(SCRIPT), *arguments], input=stdin,
                                    capture_output=True, text=True,
                                    env=dict(os.environ, HOME=home, CLAUDE_USAGE_GUARD_DISABLED="0"),
                                    timeout=10)
            return result

    def test_polling_detection(self):
        """Catch real wait commands while allowing logs, searches, and quoted examples."""
        for command in ("sleep 60", "sleep 1 && gh pr view 1", "tail -n 20 -f x.log",
                        "watch gh pr view 1", "gh pr checks 1 --watch",
                        "while true; do sleep 10; done", "/bin/sleep 30",
                        "npm run dev & sleep 5", "cat <<EOF > f\nx\nEOF\nsleep 3",
                        "(true) & sleep 2"):
            with self.subTest(command=command):
                self.assertTrue(MODULE.polling_command(command))
        for command in ("echo 'sleep 60'", "tail -n 30 x.log", "rg sleep src",
                        "python3 script.py", "bash pr-wait.sh 1 org/repo",
                        "cat > poll.sh <<'EOF'\nsleep 5\nwatch x\nEOF\nchmod +x poll.sh",
                        "cat <<-EOF > f\n\ttail -f x.log\n\tEOF",
                        "npm run dev &", "sleep 60 &", "(sleep 60; notify-send done) &"):
            with self.subTest(command=command):
                self.assertFalse(MODULE.polling_command(command))

    def test_guard_denies_only_foreground_waits(self):
        """Keep background jobs and ordinary permissions untouched by the cost guard."""
        event = {"tool_name": "Bash", "tool_input": {"command": "sleep 10"}}
        result = self.invoke(["guard"], json.dumps(event))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        event["tool_input"]["run_in_background"] = True
        self.assertEqual(self.invoke(["guard"], json.dumps(event)).stdout, "")
        self.assertEqual(self.invoke(["guard"], "invalid JSON").returncode, 0)
        event = {"tool_name": "Bash", "tool_input": {"command": "git status"}}
        self.assertEqual(self.invoke(["guard"], json.dumps(event)).stdout, "")

    def test_output_is_bounded_and_failure_is_preserved(self):
        """Large output must not flood context or hide a failing command's exit code."""
        for status in (0, 7):
            result = self.invoke(["run", "--", sys.executable, "-c",
                                  f"print('x'*100000); print('IMPORTANT ERROR'); raise SystemExit({status})"])
            self.assertEqual(result.returncode, status)
            self.assertLess(len(result.stdout), 9000)
            self.assertIn("IMPORTANT ERROR", result.stdout)
            self.assertIn("excerpt only", result.stdout)

    def test_full_logs_are_private_and_retained(self):
        """Preserve complete diagnostics without exposing them to other local users."""
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run([sys.executable, str(SCRIPT), "run", "--", sys.executable,
                                     "-c", "print('x'*20000)"], env=dict(os.environ, HOME=home),
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0)
            logs = list((Path(home) / ".local/state/claude-usage/logs").glob("*.log"))
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0].stat().st_size, 20001)
            self.assertEqual(logs[0].stat().st_mode & 0o777, 0o600)

    def test_timeout_and_invalid_commands(self):
        """Bound waiting time and reject unusable invocations rather than reporting success."""
        result = self.invoke(["run", "--timeout", "0.05", "--", sys.executable,
                              "-c", "import time; time.sleep(30)"])
        self.assertEqual(result.returncode, 124)
        for arguments in (["run"], ["run", "--timeout", "0", "--", "true"],
                          ["run", "--timeout", "nan", "--", "true"]):
            self.assertEqual(self.invoke(arguments).returncode, 2)
        self.assertEqual(self.invoke(["run", "--", "nonexistent-claude-usage-command"]).returncode, 127)
        self.assertEqual(self.invoke(["run", "--", "/dev/null"]).returncode, 126)

    def test_report_deduplicates_and_skips_corrupt_records(self):
        """Streamed copies must not inflate counts, and incomplete live records must not crash."""
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "project"
            directory.mkdir()
            row = {"timestamp": "2026-10-22T12:00:00Z", "message": {
                "id": "same", "model": "claude-sonnet-test", "usage": {
                    "input_tokens": 5, "output_tokens": 2, "cache_read_input_tokens": 100}}}
            partial = json.dumps(row)
            row["message"]["usage"]["output_tokens"] = 9
            (directory / "a.jsonl").write_text(partial + "\n" + json.dumps(row)
                                               + '\n{"type":"progress"}\n{broken\n')
            (directory / "z.jsonl").write_text(partial + "\n")
            result = self.invoke(["report", "--since", "2026-10-22", "--projects", root])
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["totals"]["requests"], 1)
            self.assertEqual(report["totals"]["output_tokens"], 9)
            self.assertEqual(report["context_tokens"]["median"], 105)
            self.assertEqual(report["skipped_records_or_files"], 1)
            self.assertNotIn("same", result.stdout)
            empty = self.invoke(["report", "--since", "2026-10-23", "--projects", root])
            self.assertEqual(json.loads(empty.stdout)["context_tokens"]["max"], 0)

    def test_timeout_stops_descendants(self):
        """A timed-out test command must not leave a child process running on the shared node."""
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "unexpected-child-output"
            child = f"import time,pathlib; time.sleep(0.7); pathlib.Path({str(marker)!r}).write_text('alive')"
            parent = (f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); "
                      "print('child started', flush=True); time.sleep(30)")
            result = self.invoke(["run", "--timeout", "0.3", "--", sys.executable, "-c", parent])
            self.assertEqual(result.returncode, 124)
            self.assertIn("child started", result.stdout)
            time.sleep(0.8)
            self.assertFalse(marker.exists(), "timeout left a descendant running")


if __name__ == "__main__":
    unittest.main()
