"""Unit tests for asynchronous command runner and history persistence."""

from __future__ import annotations

import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from selfservice.config import ActionSpec, DashboardItemSpec
from selfservice.runner import ExecutionResult, RunningTask, load_history, run_dashboard_probe


class RunnerTests(unittest.TestCase):
    def test_run_command_captures_output_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            history_file = Path(tmpdir) / "history.jsonl"
            action = ActionSpec(id="hello", title="Hello", command="echo hello_selfservice", shell=True)
            lines: list[str] = []
            results: list[ExecutionResult] = []

            task = RunningTask(
                action,
                {},
                on_output=lines.append,
                on_finished=results.append,
                history_path=history_file,
            )
            task.start()
            task.wait(timeout=5.0)

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].exit_code, 0)
            self.assertIn("hello_selfservice", results[0].output)
            self.assertIn("hello_selfservice\n", lines)

            loaded = load_history(limit=10, history_path=history_file)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].action_id, "hello")

    def test_cancel_long_running_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            history_file = Path(tmpdir) / "history.jsonl"
            action = ActionSpec(id="sleeper", title="Sleep", command=["sleep", "10"], shell=False)
            results: list[ExecutionResult] = []

            task = RunningTask(
                action,
                {},
                on_finished=results.append,
                history_path=history_file,
            )
            task.start()
            time.sleep(0.15)
            task.cancel()
            task.wait(timeout=5.0)

            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].cancelled)
            self.assertNotEqual(results[0].exit_code, 0)

    def test_dashboard_probe_hides_polkit_helper_path(self) -> None:
        item = DashboardItemSpec(
            id="serial",
            title="Serial",
            command=["/usr/sbin/dmidecode", "-s", "system-serial-number"],
            shell=False,
            elevate="polkit",
        )
        fake_proc = subprocess.CompletedProcess(
            args=["pkexec", "/usr/local/libexec/selfservice-helper"],
            returncode=127,
            stdout="",
            stderr="Error accessing /usr/local/libexec/selfservice-helper: No such file or directory",
        )
        with patch("selfservice.runner.subprocess.run", return_value=fake_proc):
            text, ok = run_dashboard_probe(item)

        self.assertFalse(ok)
        self.assertEqual(text, "Помилка")
        self.assertNotIn("selfservice-helper", text)

    def test_dashboard_probe_uses_item_timeout_and_ok_values(self) -> None:
        svc_item = DashboardItemSpec(
            id="svc",
            title="Service",
            command=["systemctl", "is-active", "demo.service"],
            shell=False,
            service="demo.service",
            timeout_sec=2.5,
            ok_values=["active", "reloading"],
        )
        fake_reloading = subprocess.CompletedProcess(
            args=svc_item.command,
            returncode=3,
            stdout="reloading\n",
            stderr="",
        )
        with patch("selfservice.runner.subprocess.run", return_value=fake_reloading) as mock_run:
            text, ok = run_dashboard_probe(svc_item)

        self.assertTrue(ok)
        self.assertEqual(text, "reloading")
        self.assertEqual(mock_run.call_args.kwargs["timeout"], 2.5)

        cmd_item = DashboardItemSpec(
            id="health",
            title="Health",
            command="echo DEGRADED",
            shell=True,
            ok_values=["OK"],
        )
        fake_degraded = subprocess.CompletedProcess(
            args="echo DEGRADED",
            returncode=0,
            stdout="DEGRADED\n",
            stderr="",
        )
        with patch("selfservice.runner.subprocess.run", return_value=fake_degraded):
            text, ok = run_dashboard_probe(cmd_item)

        self.assertFalse(ok)
        self.assertEqual(text, "DEGRADED")


if __name__ == "__main__":
    unittest.main()
