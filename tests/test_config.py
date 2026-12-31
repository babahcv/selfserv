"""Unit tests for configuration loading, folder action discovery, and safe command rendering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from selfservice.config import (
    DEFAULT_POLKIT_HELPER,
    ActionSpec,
    ArgumentSpec,
    ConfigError,
    ValidationError,
    load_config,
    render_command,
    render_dashboard_command,
    validate_argument,
)


class ConfigTests(unittest.TestCase):
    def test_load_bundled_example_and_folder_actions(self) -> None:
        example = Path(__file__).resolve().parent.parent / "examples" / "config.yaml"
        cfg = load_config(example)
        self.assertEqual(cfg.title, "SelfService")
        self.assertEqual(cfg.status_duration_sec, 3)
        self.assertGreaterEqual(len(cfg.categories), 3)
        self.assertEqual(len(cfg.actions), 17)
        self.assertEqual(len(cfg.dashboard), 5)
        self.assertEqual(cfg.dashboard_auto_refresh_sec, 0)
        self.assertIsNotNone(cfg.dashboard_path)
        self.assertEqual(cfg.dashboard_path.name, "dashboard.yaml")
        self.assertEqual(cfg.start_page, "home")
        self.assertEqual(cfg.window.width, 960)
        self.assertEqual(cfg.window.height, 640)
        self.assertEqual(cfg.grid.min_columns, 2)
        self.assertEqual(cfg.grid.max_columns, 5)
        self.assertTrue(cfg.ui.show_history)
        self.assertEqual(cfg.dashboard[2].service, "falcon-sensor.service")
        self.assertEqual(cfg.dashboard[2].command, ["systemctl", "is-active", "falcon-sensor.service"])
        self.assertEqual(cfg.dashboard[2].click_action, "service-control")
        self.assertEqual(cfg.dashboard[2].ok_values, ["active"])
        self.assertTrue(cfg.dashboard[2].show_service_name)

        by_id = {a.id: a for a in cfg.actions}
        self.assertIn("ping-host", by_id)
        self.assertEqual(by_id["ping-host"].task_type, "page")
        self.assertEqual(by_id["disk-usage"].task_type, "instant")
        self.assertEqual(by_id["ubuntu-help"].task_type, "instant")
        self.assertEqual(by_id["ubuntu-help"].url, "https://help.ubuntu.com")
        self.assertEqual(by_id["service-control"].task_type, "page")
        self.assertEqual(len(by_id["service-control"].buttons), 3)
        self.assertEqual(by_id["restart-service"].success_message, "Перезапущено • працює")
        self.assertEqual(by_id["restart-service"].error_message, "Помилка • сервіс впав")
        restart_btn_action = by_id["service-control"].resolve_button_action(by_id["service-control"].buttons[2])
        self.assertEqual(restart_btn_action.success_message, "Перезапущено • працює")
        ping_action = by_id["ping-host"]
        self.assertIsNotNone(ping_action.icon_path)
        self.assertEqual(ping_action.icon_path.name, "icon.svg")
        self.assertEqual(ping_action.cwd, str(ping_action.action_dir))
        self.assertEqual(ping_action.env.get("SELFSERVICE_ACTION_DIR"), str(ping_action.action_dir))

    def test_folder_action_with_script_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "config.yaml"
            cfg_file.write_text('app:\n  title: "Test"\n', encoding="utf-8")

            action_dir = root / "actions" / "hello"
            action_dir.mkdir(parents=True)
            (action_dir / "run.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            (action_dir / "icon.png").write_bytes(b"fake-png")
            (action_dir / "action.yaml").write_text(
                'title: "Hello"\nscript: "run.sh"\nsave_to_file: true\n',
                encoding="utf-8",
            )

            cfg = load_config(cfg_file)
            self.assertEqual(len(cfg.actions), 1)
            action = cfg.actions[0]
            self.assertEqual(action.id, "hello")
            self.assertTrue(action.save_to_file)
            self.assertIsNotNone(action.icon_path)
            self.assertEqual(action.icon_path.name, "icon.png")
            self.assertEqual(action.command, ["sh", str((action_dir / "run.sh").resolve())])

    def test_missing_config_raises(self) -> None:
        with self.assertRaises(ConfigError):
            load_config("/nonexistent/path/config.yaml")

    def test_invalid_yaml_raises(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as tf:
            tf.write("categories: [unclosed\n")
            path = Path(tf.name)
        try:
            with self.assertRaises(ConfigError):
                load_config(path)
        finally:
            path.unlink(missing_ok=True)

    def test_validate_ascii_identifier_blocks_injection(self) -> None:
        arg = ArgumentSpec(name="host", title="Host", type="ascii_identifier")
        self.assertEqual(validate_argument(arg, "my-server_01.local"), "my-server_01.local")
        with self.assertRaises(ValidationError):
            validate_argument(arg, "1.1.1.1; rm -rf /")

    def test_validate_int_bounds(self) -> None:
        arg = ArgumentSpec(name="count", title="Count", type="int", min_val=1, max_val=10)
        self.assertEqual(validate_argument(arg, 5), "5")
        with self.assertRaises(ValidationError):
            validate_argument(arg, 0)
        with self.assertRaises(ValidationError):
            validate_argument(arg, 11)

    def test_render_shell_quotes_text(self) -> None:
        action = ActionSpec(
            id="echo_test",
            title="Echo",
            command="echo {{ msg }}",
            shell=True,
            arguments=[ArgumentSpec(name="msg", title="Message", type="text")],
        )
        cmd, use_shell = render_command(action, {"msg": "hello; whoami"})
        self.assertTrue(use_shell)
        self.assertEqual(cmd, "echo 'hello; whoami'")

    def test_render_elevated_argv(self) -> None:
        action = ActionSpec(
            id="restart",
            title="Restart",
            command=["systemctl", "restart", "{{ svc }}"],
            shell=False,
            elevate=True,
            arguments=[
                ArgumentSpec(
                    name="svc",
                    title="Service",
                    type="choice",
                    choices=["nginx", "ssh"],
                )
            ],
        )
        cmd, use_shell = render_command(action, {"svc": "nginx"})
        self.assertFalse(use_shell)
        self.assertEqual(cmd, ["pkexec", "systemctl", "restart", "nginx"])

    def test_url_instant_action_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "config.yaml"
            cfg_file.write_text('app:\n  title: "Test"\n', encoding="utf-8")

            action_dir = root / "actions" / "docs"
            action_dir.mkdir(parents=True)
            (action_dir / "action.yaml").write_text(
                'title: "Docs"\nurl: "https://example.com"\n',
                encoding="utf-8",
            )

            cfg = load_config(cfg_file)
            action = cfg.actions[0]
            self.assertEqual(action.task_type, "instant")
            self.assertEqual(action.command, ["xdg-open", "https://example.com"])
            self.assertFalse(action.shell)
            self.assertEqual(action.output, "toast")
            self.assertEqual(action.icon, "web-browser-symbolic")

    def test_page_action_with_multiple_buttons(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "config.yaml"
            cfg_file.write_text('app:\n  title: "Test"\n', encoding="utf-8")

            action_dir = root / "actions" / "svc"
            action_dir.mkdir(parents=True)
            (action_dir / "action.yaml").write_text(
                'title: "Service"\n'
                'arguments:\n'
                '  - name: "svc"\n'
                '    title: "Service"\n'
                '    type: "choice"\n'
                '    choices: ["nginx", "ssh"]\n'
                'buttons:\n'
                '  - id: "status"\n'
                '    title: "Status"\n'
                '    command: "systemctl status {{ svc }}"\n'
                '  - id: "restart"\n'
                '    title: "Restart"\n'
                '    style: "suggested"\n'
                '    elevate: true\n'
                '    command: ["systemctl", "restart", "{{ svc }}"]\n',
                encoding="utf-8",
            )

            cfg = load_config(cfg_file)
            action = cfg.actions[0]
            self.assertEqual(action.task_type, "page")
            self.assertEqual(len(action.buttons), 2)

            resolved = action.resolve_button_action(action.buttons[1])
            cmd, use_shell = render_command(resolved, {"svc": "nginx"})
            self.assertFalse(use_shell)
            self.assertEqual(cmd, ["pkexec", "systemctl", "restart", "nginx"])

    def test_instant_action_with_buttons_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "config.yaml"
            cfg_file.write_text('app:\n  title: "Test"\n', encoding="utf-8")

            action_dir = root / "actions" / "bad"
            action_dir.mkdir(parents=True)
            (action_dir / "action.yaml").write_text(
                'title: "Bad"\n'
                'type: "instant"\n'
                'buttons:\n'
                '  - title: "Go"\n'
                '    command: "echo hi"\n',
                encoding="utf-8",
            )

            with self.assertRaises(ConfigError):
                load_config(cfg_file)

    def test_polkit_elevate_action_and_dashboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "config.yaml"
            cfg_file.write_text(
                'app:\n  title: "Test"\n'
                'dashboard:\n'
                '  - id: "ufw"\n'
                '    title: "UFW"\n'
                '    elevate: "polkit"\n'
                '    command: "/usr/sbin/ufw status"\n',
                encoding="utf-8",
            )
            action_dir = root / "actions" / "svc"
            action_dir.mkdir(parents=True)
            (action_dir / "action.yaml").write_text(
                'title: "Restart"\n'
                'elevate: "polkit"\n'
                'command: "systemctl restart {{ svc }}"\n'
                'arguments:\n'
                '  - name: "svc"\n'
                '    type: "choice"\n'
                '    choices: ["nginx", "ssh"]\n',
                encoding="utf-8",
            )

            cfg = load_config(cfg_file)
            self.assertEqual(cfg.dashboard[0].elevate, "polkit")
            self.assertFalse(cfg.dashboard[0].shell)
            dash_cmd, dash_shell = render_dashboard_command(cfg.dashboard[0])
            self.assertFalse(dash_shell)
            self.assertEqual(dash_cmd, ["pkexec", DEFAULT_POLKIT_HELPER, "/usr/sbin/ufw", "status"])

            act_cmd, act_shell = render_command(cfg.actions[0], {"svc": "nginx"})
            self.assertFalse(act_shell)
            self.assertEqual(act_cmd, ["pkexec", DEFAULT_POLKIT_HELPER, "systemctl", "restart", "nginx"])

    def test_polkit_rejects_shell_true_and_dashboard_pkexec(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "config.yaml"
            cfg_file.write_text(
                'app:\n  title: "Test"\n'
                'dashboard:\n'
                '  - title: "Bad"\n'
                '    elevate: true\n'
                '    command: "id"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_file)

            cfg_file.write_text('app:\n  title: "Test"\n', encoding="utf-8")
            action_dir = root / "actions" / "bad_shell"
            action_dir.mkdir(parents=True)
            (action_dir / "action.yaml").write_text(
                'title: "Bad Shell"\n'
                'elevate: "polkit"\n'
                'shell: true\n'
                'command: "echo hi"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_file)

    def test_separate_dashboard_file_and_app_ui_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            dash_file = root / "custom-dash.yaml"
            dash_file.write_text(
                'auto_refresh_sec: 30\n'
                'items:\n'
                '  - id: "vpn"\n'
                '    title: "VPN"\n'
                '    service: "openvpn.service"\n'
                '    timeout_sec: 2.5\n'
                '    click_action: "vpn-toggle"\n'
                '    show_service_name: false\n'
                '    ok_values: ["active", "reloading"]\n',
                encoding="utf-8",
            )
            cfg_file = root / "config.yaml"
            cfg_file.write_text(
                'app:\n'
                '  title: "Corp"\n'
                '  start_page: "network"\n'
                '  window:\n'
                '    width: 1100\n'
                '    height: 700\n'
                '  grid:\n'
                '    min_columns: 3\n'
                '    max_columns: 6\n'
                '  ui:\n'
                '    show_history: false\n'
                '    show_all_actions: false\n'
                '    show_search: true\n'
                '    show_layout_toggle: false\n'
                '    show_reload_button: false\n'
                'dashboard_file: "custom-dash.yaml"\n',
                encoding="utf-8",
            )

            cfg = load_config(cfg_file)
            self.assertEqual(cfg.start_page, "network")
            self.assertEqual(cfg.window.width, 1100)
            self.assertEqual(cfg.window.height, 700)
            self.assertEqual(cfg.grid.min_columns, 3)
            self.assertEqual(cfg.grid.max_columns, 6)
            self.assertFalse(cfg.ui.show_history)
            self.assertFalse(cfg.ui.show_all_actions)
            self.assertTrue(cfg.ui.show_search)
            self.assertFalse(cfg.ui.show_layout_toggle)
            self.assertFalse(cfg.ui.show_reload_button)
            self.assertEqual(cfg.dashboard_auto_refresh_sec, 30)
            self.assertEqual(len(cfg.dashboard), 1)
            item = cfg.dashboard[0]
            self.assertEqual(item.timeout_sec, 2.5)
            self.assertEqual(item.click_action, "vpn-toggle")
            self.assertFalse(item.show_service_name)
            self.assertEqual(item.ok_values, ["active", "reloading"])

    def test_invalid_dashboard_and_grid_values_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "config.yaml"
            cfg_file.write_text(
                'app:\n  grid:\n    min_columns: 4\n    max_columns: 2\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_file)

            cfg_file.write_text('app:\n  title: "Test"\n', encoding="utf-8")
            dash_file = root / "dashboard.yaml"
            dash_file.write_text(
                'auto_refresh_sec: -5\nitems: []\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_file)

            dash_file.write_text(
                'items:\n  - title: "Slow"\n    command: "echo hi"\n    timeout_sec: 0\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_file)


if __name__ == "__main__":
    unittest.main()
