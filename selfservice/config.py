"""Configuration loading, folder-based action discovery, and safe command rendering."""

from __future__ import annotations

import os
import re
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

VALID_ARG_TYPES = {
    "ascii_identifier",
    "text",
    "int",
    "bool",
    "choice",
    "file",
    "folder",
}
VALID_OUTPUT_MODES = {"dialog", "toast", "silent"}
VALID_LAYOUTS = {"grid", "list"}
VALID_TASK_TYPES = {"page", "instant"}
VALID_BUTTON_STYLES = {"default", "suggested", "destructive"}
VALID_PACKAGE_SOURCES = {"apt", "snap"}

_ASCII_ID_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_APT_PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
_SNAP_PACKAGE_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_SNAP_CHANNEL_RE = re.compile(r"^[a-zA-Z0-9._/-]+$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_AUTO_ICON_NAMES = ("icon.svg", "icon.png", "icon.jpg", "icon.jpeg")
DEFAULT_POLKIT_HELPER = "/usr/local/libexec/selfservice-helper"


class ConfigError(Exception):
    """Raised when configuration loading or validation fails."""


class ValidationError(Exception):
    """Raised when user-supplied argument values fail validation."""


@dataclass(slots=True)
class ArgumentSpec:
    """Definition of a single action argument."""

    name: str
    title: str
    type: str = "text"
    default: Any = None
    required: bool = True
    choices: list[str] = field(default_factory=list)
    regex: str | None = None
    min_val: int | None = None
    max_val: int | None = None
    description: str = ""


@dataclass(slots=True)
class ActionButtonSpec:
    """Definition of a runnable button inside a 'page' task."""

    id: str
    title: str
    command: str | list[str]
    url: str | None = None
    shell: bool = True
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    elevate: bool | str | None = None
    confirm: bool = False
    confirm_message: str = ""
    output: str = "dialog"
    style: str = "default"
    icon: str | None = None
    success_message: str = ""
    error_message: str = ""
    save_to_file: bool = False


@dataclass(slots=True)
class ActionSpec:
    """Definition of a runnable action."""

    id: str
    title: str
    command: str | list[str] = ""
    description: str = ""
    category: str = "general"
    icon: str = "utilities-terminal-symbolic"
    icon_path: Path | None = None
    action_dir: Path | None = None
    shell: bool = True
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    elevate: bool | str | None = None
    confirm: bool = False
    confirm_message: str = ""
    output: str = "dialog"
    arguments: list[ArgumentSpec] = field(default_factory=list)
    task_type: str = "instant"
    url: str | None = None
    buttons: list[ActionButtonSpec] = field(default_factory=list)
    success_message: str = ""
    error_message: str = ""
    save_to_file: bool = False

    def resolve_button_action(self, button: ActionButtonSpec) -> ActionSpec:
        """Build an ActionSpec for executing a specific button within this task."""
        return ActionSpec(
            id=f"{self.id}:{button.id}",
            title=f"{self.title} — {button.title}",
            command=button.command,
            description=self.description,
            category=self.category,
            icon=self.icon,
            icon_path=self.icon_path,
            action_dir=self.action_dir,
            shell=button.shell,
            cwd=button.cwd or self.cwd,
            env={**self.env, **button.env},
            elevate=button.elevate,
            confirm=button.confirm,
            confirm_message=button.confirm_message,
            output=button.output,
            arguments=self.arguments,
            task_type="instant",
            url=button.url,
            success_message=button.success_message or self.success_message,
            error_message=button.error_message or self.error_message,
            save_to_file=button.save_to_file or self.save_to_file,
        )


@dataclass(slots=True)
class CategorySpec:
    """Sidebar category grouping actions."""

    id: str
    title: str
    icon: str = "folder-symbolic"


@dataclass(slots=True)
class DashboardItemSpec:
    """Single status or metric item displayed on the Home dashboard."""

    id: str
    title: str
    command: str | list[str]
    icon: str = "utilities-system-monitor-symbolic"
    shell: bool = True
    service: str | None = None
    elevate: bool | str | None = None
    timeout_sec: float = 5.0
    click_action: str | None = None
    show_service_name: bool = True
    ok_values: list[str] | None = None


@dataclass(slots=True)
class PackageItemSpec:
    """Single curated apt or snap package displayed in the Packages (App Center) section."""

    id: str
    title: str
    description: str = ""
    icon: str = "package-x-generic-symbolic"
    category: str = "general"
    allow_remove: bool = True
    source: str = "apt"
    channel: str | None = None
    classic: bool = False


@dataclass(slots=True)
class WindowConfig:
    """Initial application window dimensions."""

    width: int = 960
    height: int = 640


@dataclass(slots=True)
class GridConfig:
    """Card grid column limits."""

    min_columns: int = 2
    max_columns: int = 5


@dataclass(slots=True)
class UIConfig:
    """Visibility flags for optional UI elements."""

    show_history: bool = True
    show_all_actions: bool = True
    show_packages: bool = True
    show_search: bool = True
    show_layout_toggle: bool = True
    show_reload_button: bool = True


@dataclass(slots=True)
class AppConfig:
    """Top-level application configuration."""

    title: str = "SelfService"
    layout: str = "grid"
    status_duration_sec: int = 3
    start_page: str | None = None
    window: WindowConfig = field(default_factory=WindowConfig)
    grid: GridConfig = field(default_factory=GridConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    categories: list[CategorySpec] = field(default_factory=list)
    actions: list[ActionSpec] = field(default_factory=list)
    dashboard: list[DashboardItemSpec] = field(default_factory=list)
    dashboard_auto_refresh_sec: int = 0
    packages: list[PackageItemSpec] = field(default_factory=list)
    source_path: Path | None = None
    actions_dir: Path | None = None
    dashboard_path: Path | None = None
    packages_path: Path | None = None


def get_default_config_dir() -> Path:
    """Return XDG-compliant configuration directory."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "selfservice"


def get_default_config_path() -> Path:
    """Return XDG-compliant default config.yaml path."""
    return get_default_config_dir() / "config.yaml"


def ensure_default_config() -> Path:
    """Ensure user config, dashboard config, and sample action folders exist."""
    config_dir = get_default_config_dir()
    config_path = config_dir / "config.yaml"
    dashboard_path = config_dir / "dashboard.yaml"
    packages_path = config_dir / "packages.yaml"
    actions_dir = config_dir / "actions"
    bundled_examples = Path(__file__).resolve().parent.parent / "examples"

    config_dir.mkdir(parents=True, exist_ok=True)
    if not config_path.exists():
        bundled_cfg = bundled_examples / "config.yaml"
        if bundled_cfg.exists():
            shutil.copy2(bundled_cfg, config_path)
        else:
            config_path.write_text(
                'app:\n  title: "SelfService"\n  layout: "grid"\n',
                encoding="utf-8",
            )

    if not dashboard_path.exists():
        bundled_dash = bundled_examples / "dashboard.yaml"
        if bundled_dash.exists():
            shutil.copy2(bundled_dash, dashboard_path)

    if not packages_path.exists():
        bundled_pkgs = bundled_examples / "packages.yaml"
        if bundled_pkgs.exists():
            shutil.copy2(bundled_pkgs, packages_path)

    if not actions_dir.exists():
        bundled_actions = bundled_examples / "actions"
        if bundled_actions.exists():
            shutil.copytree(bundled_actions, actions_dir)
        else:
            actions_dir.mkdir(parents=True, exist_ok=True)

    return config_path


def _parse_argument(raw: dict[str, Any]) -> ArgumentSpec:
    if not isinstance(raw, dict) or not raw.get("name"):
        raise ConfigError("Each argument must be a mapping with a non-empty 'name'.")

    arg_type = str(raw.get("type", "text"))
    if arg_type not in VALID_ARG_TYPES:
        raise ConfigError(f"Unsupported argument type '{arg_type}' for '{raw['name']}'.")

    choices = [str(c) for c in raw.get("choices", [])]
    if arg_type == "choice" and not choices:
        raise ConfigError(f"Argument '{raw['name']}' has type 'choice' but no 'choices'.")

    return ArgumentSpec(
        name=str(raw["name"]),
        title=str(raw.get("title") or raw["name"]),
        type=arg_type,
        default=raw.get("default"),
        required=bool(raw.get("required", True)),
        choices=choices,
        regex=raw.get("regex"),
        min_val=raw.get("min"),
        max_val=raw.get("max"),
        description=str(raw.get("description", "")),
    )


def _resolve_icon(raw_icon: Any, action_dir: Path | None) -> tuple[str, Path | None]:
    if raw_icon:
        icon_str = str(raw_icon)
        if action_dir is not None:
            candidate = (action_dir / icon_str).resolve()
            if candidate.is_file():
                return str(candidate), candidate
        return icon_str, None

    if action_dir is not None:
        for filename in _AUTO_ICON_NAMES:
            candidate = action_dir / filename
            if candidate.is_file():
                return str(candidate), candidate

    return "utilities-terminal-symbolic", None


def _resolve_script_command(script_name: str, action_dir: Path) -> list[str]:
    script_path = (action_dir / script_name).resolve()
    if not script_path.is_file():
        raise ConfigError(f"Script '{script_name}' not found in '{action_dir}'.")

    if script_path.suffix == ".py":
        return ["python3", str(script_path)]
    if os.access(script_path, os.X_OK):
        return [str(script_path)]
    return ["sh", str(script_path)]


def _parse_command_source(
    raw: dict[str, Any],
    owner_label: str,
    action_dir: Path | None,
    *,
    required: bool,
) -> tuple[str | list[str], bool, str | None, str]:
    """Parse 'command', 'script', or 'url' into (command, default_shell, url, default_output)."""
    command = raw.get("command")
    script = raw.get("script")
    url = raw.get("url")

    if url and not command and not script:
        url_str = str(url).strip()
        if not url_str:
            raise ConfigError(f"{owner_label} 'url' must not be empty.")
        return ["xdg-open", url_str], False, url_str, "toast"

    if script and not command:
        if action_dir is None:
            raise ConfigError(f"{owner_label} uses 'script' without an action directory.")
        return _resolve_script_command(str(script), action_dir), False, None, "dialog"

    if isinstance(command, list):
        return [str(part) for part in command], False, None, "dialog"

    if isinstance(command, str):
        return command, True, None, "dialog"

    if command is not None:
        raise ConfigError(f"{owner_label} command must be a string or list of strings.")

    if required:
        raise ConfigError(f"{owner_label} must define 'command', 'script', or 'url'.")

    return "", False, None, "dialog"


def _parse_elevate(raw_value: Any, *, allow_pkexec: bool, context: str) -> str | None:
    if raw_value is None or raw_value is False:
        return None
    if raw_value is True:
        mode = "pkexec"
    elif isinstance(raw_value, str):
        normalized = raw_value.strip().lower()
        if normalized in ("", "false", "none"):
            return None
        if normalized in ("true", "pkexec"):
            mode = "pkexec"
        elif normalized == "polkit":
            mode = "polkit"
        else:
            raise ConfigError(
                f"{context} has invalid 'elevate' value '{raw_value}'. Expected false, true, 'pkexec', or 'polkit'."
            )
    else:
        raise ConfigError(f"{context} 'elevate' must be a boolean or 'pkexec'/'polkit'.")

    if mode == "pkexec" and not allow_pkexec:
        raise ConfigError(
            f"{context} cannot use 'elevate: true/pkexec' (would prompt on startup); use 'elevate: polkit'."
        )
    return mode


def _resolve_shell_for_elevate(
    raw: dict[str, Any],
    default_shell: bool,
    elevate: str | None,
    context: str,
) -> bool:
    if elevate == "polkit":
        if "shell" in raw and bool(raw["shell"]):
            raise ConfigError(f"{context} cannot use 'shell: true' together with 'elevate: polkit'.")
        return False
    return bool(raw.get("shell", default_shell))


def _normalize_elevate_runtime(elevate: bool | str | None) -> str | None:
    if elevate is None or elevate is False:
        return None
    if elevate is True:
        return "pkexec"
    return str(elevate)


def _parse_button(
    raw: dict[str, Any],
    index: int,
    parent_title: str,
    action_dir: Path | None,
    parent_defaults: dict[str, Any],
) -> ActionButtonSpec:
    if not isinstance(raw, dict):
        raise ConfigError(f"Action '{parent_title}' button #{index} must be a mapping.")

    btn_title = raw.get("title")
    if not btn_title:
        raise ConfigError(f"Action '{parent_title}' button #{index} must define 'title'.")

    btn_label = f"Button '{btn_title}' in action '{parent_title}'"
    parsed_command, default_shell, url_str, default_output = _parse_command_source(
        raw, btn_label, action_dir, required=True
    )

    output = str(raw.get("output", default_output))
    if output not in VALID_OUTPUT_MODES:
        raise ConfigError(f"{btn_label} has invalid output mode '{output}'.")

    style = str(raw.get("style", "default"))
    if style not in VALID_BUTTON_STYLES:
        raise ConfigError(f"{btn_label} has invalid style '{style}'.")

    env_raw = raw.get("env") or {}
    env = {str(k): str(v) for k, v in env_raw.items()}

    elevate = (
        _parse_elevate(raw["elevate"], allow_pkexec=True, context=btn_label)
        if "elevate" in raw
        else parent_defaults["elevate"]
    )
    use_shell = _resolve_shell_for_elevate(raw, default_shell, elevate, btn_label)

    return ActionButtonSpec(
        id=str(raw.get("id") or f"btn_{index}"),
        title=str(btn_title),
        command=parsed_command,
        url=url_str,
        shell=use_shell,
        cwd=str(raw["cwd"]) if raw.get("cwd") else None,
        env=env,
        elevate=elevate,
        confirm=bool(raw.get("confirm", False)),
        confirm_message=str(raw.get("confirm_message", "")),
        output=output,
        style=style,
        icon=str(raw["icon"]) if raw.get("icon") else None,
        success_message=str(raw.get("success_message", "")),
        error_message=str(raw.get("error_message", "")),
        save_to_file=bool(raw.get("save_to_file", False)),
    )


def _parse_action(
    raw: dict[str, Any],
    fallback_id: str,
    action_dir: Path | None = None,
) -> ActionSpec:
    if not isinstance(raw, dict):
        raise ConfigError(f"Action '{fallback_id}' must be a mapping.")

    title = raw.get("title")
    if not title:
        raise ConfigError(f"Action '{fallback_id}' must define 'title'.")

    action_id = str(raw.get("id") or fallback_id)
    arguments = [_parse_argument(a) for a in raw.get("arguments", [])]
    raw_buttons = raw.get("buttons") or []
    if not isinstance(raw_buttons, list):
        raise ConfigError(f"Action '{title}' 'buttons' must be a list.")

    action_label = f"Action '{title}'"
    parent_elevate = _parse_elevate(raw.get("elevate"), allow_pkexec=True, context=action_label)
    parent_defaults = {"elevate": parent_elevate}
    buttons = [
        _parse_button(btn_raw, idx, str(title), action_dir, parent_defaults)
        for idx, btn_raw in enumerate(raw_buttons)
    ]

    parsed_command, default_shell, url_str, default_output = _parse_command_source(
        raw,
        action_label,
        action_dir,
        required=not buttons,
    )

    raw_type = raw.get("type")
    if raw_type is not None:
        task_type = str(raw_type)
        if task_type not in VALID_TASK_TYPES:
            raise ConfigError(f"Action '{title}' has invalid type '{task_type}'.")
        if task_type == "instant" and buttons:
            raise ConfigError(f"Instant action '{title}' cannot define 'buttons'.")
    else:
        task_type = "page" if (arguments or buttons) else "instant"

    output = str(raw.get("output", default_output))
    if output not in VALID_OUTPUT_MODES:
        raise ConfigError(f"Action '{title}' has invalid output mode '{output}'.")

    env_raw = raw.get("env") or {}
    env = {str(k): str(v) for k, v in env_raw.items()}
    if action_dir is not None:
        env.setdefault("SELFSERVICE_ACTION_DIR", str(action_dir))

    icon_name, icon_path = _resolve_icon(raw.get("icon"), action_dir)
    if url_str and not raw.get("icon") and icon_path is None:
        icon_name = "web-browser-symbolic"
    cwd = str(raw["cwd"]) if raw.get("cwd") else (str(action_dir) if action_dir else None)

    use_shell = _resolve_shell_for_elevate(raw, default_shell, parent_elevate, action_label)

    return ActionSpec(
        id=action_id,
        title=str(title),
        command=parsed_command,
        description=str(raw.get("description", "")),
        category=str(raw.get("category", "general")),
        icon=icon_name,
        icon_path=icon_path,
        action_dir=action_dir,
        shell=use_shell,
        cwd=cwd,
        env=env,
        elevate=parent_elevate,
        confirm=bool(raw.get("confirm", False)),
        confirm_message=str(raw.get("confirm_message", "")),
        output=output,
        arguments=arguments,
        task_type=task_type,
        url=url_str,
        buttons=buttons,
        success_message=str(raw.get("success_message", "")),
        error_message=str(raw.get("error_message", "")),
        save_to_file=bool(raw.get("save_to_file", False)),
    )


def _discover_folder_actions(actions_dir: Path) -> list[ActionSpec]:
    if not actions_dir.exists():
        return []
    if not actions_dir.is_dir():
        raise ConfigError(f"Actions path is not a directory: {actions_dir}")

    discovered: list[ActionSpec] = []
    for entry in sorted(actions_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue

        manifest = entry / "action.yaml"
        if not manifest.exists():
            manifest = entry / "action.yml"
        if not manifest.exists():
            continue

        try:
            raw = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"Failed to parse {manifest}: {exc}") from exc

        discovered.append(_parse_action(raw, fallback_id=entry.name, action_dir=entry))

    return discovered


def _parse_dashboard_item(raw: dict[str, Any], index: int) -> DashboardItemSpec:
    if not isinstance(raw, dict):
        raise ConfigError(f"Dashboard item #{index} must be a mapping.")

    title = raw.get("title")
    if not title:
        raise ConfigError(f"Dashboard item #{index} must define 'title'.")

    service = raw.get("service")
    command = raw.get("command")
    if service and not command:
        service_name = str(service).strip()
        if not service_name:
            raise ConfigError(f"Dashboard item '{title}' 'service' must not be empty.")
        parsed_cmd: str | list[str] = ["systemctl", "is-active", service_name]
        default_shell = False
        default_icon = "system-run-symbolic"
    elif isinstance(command, list):
        parsed_cmd = [str(part) for part in command]
        default_shell = False
        default_icon = "utilities-system-monitor-symbolic"
        service_name = None
    elif isinstance(command, str):
        parsed_cmd = command
        default_shell = True
        default_icon = "utilities-system-monitor-symbolic"
        service_name = None
    else:
        raise ConfigError(f"Dashboard item '{title}' must define 'command' or 'service'.")

    item_label = f"Dashboard item '{title}'"
    elevate = _parse_elevate(raw.get("elevate"), allow_pkexec=False, context=item_label)
    use_shell = _resolve_shell_for_elevate(raw, default_shell, elevate, item_label)

    raw_timeout = raw.get("timeout_sec", 5.0)
    if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)) or raw_timeout <= 0:
        raise ConfigError(f"{item_label} 'timeout_sec' must be a positive number.")

    raw_click_action = raw.get("click_action")
    click_action = str(raw_click_action).strip() if raw_click_action is not None else None
    if click_action == "":
        click_action = None

    raw_ok_values = raw.get("ok_values")
    if raw_ok_values is None:
        ok_values = None
    elif isinstance(raw_ok_values, list):
        ok_values = [str(v) for v in raw_ok_values]
    else:
        raise ConfigError(f"{item_label} 'ok_values' must be a list of strings.")

    return DashboardItemSpec(
        id=str(raw.get("id") or f"metric_{index}"),
        title=str(title),
        command=parsed_cmd,
        icon=str(raw.get("icon") or default_icon),
        shell=use_shell,
        service=service_name,
        elevate=elevate,
        timeout_sec=float(raw_timeout),
        click_action=click_action,
        show_service_name=bool(raw.get("show_service_name", True)),
        ok_values=ok_values,
    )


def _parse_dashboard_data(raw_dashboard: Any, source_label: str) -> tuple[list[DashboardItemSpec], int]:
    if raw_dashboard is None:
        return [], 0
    if isinstance(raw_dashboard, list):
        items = [_parse_dashboard_item(item_raw, idx) for idx, item_raw in enumerate(raw_dashboard)]
        return items, 0
    if not isinstance(raw_dashboard, dict):
        raise ConfigError(f"{source_label} must be a YAML mapping or list.")

    raw_refresh = raw_dashboard.get("auto_refresh_sec", 0)
    if isinstance(raw_refresh, bool) or not isinstance(raw_refresh, int) or raw_refresh < 0:
        raise ConfigError(f"{source_label} 'auto_refresh_sec' must be a non-negative integer.")

    raw_items = raw_dashboard.get("items") or []
    if not isinstance(raw_items, list):
        raise ConfigError(f"{source_label} 'items' must be a list.")

    items = [_parse_dashboard_item(item_raw, idx) for idx, item_raw in enumerate(raw_items)]
    return items, raw_refresh


def _load_dashboard_config(
    config_data: dict[str, Any],
    config_path: Path,
    dashboard_path: Path | str | None,
) -> tuple[list[DashboardItemSpec], int, Path | None]:
    explicit_path: Path | None = None
    if dashboard_path is not None:
        explicit_path = Path(dashboard_path)
    elif config_data.get("dashboard_file"):
        raw_file = Path(str(config_data["dashboard_file"]))
        explicit_path = raw_file if raw_file.is_absolute() else (config_path.parent / raw_file)

    if explicit_path is not None:
        if not explicit_path.exists():
            raise ConfigError(f"Dashboard config file not found: {explicit_path}")
        try:
            raw_dashboard = yaml.safe_load(explicit_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"Failed to parse {explicit_path}: {exc}") from exc
        items, auto_refresh = _parse_dashboard_data(raw_dashboard, str(explicit_path))
        return items, auto_refresh, explicit_path

    sibling_path = config_path.parent / "dashboard.yaml"
    if sibling_path.exists():
        try:
            raw_dashboard = yaml.safe_load(sibling_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"Failed to parse {sibling_path}: {exc}") from exc
        items, auto_refresh = _parse_dashboard_data(raw_dashboard, str(sibling_path))
        return items, auto_refresh, sibling_path

    if "dashboard" in config_data and config_data["dashboard"] is not None:
        items, auto_refresh = _parse_dashboard_data(config_data["dashboard"], "config.yaml 'dashboard'")
        return items, auto_refresh, None

    return [], 0, None


def _parse_package_item(raw: Any, index: int) -> PackageItemSpec:
    if not isinstance(raw, dict):
        raise ConfigError(f"Package item #{index + 1} must be a mapping.")

    raw_id = raw.get("id")
    if not raw_id or not isinstance(raw_id, str):
        raise ConfigError(f"Package item #{index + 1} must define a non-empty string 'id'.")

    raw_source = raw.get("source", "apt")
    if not isinstance(raw_source, str) or raw_source.strip().lower() not in VALID_PACKAGE_SOURCES:
        raise ConfigError(
            f"Package item #{index + 1} has invalid 'source' value '{raw_source}'. "
            f"Expected one of: {', '.join(sorted(VALID_PACKAGE_SOURCES))}."
        )
    source = raw_source.strip().lower()

    pkg_id = raw_id.strip()
    if source == "apt":
        if "/" in pkg_id or pkg_id.endswith(".deb") or not _APT_PACKAGE_NAME_RE.match(pkg_id):
            raise ConfigError(
                f"Package item #{index + 1} has invalid apt package name '{raw_id}'. "
                "Only repository package names (e.g. 'vlc', 'htop') are allowed."
            )
    else:
        if "/" in pkg_id or pkg_id.endswith(".snap") or not _SNAP_PACKAGE_NAME_RE.match(pkg_id):
            raise ConfigError(
                f"Package item #{index + 1} has invalid snap package name '{raw_id}'. "
                "Only Snap Store package names (e.g. 'code', 'slack', 'kubectl') are allowed."
            )

    raw_channel = raw.get("channel")
    channel: str | None = None
    if raw_channel is not None:
        if source != "snap":
            raise ConfigError(
                f"Package item #{index + 1} ('{pkg_id}') cannot specify 'channel' for source '{source}'."
            )
        if not isinstance(raw_channel, str) or not raw_channel.strip() or not _SNAP_CHANNEL_RE.match(raw_channel.strip()):
            raise ConfigError(
                f"Package item #{index + 1} ('{pkg_id}') has invalid snap channel '{raw_channel}'."
            )
        channel = raw_channel.strip()

    raw_classic = raw.get("classic", False)
    if not isinstance(raw_classic, bool):
        raise ConfigError(f"Package item #{index + 1} ('{pkg_id}') 'classic' must be a boolean.")
    if raw_classic and source != "snap":
        raise ConfigError(
            f"Package item #{index + 1} ('{pkg_id}') cannot specify 'classic: true' for source '{source}'."
        )

    title = str(raw.get("title") or pkg_id).strip()
    if not title:
        title = pkg_id

    return PackageItemSpec(
        id=pkg_id,
        title=title,
        description=str(raw.get("description", "")),
        icon=str(raw.get("icon", "package-x-generic-symbolic")),
        category=str(raw.get("category", "general")),
        allow_remove=bool(raw.get("allow_remove", True)),
        source=source,
        channel=channel,
        classic=raw_classic,
    )


def _parse_packages_data(raw_packages: Any, source_label: str) -> list[PackageItemSpec]:
    if raw_packages is None:
        return []
    if isinstance(raw_packages, list):
        raw_items = raw_packages
    elif isinstance(raw_packages, dict):
        raw_items = raw_packages.get("items") or []
        if not isinstance(raw_items, list):
            raise ConfigError(f"{source_label} 'items' must be a list.")
    else:
        raise ConfigError(f"{source_label} must be a YAML mapping or list.")

    items: list[PackageItemSpec] = []
    seen_ids: set[str] = set()
    for idx, item_raw in enumerate(raw_items):
        item = _parse_package_item(item_raw, idx)
        if item.id in seen_ids:
            raise ConfigError(f"Duplicate package id '{item.id}' in {source_label}.")
        seen_ids.add(item.id)
        items.append(item)
    return items


def _load_packages_config(
    config_data: dict[str, Any],
    config_path: Path,
    packages_path: Path | str | None,
) -> tuple[list[PackageItemSpec], Path | None]:
    explicit_path: Path | None = None
    if packages_path is not None:
        explicit_path = Path(packages_path)
    elif config_data.get("packages_file"):
        raw_file = Path(str(config_data["packages_file"]))
        explicit_path = raw_file if raw_file.is_absolute() else (config_path.parent / raw_file)

    if explicit_path is not None:
        if not explicit_path.exists():
            raise ConfigError(f"Packages config file not found: {explicit_path}")
        try:
            raw_packages = yaml.safe_load(explicit_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"Failed to parse {explicit_path}: {exc}") from exc
        return _parse_packages_data(raw_packages, str(explicit_path)), explicit_path

    sibling_path = config_path.parent / "packages.yaml"
    if sibling_path.exists():
        try:
            raw_packages = yaml.safe_load(sibling_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"Failed to parse {sibling_path}: {exc}") from exc
        return _parse_packages_data(raw_packages, str(sibling_path)), sibling_path

    if "packages" in config_data and config_data["packages"] is not None:
        return _parse_packages_data(config_data["packages"], "config.yaml 'packages'"), None

    return [], None


def _parse_positive_int(raw: Any, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ConfigError(f"'{label}' must be a positive integer.")
    return raw


def load_config(
    path: Path | str | None = None,
    actions_dir: Path | str | None = None,
    dashboard_path: Path | str | None = None,
    packages_path: Path | str | None = None,
) -> AppConfig:
    """Load SelfService configuration, dashboard config, and discover per-folder actions."""
    config_path = Path(path) if path is not None else get_default_config_path()
    if not config_path.exists():
        raise ConfigError(f"Config file not found: {config_path}")

    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse YAML: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError("Root of config.yaml must be a YAML mapping.")

    app_section = data.get("app") or {}
    layout = str(app_section.get("layout", "grid"))
    if layout not in VALID_LAYOUTS:
        layout = "grid"

    raw_duration = app_section.get("status_duration_sec", 3)
    if isinstance(raw_duration, bool) or not isinstance(raw_duration, int) or raw_duration < 0:
        raise ConfigError("'app.status_duration_sec' must be a non-negative integer.")

    raw_start_page = app_section.get("start_page")
    start_page = str(raw_start_page).strip() if raw_start_page is not None else None
    if start_page == "":
        start_page = None

    window_raw = app_section.get("window") or {}
    if not isinstance(window_raw, dict):
        raise ConfigError("'app.window' must be a mapping.")
    window_cfg = WindowConfig(
        width=_parse_positive_int(window_raw.get("width", 960), "app.window.width"),
        height=_parse_positive_int(window_raw.get("height", 640), "app.window.height"),
    )

    grid_raw = app_section.get("grid") or {}
    if not isinstance(grid_raw, dict):
        raise ConfigError("'app.grid' must be a mapping.")
    min_cols = _parse_positive_int(grid_raw.get("min_columns", 2), "app.grid.min_columns")
    max_cols = _parse_positive_int(grid_raw.get("max_columns", 5), "app.grid.max_columns")
    if max_cols < min_cols:
        raise ConfigError("'app.grid.max_columns' must be greater than or equal to 'app.grid.min_columns'.")
    grid_cfg = GridConfig(min_columns=min_cols, max_columns=max_cols)

    ui_raw = app_section.get("ui") or {}
    if not isinstance(ui_raw, dict):
        raise ConfigError("'app.ui' must be a mapping.")
    ui_cfg = UIConfig(
        show_history=bool(ui_raw.get("show_history", True)),
        show_all_actions=bool(ui_raw.get("show_all_actions", True)),
        show_packages=bool(ui_raw.get("show_packages", True)),
        show_search=bool(ui_raw.get("show_search", True)),
        show_layout_toggle=bool(ui_raw.get("show_layout_toggle", True)),
        show_reload_button=bool(ui_raw.get("show_reload_button", True)),
    )

    if actions_dir is not None:
        resolved_actions_dir = Path(actions_dir)
    elif data.get("actions_dir"):
        raw_dir = Path(str(data["actions_dir"]))
        resolved_actions_dir = raw_dir if raw_dir.is_absolute() else (config_path.parent / raw_dir)
    else:
        resolved_actions_dir = config_path.parent / "actions"

    categories = [
        CategorySpec(
            id=str(c["id"]),
            title=str(c.get("title") or c["id"]),
            icon=str(c.get("icon", "folder-symbolic")),
        )
        for c in (data.get("categories") or [])
        if isinstance(c, dict) and c.get("id")
    ]

    actions = _discover_folder_actions(resolved_actions_dir)
    # Also allow inline actions in config.yaml if present
    for i, raw_action in enumerate(data.get("actions") or []):
        actions.append(_parse_action(raw_action, fallback_id=f"action_{i}"))

    known_cat_ids = {c.id for c in categories}
    for action in actions:
        if action.category not in known_cat_ids:
            categories.append(CategorySpec(id=action.category, title=action.category.title()))
            known_cat_ids.add(action.category)

    dashboard, dashboard_auto_refresh_sec, resolved_dashboard_path = _load_dashboard_config(
        data, config_path, dashboard_path
    )
    packages, resolved_packages_path = _load_packages_config(
        data, config_path, packages_path
    )

    return AppConfig(
        title=str(app_section.get("title", "SelfService")),
        layout=layout,
        status_duration_sec=raw_duration,
        start_page=start_page,
        window=window_cfg,
        grid=grid_cfg,
        ui=ui_cfg,
        categories=categories,
        actions=actions,
        dashboard=dashboard,
        dashboard_auto_refresh_sec=dashboard_auto_refresh_sec,
        packages=packages,
        source_path=config_path,
        actions_dir=resolved_actions_dir,
        dashboard_path=resolved_dashboard_path,
        packages_path=resolved_packages_path,
    )


def validate_argument(arg: ArgumentSpec, value: Any) -> str:
    """Validate and normalize a single argument value to string."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if arg.required:
            raise ValidationError(f"Поле «{arg.title}» є обов'язковим.")
        return ""

    if arg.type == "bool":
        if isinstance(value, bool):
            return "true" if value else "false"
        text_val = str(value).strip().lower()
        if text_val in {"true", "1", "yes", "on"}:
            return "true"
        if text_val in {"false", "0", "no", "off"}:
            return "false"
        raise ValidationError(f"Поле «{arg.title}» має бути логічним значенням.")

    if arg.type == "int":
        try:
            num = int(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"Поле «{arg.title}» має бути цілим числом.") from exc
        if arg.min_val is not None and num < arg.min_val:
            raise ValidationError(f"Значення «{arg.title}» не може бути меншим за {arg.min_val}.")
        if arg.max_val is not None and num > arg.max_val:
            raise ValidationError(f"Значення «{arg.title}» не може бути більшим за {arg.max_val}.")
        return str(num)

    str_val = str(value)

    if arg.type == "ascii_identifier" and not _ASCII_ID_RE.match(str_val):
        raise ValidationError(
            f"Поле «{arg.title}» може містити лише латинські літери, цифри, крапку, дефіс або '_'."
        )

    if arg.type == "choice" and str_val not in arg.choices:
        raise ValidationError(f"Неприпустиме значення для «{arg.title}».")

    if arg.regex and not re.match(arg.regex, str_val):
        raise ValidationError(f"Поле «{arg.title}» не відповідає очікуваному формату.")

    return str_val


def render_command(action: ActionSpec, raw_values: dict[str, Any]) -> tuple[str | list[str], bool]:
    """Validate arguments and build a safe command (or argv list) ready for subprocess."""
    validated: dict[str, str] = {}
    for arg in action.arguments:
        validated[arg.name] = validate_argument(arg, raw_values.get(arg.name, arg.default))

    def _replace(template: str, quote_for_shell: bool) -> str:
        def _sub(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in validated:
                raise ValidationError(f"Невідомий параметр шаблону: {key}")
            val = validated[key]
            return shlex.quote(val) if quote_for_shell else val

        return _PLACEHOLDER_RE.sub(_sub, template)

    elevate_mode = _normalize_elevate_runtime(action.elevate)

    if isinstance(action.command, list):
        argv = [_replace(part, quote_for_shell=False) for part in action.command]
        if elevate_mode == "polkit":
            return ["pkexec", DEFAULT_POLKIT_HELPER, *argv], False
        if elevate_mode == "pkexec":
            return ["pkexec", *argv], False
        return argv, False

    rendered = _replace(action.command, quote_for_shell=action.shell)
    if elevate_mode == "polkit":
        if action.shell:
            raise ValidationError("Режим 'elevate: polkit' не підтримує 'shell: true'.")
        return ["pkexec", DEFAULT_POLKIT_HELPER, *shlex.split(rendered)], False
    if elevate_mode == "pkexec":
        if action.shell:
            return ["pkexec", "sh", "-c", rendered], False
        return ["pkexec", *shlex.split(rendered)], False

    if not action.shell:
        return shlex.split(rendered), False

    return rendered, True


def render_dashboard_command(item: DashboardItemSpec) -> tuple[str | list[str], bool]:
    """Build a safe command (or argv list) for a dashboard probe."""
    elevate_mode = _normalize_elevate_runtime(item.elevate)
    if isinstance(item.command, list):
        argv = [str(part) for part in item.command]
        if elevate_mode == "polkit":
            return ["pkexec", DEFAULT_POLKIT_HELPER, *argv], False
        return argv, False

    if elevate_mode == "polkit":
        if item.shell:
            raise ValidationError("Режим 'elevate: polkit' на дашборді не підтримує 'shell: true'.")
        return ["pkexec", DEFAULT_POLKIT_HELPER, *shlex.split(item.command)], False

    if not item.shell:
        return shlex.split(item.command), False

    return item.command, True
