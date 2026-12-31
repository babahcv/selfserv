"""Application entry point for SelfService."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio  # noqa: E402

from selfservice.config import ensure_default_config, load_config  # noqa: E402
from selfservice.ui.window import MainWindow  # noqa: E402


class SelfServiceApplication(Adw.Application):
    """Main libadwaita application."""

    def __init__(
        self,
        config_path: Path | None = None,
        actions_dir: Path | None = None,
    ) -> None:
        super().__init__(
            application_id="io.github.selfservice.App",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        self._config_path = config_path
        self._actions_dir = actions_dir

    def do_activate(self) -> None:
        win = self.props.active_window
        if win is None:
            cfg_path = self._config_path or ensure_default_config()
            config = load_config(cfg_path, actions_dir=self._actions_dir)
            win = MainWindow(self, config)
        win.present()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(prog="selfservice", description="Native GTK4 self-service runner")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.yaml")
    parser.add_argument("--actions-dir", type=Path, default=None, help="Path to actions directory")
    args, remaining = parser.parse_known_args(argv)

    app = SelfServiceApplication(config_path=args.config, actions_dir=args.actions_dir)
    return app.run([sys.argv[0], *remaining])


if __name__ == "__main__":
    raise SystemExit(main())
