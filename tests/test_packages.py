"""Unit tests for PackageKit status mapping, queue manager, and packages.yaml validation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from selfservice.config import ConfigError, load_config
from selfservice.packages import (
    ActionDoneCallback,
    LogCallback,
    PackageExecutionReport,
    PackageQueueManager,
    PackageState,
    ProgressCallback,
    ResolveDoneCallback,
    ResolvedPackage,
    map_pk_error,
    map_pk_status,
)


class _FakeBackend:
    """In-memory fake PackageBackend for deterministic queue tests."""

    def __init__(self, resolved: dict[str, ResolvedPackage] | None = None) -> None:
        self.resolved = resolved or {}
        self.calls: list[tuple[str, str]] = []
        self.cancelled = False
        self._pending_progress: ProgressCallback | None = None
        self._pending_done: ActionDoneCallback | None = None
        self._pending_log: LogCallback | None = None

    def is_available(self) -> tuple[bool, str]:
        return True, ""

    def resolve_packages(self, names: list[str], on_done: ResolveDoneCallback) -> None:
        self.calls.append(("resolve", ",".join(names)))
        on_done({n: self.resolved[n] for n in names if n in self.resolved}, None)

    def get_details(self, pk_id: str, on_done: object) -> None:
        self.calls.append(("details", pk_id))
        on_done(None)  # type: ignore[operator]

    def refresh_cache(
        self,
        force: bool,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        self.calls.append(("refresh", str(force)))
        self._pending_progress = on_progress
        self._pending_done = on_done
        self._pending_log = on_log

    def install_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        self.calls.append(("install", pk_id))
        self._pending_op = ("install", pk_id.split(";")[0])
        self._pending_progress = on_progress
        self._pending_done = on_done
        self._pending_log = on_log

    def update_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        self.calls.append(("update", pk_id))
        self._pending_op = ("update", pk_id.split(";")[0])
        self._pending_progress = on_progress
        self._pending_done = on_done
        self._pending_log = on_log

    def remove_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        self.calls.append(("remove", pk_id))
        self._pending_op = ("remove", pk_id.split(";")[0])
        self._pending_progress = on_progress
        self._pending_done = on_done
        self._pending_log = on_log

    def cancel_current(self) -> None:
        self.cancelled = True

    def emit_log(self, line: str) -> None:
        assert self._pending_log is not None
        self._pending_log(line)

    def emit_progress(self, state: PackageState, percent: int, message: str) -> None:
        assert self._pending_progress is not None
        self._pending_progress(state, percent, message)

    def finish(self, ok: bool = True, message: str = "", cancelled: bool = False) -> None:
        assert self._pending_done is not None
        pending_op = getattr(self, "_pending_op", None)
        if ok and pending_op is not None:
            kind, name = pending_op
            entry = self.resolved.get(name)
            if entry is not None:
                if kind in ("install", "update"):
                    entry.installed_pk_id = entry.available_pk_id
                    entry.installed_version = entry.available_version
                elif kind == "remove":
                    entry.installed_pk_id = None
                    entry.installed_version = ""
        cb = self._pending_done
        self._pending_done = None
        self._pending_progress = None
        self._pending_log = None
        self._pending_op = None
        cb(ok, message, cancelled)


class PackageMappingTests(unittest.TestCase):
    def test_status_mapping_lock_and_progress(self) -> None:
        state, msg = map_pk_status("WAITING_FOR_LOCK")
        self.assertEqual(state, PackageState.WAITING_LOCK)
        self.assertIn("Менеджер пакетів зайнятий", msg)

        state_dl, msg_dl = map_pk_status("DOWNLOAD")
        self.assertEqual(state_dl, PackageState.RUNNING)
        self.assertIn("Завантаження", msg_dl)

    def test_error_mapping(self) -> None:
        msg, cancelled = map_pk_error("TRANSACTION_CANCELLED", "")
        self.assertTrue(cancelled)
        self.assertIn("скасовано", msg.lower())

        msg_auth, cancelled_auth = map_pk_error("NOT_AUTHORIZED", "Not authorized")
        self.assertTrue(cancelled_auth)
        self.assertIn("Авторизацію", msg_auth)

        msg_lock, cancelled_lock = map_pk_error("LOCK_REQUIRED", "Could not get lock")
        self.assertFalse(cancelled_lock)
        self.assertIn("заблокований", msg_lock)


class PackageQueueTests(unittest.TestCase):
    def _make_manager(self) -> tuple[PackageQueueManager, _FakeBackend]:
        backend = _FakeBackend(
            resolved={
                "htop": ResolvedPackage(
                    apt_name="htop",
                    available_pk_id="htop;3.3.0;amd64;ubuntu",
                    available_version="3.3.0",
                ),
                "vlc": ResolvedPackage(
                    apt_name="vlc",
                    available_pk_id="vlc;3.0.20;amd64;ubuntu",
                    available_version="3.0.20",
                ),
                "git": ResolvedPackage(
                    apt_name="git",
                    installed_pk_id="git;2.43.0;amd64;installed",
                    installed_version="2.43.0",
                ),
            }
        )
        mgr = PackageQueueManager(backend)
        mgr.set_packages(["htop", "vlc", "git", "missing"])
        mgr.resolve_all()
        return mgr, backend

    def test_resolve_populates_states(self) -> None:
        mgr, _backend = self._make_manager()
        st = mgr.get_statuses()
        self.assertEqual(st["htop"].state, PackageState.AVAILABLE)
        self.assertEqual(st["git"].state, PackageState.INSTALLED)
        self.assertEqual(st["missing"].state, PackageState.NOT_FOUND)

    def test_queue_runs_sequentially_and_reports_lock(self) -> None:
        mgr, backend = self._make_manager()
        self.assertTrue(mgr.enqueue_install("htop"))
        self.assertTrue(mgr.enqueue_install("vlc"))

        # Only the first install should start immediately.
        install_calls = [c for c in backend.calls if c[0] == "install"]
        self.assertEqual(len(install_calls), 1)
        self.assertEqual(mgr.get_statuses()["vlc"].state, PackageState.QUEUED)

        backend.emit_progress(PackageState.WAITING_LOCK, -1, "apt locked")
        self.assertEqual(mgr.get_statuses()["htop"].state, PackageState.WAITING_LOCK)
        self.assertIsNotNone(mgr.lock_banner_message)

        backend.emit_progress(PackageState.RUNNING, 50, "Завантаження…")
        self.assertIsNone(mgr.lock_banner_message)
        self.assertEqual(mgr.get_statuses()["htop"].progress_percent, 50)

        backend.finish(ok=True)
        self.assertEqual(mgr.get_statuses()["htop"].state, PackageState.INSTALLED)
        install_calls = [c for c in backend.calls if c[0] == "install"]
        self.assertEqual(len(install_calls), 2)
        backend.finish(ok=True)
        self.assertEqual(mgr.get_statuses()["vlc"].state, PackageState.INSTALLED)

    def test_cancel_queued_and_active(self) -> None:
        mgr, backend = self._make_manager()
        mgr.enqueue_install("htop")
        mgr.enqueue_install("vlc")

        mgr.cancel("vlc")
        self.assertEqual(mgr.get_statuses()["vlc"].state, PackageState.AVAILABLE)
        self.assertFalse(backend.cancelled)

        mgr.cancel("htop")
        self.assertTrue(backend.cancelled)
        backend.finish(ok=False, message="Операцію скасовано.", cancelled=True)
        self.assertEqual(mgr.get_statuses()["htop"].state, PackageState.AVAILABLE)

    def test_update_detected_and_enqueued(self) -> None:
        backend = _FakeBackend(
            resolved={
                "curl": ResolvedPackage(
                    apt_name="curl",
                    installed_pk_id="curl;8.5.0-2ubuntu10.1;amd64;installed",
                    available_pk_id="curl;8.5.0-2ubuntu10.17;amd64;ubuntu",
                    installed_version="8.5.0-2ubuntu10.1",
                    available_version="8.5.0-2ubuntu10.17",
                ),
            }
        )
        mgr = PackageQueueManager(backend)
        mgr.set_packages(["curl"])
        mgr.resolve_all()

        st = mgr.get_statuses()["curl"]
        self.assertEqual(st.state, PackageState.INSTALLED)
        self.assertTrue(st.has_update)
        self.assertFalse(mgr.enqueue_install("curl"))
        self.assertTrue(mgr.enqueue_update("curl"))
        backend.finish(ok=True)
        st_after = mgr.get_statuses()["curl"]
        self.assertEqual(st_after.state, PackageState.INSTALLED)
        self.assertFalse(st_after.has_update)
        self.assertEqual(st_after.installed_version, "8.5.0-2ubuntu10.17")

    def test_completed_report_contains_full_log_versions_duration_and_cancel(self) -> None:
        reports: list[PackageExecutionReport] = []
        backend = _FakeBackend(
            resolved={
                "htop": ResolvedPackage(
                    apt_name="htop",
                    available_pk_id="htop;3.3.0;amd64;ubuntu",
                    available_version="3.3.0",
                ),
                "curl": ResolvedPackage(
                    apt_name="curl",
                    installed_pk_id="curl;8.5.0-2ubuntu10.1;amd64;installed",
                    available_pk_id="curl;8.5.0-2ubuntu10.17;amd64;ubuntu",
                    installed_version="8.5.0-2ubuntu10.1",
                    available_version="8.5.0-2ubuntu10.17",
                ),
            }
        )
        mgr = PackageQueueManager(backend, on_completed=reports.append)
        mgr.set_packages(["htop", "curl"])
        mgr.resolve_all()

        # 1. Install with log lines
        self.assertTrue(mgr.enqueue_install("htop"))
        backend.emit_log("Get htop (3.3.0) [amd64]...")
        backend.emit_log("Setting up htop (3.3.0) [amd64]...")
        backend.finish(ok=True)

        self.assertEqual(len(reports), 1)
        install_rep = reports[0]
        self.assertEqual(install_rep.kind, "install")
        self.assertEqual(install_rep.apt_name, "htop")
        self.assertTrue(install_rep.ok)
        self.assertFalse(install_rep.cancelled)
        self.assertGreaterEqual(install_rep.duration_sec, 0.0)
        self.assertEqual(install_rep.target_pk_id, "htop;3.3.0;amd64;ubuntu")
        self.assertEqual(install_rep.from_version, "")
        self.assertEqual(install_rep.to_version, "3.3.0")
        self.assertIn("$ pkcon install htop", install_rep.log_text)
        self.assertIn("Get htop (3.3.0) [amd64]...", install_rep.log_text)
        self.assertIn("Setting up htop (3.3.0) [amd64]...", install_rep.log_text)
        self.assertIn("Done: htop installed successfully.", install_rep.log_text)

        # 2. Update with version transition
        self.assertTrue(mgr.enqueue_update("curl"))
        backend.emit_log("Updating curl (8.5.0-2ubuntu10.17) [amd64]...")
        backend.finish(ok=True)

        update_rep = reports[1]
        self.assertEqual(update_rep.kind, "update")
        self.assertEqual(update_rep.from_version, "8.5.0-2ubuntu10.1")
        self.assertEqual(update_rep.to_version, "8.5.0-2ubuntu10.17")
        self.assertIn("Updating curl", update_rep.log_text)

        # 3. Cancelled operation records cancelled=True and log up to cancellation
        self.assertTrue(mgr.enqueue_remove("htop"))
        backend.emit_log("Removing htop (3.3.0) [amd64]...")
        mgr.cancel("htop")
        backend.finish(ok=False, message="Операцію скасовано.", cancelled=True)

        cancel_rep = reports[2]
        self.assertEqual(cancel_rep.kind, "remove")
        self.assertFalse(cancel_rep.ok)
        self.assertTrue(cancel_rep.cancelled)
        self.assertEqual(cancel_rep.from_version, "3.3.0")
        self.assertIn("Removing htop", cancel_rep.log_text)
        self.assertIn("Cancelled.", cancel_rep.log_text)


class PackageConfigValidationTests(unittest.TestCase):
    def test_load_bundled_packages_yaml(self) -> None:
        example = Path(__file__).resolve().parent.parent / "examples" / "config.yaml"
        cfg = load_config(example)
        self.assertTrue(cfg.ui.show_packages)
        self.assertIsNotNone(cfg.packages_path)
        self.assertEqual(cfg.packages_path.name, "packages.yaml")
        self.assertGreaterEqual(len(cfg.packages), 3)

    def test_reject_invalid_package_names_and_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "config.yaml"
            pkg_path = tmp_path / "packages.yaml"
            cfg_path.write_text('app:\n  title: "Test"\n', encoding="utf-8")

            for bad_id in ("/tmp/evil.deb", "pkg.deb", "../bad", "--option", "BadCase"):
                pkg_path.write_text(f'items:\n  - id: "{bad_id}"\n', encoding="utf-8")
                with self.assertRaises(ConfigError, msg=f"Should reject {bad_id}"):
                    load_config(cfg_path)

            pkg_path.write_text(
                'items:\n  - id: "htop"\n  - id: "htop"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_snap_package_config_valid_and_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "config.yaml"
            pkg_path = tmp_path / "packages.yaml"
            cfg_path.write_text('app:\n  title: "Test"\n', encoding="utf-8")

            pkg_path.write_text(
                'items:\n'
                '  - id: "code"\n'
                '    title: "VS Code"\n'
                '    source: "snap"\n'
                '    channel: "latest/stable"\n'
                '    classic: true\n'
                '  - id: "htop"\n',
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            self.assertEqual(len(cfg.packages), 2)
            snap_pkg = cfg.packages[0]
            self.assertEqual(snap_pkg.source, "snap")
            self.assertEqual(snap_pkg.channel, "latest/stable")
            self.assertTrue(snap_pkg.classic)
            apt_pkg = cfg.packages[1]
            self.assertEqual(apt_pkg.source, "apt")
            self.assertIsNone(apt_pkg.channel)
            self.assertFalse(apt_pkg.classic)

            # Invalid source
            pkg_path.write_text('items:\n  - id: "code"\n    source: "flatpak"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

            # Invalid snap names
            for bad_id in ("/tmp/app.snap", "app.snap", "-bad", "bad-", "BadName"):
                pkg_path.write_text(
                    f'items:\n  - id: "{bad_id}"\n    source: "snap"\n',
                    encoding="utf-8",
                )
                with self.assertRaises(ConfigError, msg=f"Should reject snap id {bad_id}"):
                    load_config(cfg_path)

            # channel / classic not allowed for apt
            pkg_path.write_text('items:\n  - id: "htop"\n    channel: "latest/stable"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

            pkg_path.write_text('items:\n  - id: "htop"\n    classic: true\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(cfg_path)


class SnapBackendTests(unittest.TestCase):
    def test_parse_snap_cli_outputs(self) -> None:
        from selfservice.packages import (
            _parse_snap_info,
            _parse_snap_list,
            _parse_snap_refresh_list,
        )

        list_out = (
            "Name    Version   Rev   Tracking       Publisher   Notes\n"
            "code    1.96.2    179   latest/stable  vscode*     classic\n"
            "slack   4.41.97   175   latest/stable  slack*      -\n"
        )
        self.assertEqual(_parse_snap_list(list_out), {"code": "1.96.2", "slack": "4.41.97"})

        refresh_out = (
            "Name   Version  Rev  Size   Publisher  Notes\n"
            "code   1.97.0   180  140MB  vscode*    classic\n"
        )
        self.assertEqual(_parse_snap_refresh_list(refresh_out), {"code": "1.97.0"})

        info_out = (
            "name:      code\n"
            "summary:   Code editing. Redefined.\n"
            "website:   https://code.visualstudio.com/\n"
            "license:   Proprietary\n"
            "description: |\n"
            "  Visual Studio Code is a lightweight editor.\n"
            "  Works on Linux.\n"
            "channels:\n"
            "  latest/stable:    1.97.0 2026-01-01 (180) 140MB classic\n"
            "  latest/edge:      1.98.0 2026-01-02 (181) 141MB classic\n"
        )
        ver, details = _parse_snap_info(info_out)
        self.assertEqual(ver, "1.97.0")
        self.assertEqual(details.summary, "Code editing. Redefined.")
        self.assertEqual(details.license, "Proprietary")
        self.assertEqual(details.url, "https://code.visualstudio.com/")
        self.assertEqual(details.download_size_bytes, 140 * 1024 * 1024)
        self.assertIn("lightweight editor", details.description)

        edge_ver, edge_details = _parse_snap_info(info_out, channel="latest/edge")
        self.assertEqual(edge_ver, "1.98.0")
        self.assertEqual(edge_details.download_size_bytes, 141 * 1024 * 1024)

    def test_composite_backend_routes_apt_and_snap(self) -> None:
        from selfservice.config import PackageItemSpec
        from selfservice.packages import CompositePackageBackend

        apt_backend = _FakeBackend()
        snap_backend = _FakeBackend()
        apt_backend.resolved["htop"] = ResolvedPackage(
            apt_name="htop", available_pk_id="htop;3.3.0;amd64;ubuntu", available_version="3.3.0"
        )
        snap_backend.resolved["code"] = ResolvedPackage(
            apt_name="code", available_pk_id="snap:code", available_version="1.97.0"
        )

        composite = CompositePackageBackend(apt_backend, snap_backend)
        composite.set_package_specs([
            PackageItemSpec(id="htop", title="htop", source="apt"),
            PackageItemSpec(id="code", title="VS Code", source="snap", classic=True),
        ])

        self.assertEqual(composite.is_available(), (True, ""))

        got: dict[str, ResolvedPackage] = {}
        composite.resolve_packages(["htop", "code"], lambda res, _err: got.update(res))
        self.assertEqual(set(got.keys()), {"htop", "code"})
        self.assertEqual(got["code"].available_pk_id, "snap:code")

        composite.install_package("snap:code", lambda *_: None, lambda *_: None)
        self.assertEqual(snap_backend.calls[-1], ("install", "snap:code"))
        self.assertNotIn(("install", "snap:code"), apt_backend.calls)

        composite.install_package("htop;3.3.0;amd64;ubuntu", lambda *_: None, lambda *_: None)
        self.assertEqual(apt_backend.calls[-1], ("install", "htop;3.3.0;amd64;ubuntu"))
