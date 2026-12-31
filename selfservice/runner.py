"""Asynchronous process runner and local execution history store."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from selfservice.config import (
    DEFAULT_POLKIT_HELPER,
    ActionSpec,
    DashboardItemSpec,
    render_command,
    render_dashboard_command,
)

_HIDDEN_POLKIT_MARKERS = (DEFAULT_POLKIT_HELPER, "selfservice-helper", "/etc/selfservice")


def _contains_hidden_polkit_path(text: str) -> bool:
    return any(marker in text for marker in _HIDDEN_POLKIT_MARKERS)


@dataclass(slots=True)
class ExecutionResult:
    """Result of a completed (or cancelled) action execution."""

    action_id: str
    action_title: str
    command_display: str
    exit_code: int
    output: str
    duration_sec: float
    timestamp: str
    cancelled: bool = False


def get_history_path() -> Path:
    """Return XDG-compliant path for execution history JSONL."""
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "selfservice" / "history.jsonl"


def append_history(result: ExecutionResult, history_path: Path | None = None) -> None:
    """Append an execution result to the JSONL history file."""
    target = history_path or get_history_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(result), ensure_ascii=False) + "\n")


def load_history(limit: int = 50, history_path: Path | None = None) -> list[ExecutionResult]:
    """Load the most recent execution records (newest first)."""
    target = history_path or get_history_path()
    if not target.exists():
        return []

    records: list[ExecutionResult] = []
    with target.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                records.append(ExecutionResult(**raw))
            except (json.JSONDecodeError, TypeError):
                continue

    return list(reversed(records[-limit:]))


class RunningTask:
    """Handle for an asynchronously executing command."""

    def __init__(
        self,
        action: ActionSpec,
        values: dict[str, object],
        on_output: Callable[[str], None] | None = None,
        on_finished: Callable[[ExecutionResult], None] | None = None,
        history_path: Path | None = None,
    ) -> None:
        self.action = action
        self.values = values
        self._on_output = on_output
        self._on_finished = on_finished
        self._history_path = history_path
        self._process: subprocess.Popen[str] | None = None
        self._cancelled = False
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start command execution in a background thread."""
        cmd, use_shell = render_command(self.action, self.values)
        is_polkit = self.action.elevate == "polkit"
        if is_polkit and isinstance(cmd, list) and len(cmd) >= 2 and cmd[1] == DEFAULT_POLKIT_HELPER:
            cmd_display = " ".join(cmd[2:])
        else:
            cmd_display = cmd if isinstance(cmd, str) else " ".join(cmd)

        env = os.environ.copy()
        env.update(self.action.env)

        def _worker() -> None:
            start_ts = time.monotonic()
            timestamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
            chunks: list[str] = []
            exit_code = -1

            try:
                proc = subprocess.Popen(
                    cmd,
                    shell=use_shell,
                    cwd=self.action.cwd or None,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                with self._lock:
                    self._process = proc

                if proc.stdout is not None:
                    try:
                        for line in proc.stdout:
                            display_line = (
                                "Помилка\n"
                                if is_polkit and _contains_hidden_polkit_path(line)
                                else line
                            )
                            chunks.append(display_line)
                            if self._on_output is not None:
                                self._on_output(display_line)
                    finally:
                        proc.stdout.close()

                exit_code = proc.wait()
            except Exception as exc:
                err_line = "Помилка\n" if is_polkit else f"[Помилка запуску]: {exc}\n"
                chunks.append(err_line)
                if self._on_output is not None:
                    self._on_output(err_line)
                exit_code = 127

            duration = round(time.monotonic() - start_ts, 2)
            result = ExecutionResult(
                action_id=self.action.id,
                action_title=self.action.title,
                command_display=cmd_display,
                exit_code=exit_code,
                output="".join(chunks),
                duration_sec=duration,
                timestamp=timestamp,
                cancelled=self._cancelled,
            )
            append_history(result, self._history_path)
            if self._on_finished is not None:
                self._on_finished(result)

        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        """Request termination of the running process."""
        with self._lock:
            self._cancelled = True
            proc = self._process
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()

    def wait(self, timeout: float | None = None) -> None:
        """Wait for the background thread to complete (useful in tests)."""
        if self._thread is not None:
            self._thread.join(timeout=timeout)


def run_dashboard_probe(item: DashboardItemSpec, timeout: float | None = None) -> tuple[str, bool]:
    """Execute a lightweight status probe for a dashboard item and return (text, ok)."""
    effective_timeout = item.timeout_sec if timeout is None else timeout
    try:
        cmd, use_shell = render_dashboard_command(item)
        proc = subprocess.run(
            cmd,
            shell=use_shell,
            capture_output=True,
            text=True,
            timeout=effective_timeout,
        )
    except subprocess.TimeoutExpired:
        return "Таймаут", False
    except OSError as exc:
        if item.elevate == "polkit":
            return "Помилка", False
        return f"Помилка: {exc}", False

    stdout = proc.stdout.strip()
    stderr = proc.stderr.strip()

    if item.service:
        state = stdout or stderr or f"код {proc.returncode}"
        if item.ok_values is not None:
            is_ok = state in item.ok_values
        else:
            is_ok = proc.returncode == 0 and state == "active"

        if state == "active":
            return "Активний", is_ok
        if state == "inactive":
            return "Неактивний", is_ok
        if state == "failed":
            return "Помилка (failed)", is_ok
        return state, is_ok

    if proc.returncode == 0:
        text = stdout or "—"
        is_ok = (stdout in item.ok_values) if item.ok_values is not None else True
        return text, is_ok
    if item.elevate == "polkit" or _contains_hidden_polkit_path(stderr) or _contains_hidden_polkit_path(stdout):
        return "Помилка", False
    if item.ok_values is not None and stdout in item.ok_values:
        return stdout, True
    return stderr or stdout or f"Помилка (код {proc.returncode})", False
