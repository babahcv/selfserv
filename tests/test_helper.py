"""Unit tests for scripts/selfservice-helper allowlist validation."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "selfservice-helper"
_LOADER = importlib.machinery.SourceFileLoader("selfservice_helper", str(_HELPER_PATH))
_SPEC = importlib.util.spec_from_loader("selfservice_helper", _LOADER)
assert _SPEC is not None
helper = importlib.util.module_from_spec(_SPEC)
_LOADER.exec_module(helper)


class HelperTests(unittest.TestCase):
    def test_exact_and_pattern_matching(self) -> None:
        allowlist = {
            "exact": [["/usr/sbin/ufw", "status"]],
            "patterns": [
                ["^/usr/bin/systemctl$", "^(restart|status)$", "^(NetworkManager|ssh)$"],
            ],
        }

        self.assertTrue(helper.is_command_allowed(["/usr/sbin/ufw", "status"], allowlist))
        self.assertTrue(helper.is_command_allowed(["/usr/bin/systemctl", "restart", "ssh"], allowlist))

        self.assertFalse(helper.is_command_allowed(["/usr/sbin/ufw", "disable"], allowlist))
        self.assertFalse(helper.is_command_allowed(["/usr/bin/systemctl", "stop", "ssh"], allowlist))
        self.assertFalse(helper.is_command_allowed(["/usr/bin/systemctl", "restart", "docker"], allowlist))
        self.assertFalse(helper.is_command_allowed(["/bin/sh", "-c", "id"], allowlist))
        self.assertFalse(helper.is_command_allowed(["/usr/sbin/ufw", "status", "extra"], allowlist))
        self.assertFalse(helper.is_command_allowed([], allowlist))

    def test_load_allowlist_without_root_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "allowlist.json"
            path.write_text(
                json.dumps({"exact": [["/usr/sbin/ufw", "status"]], "patterns": []}),
                encoding="utf-8",
            )
            loaded = helper.load_allowlist(path, check_permissions=False)
            self.assertEqual(loaded["exact"], [["/usr/sbin/ufw", "status"]])

    def test_load_allowlist_rejects_non_root_when_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "allowlist.json"
            path.write_text('{"exact": [], "patterns": []}', encoding="utf-8")
            with self.assertRaises(helper.AllowlistError):
                helper.load_allowlist(path, check_permissions=True)


if __name__ == "__main__":
    unittest.main()
