"""PackageKit D-Bus backend wrapper and sequential transaction queue manager."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Protocol

if TYPE_CHECKING:
    from selfservice.config import PackageItemSpec


class PackageState(str, Enum):
    """Lifecycle states for a curated apt package item."""

    UNKNOWN = "unknown"
    AVAILABLE = "available"
    INSTALLED = "installed"
    NOT_FOUND = "not_found"
    QUEUED = "queued"
    WAITING_LOCK = "waiting_lock"
    RUNNING = "running"
    ERROR = "error"


@dataclass(slots=True)
class PackageStatus:
    """Live status snapshot of a single package in the App Center view."""

    apt_name: str
    state: PackageState = PackageState.UNKNOWN
    installed_pk_id: str | None = None
    available_pk_id: str | None = None
    installed_version: str = ""
    available_version: str = ""
    has_update: bool = False
    progress_percent: int = -1
    status_message: str = ""
    error_message: str = ""
    pending_action: str | None = None  # "install" | "update" | "remove" | None


@dataclass(slots=True)
class ResolvedPackage:
    """Result of resolving an apt package name through PackageKit."""

    apt_name: str
    installed_pk_id: str | None = None
    available_pk_id: str | None = None
    installed_version: str = ""
    available_version: str = ""


@dataclass(slots=True)
class PackageDetails:
    """Extended metadata fetched from the PackageKit/APT cache (no root needed)."""

    summary: str = ""
    description: str = ""
    size_bytes: int = 0
    download_size_bytes: int = 0
    license: str = ""
    url: str = ""
    group: str = ""


def format_bytes(size: int) -> str:
    """Format a byte count into a human-readable size string."""
    if size <= 0:
        return ""
    value = float(size)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024.0 or unit == "ГБ":
            return f"{value:.0f} {unit}" if unit in ("Б", "КБ") else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} Б"


@dataclass(slots=True)
class QueueJob:
    """Single queued package operation."""

    kind: str  # "install" | "remove" | "refresh"
    apt_name: str = ""


_STATUS_MAP: dict[str, tuple[PackageState, str]] = {
    "WAIT": (PackageState.RUNNING, "Підготовка транзакції…"),
    "WAITING_FOR_LOCK": (
        PackageState.WAITING_LOCK,
        "Менеджер пакетів зайнятий (наприклад, працює фонове оновлення системи). Очікування завершення…",
    ),
    "WAITING_FOR_AUTH": (PackageState.RUNNING, "Очікування підтвердження пароля…"),
    "SETUP": (PackageState.RUNNING, "Підготовка…"),
    "QUERY": (PackageState.RUNNING, "Запит інформації…"),
    "REFRESH_CACHE": (PackageState.RUNNING, "Оновлення списку пакетів…"),
    "LOADING_CACHE": (PackageState.RUNNING, "Завантаження кешу…"),
    "DEP_RESOLVE": (PackageState.RUNNING, "Перевірка залежностей…"),
    "DOWNLOAD": (PackageState.RUNNING, "Завантаження пакета…"),
    "INSTALL": (PackageState.RUNNING, "Встановлення…"),
    "REMOVE": (PackageState.RUNNING, "Видалення…"),
    "CLEANUP": (PackageState.RUNNING, "Завершення…"),
    "COMMIT": (PackageState.RUNNING, "Застосування змін…"),
    "FINISHED": (PackageState.RUNNING, "Готово"),
}

_STATUS_LOG_MAP: dict[str, str] = {
    "WAITING_FOR_LOCK": "Waiting for cache lock: dpkg/apt is held by another process...",
    "WAITING_FOR_AUTH": "Waiting for authentication...",
    "REFRESH_CACHE": "Updating repository metadata...",
    "LOADING_CACHE": "Reading package lists...",
    "DEP_RESOLVE": "Building dependency tree...",
    "DOWNLOAD": "Fetching packages...",
    "INSTALL": "Processing package installation...",
    "REMOVE": "Processing package removal...",
    "CLEANUP": "Cleaning up...",
    "COMMIT": "Applying changes...",
}

_PKG_INFO_LOG_VERB: dict[str, str] = {
    "DOWNLOADING": "Get",
    "PREPARING": "Preparing to unpack",
    "DECOMPRESSING": "Unpacking",
    "INSTALLING": "Setting up",
    "REINSTALLING": "Reinstalling",
    "UPDATING": "Updating",
    "REMOVING": "Removing",
    "OBSOLETING": "Removing obsolete",
    "CLEANUP": "Cleaning up",
}


def format_pk_package_log(info_name: str, pk_id: str) -> str | None:
    """Format a PackageKit package event like an apt/dpkg terminal line."""
    info = (info_name or "").strip().upper()
    verb = _PKG_INFO_LOG_VERB.get(info)
    if not verb or not pk_id:
        return None
    parts = pk_id.split(";")
    name = parts[0] if parts else pk_id
    version = parts[1] if len(parts) > 1 else ""
    arch = parts[2] if len(parts) > 2 else ""
    meta = f" ({version})" if version else ""
    arch_txt = f" [{arch}]" if arch else ""
    return f"{verb} {name}{meta}{arch_txt}..."


def map_pk_status(status_name: str) -> tuple[PackageState, str]:
    """Map a PackageKit status enum name to (PackageState, Ukrainian label)."""
    normalized = (status_name or "").strip().upper()
    return _STATUS_MAP.get(normalized, (PackageState.RUNNING, "Виконання…"))


def map_pk_error(error_name: str | None, raw_message: str) -> tuple[str, bool]:
    """Map a PackageKit error enum name and raw message to (user_message, is_cancelled)."""
    code = (error_name or "").strip().upper()
    msg_lower = (raw_message or "").lower()

    if code in ("TRANSACTION_CANCELLED", "CANCELLED") or "cancelled" in msg_lower or "canceled" in msg_lower:
        return "Операцію скасовано.", True
    if code == "NOT_AUTHORIZED" or "not authorized" in msg_lower or "authentication" in msg_lower:
        return "Авторизацію скасовано або недостатньо прав.", True
    if code == "LOCK_REQUIRED" or "could not get lock" in msg_lower or "lock" in msg_lower:
        return "Менеджер пакетів зараз заблокований іншим процесом. Спробуйте трохи пізніше.", False
    if code == "NO_NETWORK" or "network" in msg_lower:
        return "Немає підключення до мережі.", False
    if code == "PACKAGE_NOT_FOUND" or "not found" in msg_lower:
        return "Пакет не знайдено в репозиторіях. Спробуйте оновити список пакетів.", False
    if raw_message:
        return raw_message, False
    return "Невідома помилка менеджера пакетів.", False


ProgressCallback = Callable[[PackageState, int, str], None]
LogCallback = Callable[[str], None]
ResolveDoneCallback = Callable[[dict[str, ResolvedPackage], str | None], None]
ActionDoneCallback = Callable[[bool, str, bool], None]  # (ok, message, cancelled)


DetailsDoneCallback = Callable[[PackageDetails | None], None]


class PackageBackend(Protocol):
    """Abstract interface over PackageKit operations (enables unit testing)."""

    def is_available(self) -> tuple[bool, str]: ...

    def resolve_packages(
        self,
        names: list[str],
        on_done: ResolveDoneCallback,
    ) -> None: ...

    def get_details(
        self,
        pk_id: str,
        on_done: DetailsDoneCallback,
    ) -> None: ...

    def refresh_cache(
        self,
        force: bool,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None: ...

    def install_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None: ...

    def update_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None: ...

    def remove_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None: ...

    def cancel_current(self) -> None: ...


def _pk_bitfield(*enum_values: Any) -> int:
    value = 0
    for item in enum_values:
        value |= 1 << int(item)
    return value


def is_version_newer(candidate: str, current: str) -> bool:
    """Return True iff Debian/Ubuntu version `candidate` is strictly newer than `current`."""
    if not candidate or not current or candidate == current:
        return False
    try:
        proc = subprocess.run(
            ["dpkg", "--compare-versions", candidate, "gt", current],
            check=False,
            capture_output=True,
        )
        return proc.returncode == 0
    except OSError:
        return candidate != current


def _split_pk_id(pk_id: str) -> tuple[str, str]:
    parts = pk_id.split(";")
    name = parts[0] if parts else pk_id
    version = parts[1] if len(parts) > 1 else ""
    return name, version


class PackageKitBackend:
    """Concrete backend using gi.repository.PackageKitGlib over D-Bus."""

    def __init__(self) -> None:
        self._pk: Any = None
        self._gio: Any = None
        self._client: Any = None
        self._init_error: str = ""
        self._cancellable: Any = None
        self._load_bindings()

    def _load_bindings(self) -> None:
        try:
            import gi

            gi.require_version("PackageKitGlib", "1.0")
            from gi.repository import Gio, PackageKitGlib

            self._gio = Gio
            self._pk = PackageKitGlib
            self._client = PackageKitGlib.Client()
            self._client.set_interactive(True)
        except Exception as exc:  # pragma: no cover - depends on system GI typelib
            self._init_error = f"PackageKitGlib недоступний: {exc}"

    def is_available(self) -> tuple[bool, str]:
        if self._client is None:
            return False, self._init_error or "PackageKitGlib недоступний."
        return True, ""

    def cancel_current(self) -> None:
        cancellable = self._cancellable
        if cancellable is not None:
            try:
                cancellable.cancel()
            except Exception:
                pass

    def _extract_error(self, exc: Exception) -> tuple[str, bool]:
        raw_msg = str(exc)
        error_name: str | None = None
        # GLib.Error carries domain/code; map PackageKit error code if present.
        if hasattr(exc, "code") and self._pk is not None:
            try:
                err_enum = self._pk.ErrorEnum(exc.code)
                error_name = getattr(err_enum, "value_nick", "").upper().replace("-", "_")
            except Exception:
                error_name = None
        return map_pk_error(error_name, raw_msg)

    def _make_progress_cb(
        self,
        on_progress: ProgressCallback,
        on_log: LogCallback | None = None,
    ) -> Callable[..., None]:
        pk = self._pk
        last_status_name = ""
        last_pkg_event: tuple[str, str] | None = None

        def _cb(progress: Any, progress_type: Any, *_user_data: Any) -> None:
            nonlocal last_status_name, last_pkg_event
            try:
                if progress_type == pk.ProgressType.PACKAGE and on_log is not None:
                    pkg = progress.get_package()
                    if pkg is not None:
                        info_enum = pkg.get_info()
                        info_name = (getattr(info_enum, "value_nick", "") or "").upper().replace("-", "_")
                        pk_id = pkg.get_id() or ""
                        key = (info_name, pk_id)
                        if key != last_pkg_event:
                            line = format_pk_package_log(info_name, pk_id)
                            if line:
                                last_pkg_event = key
                                on_log(line)
                    return

                if progress_type == pk.ProgressType.STATUS:
                    status_enum = progress.get_status()
                    status_nick = getattr(status_enum, "value_nick", "") or ""
                    status_name = status_nick.upper().replace("-", "_")
                    state, label = map_pk_status(status_name)
                    percent = int(progress.get_percentage())
                    if percent < 0 or percent > 100:
                        percent = -1
                    on_progress(state, percent, label)
                    if on_log is not None and status_name != last_status_name:
                        last_status_name = status_name
                        log_line = _STATUS_LOG_MAP.get(status_name)
                        if log_line:
                            on_log(log_line)
                    return

                if progress_type == pk.ProgressType.PERCENTAGE:
                    status_enum = progress.get_status()
                    status_nick = getattr(status_enum, "value_nick", "") or ""
                    status_name = status_nick.upper().replace("-", "_")
                    state, label = map_pk_status(status_name)
                    percent = int(progress.get_percentage())
                    if percent < 0 or percent > 100:
                        percent = -1
                    on_progress(state, percent, label)
            except Exception:
                pass

        return _cb

    def resolve_packages(
        self,
        names: list[str],
        on_done: ResolveDoneCallback,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done({}, err)
            return
        if not names:
            on_done({}, None)
            return

        pk = self._pk
        filters = _pk_bitfield(pk.FilterEnum.ARCH, pk.FilterEnum.NEWEST)
        cancellable = self._gio.Cancellable()

        def _finish(client: Any, res: Any, *_user_data: Any) -> None:
            try:
                results = client.generic_finish(res)
                pkg_array = results.get_package_array() or []
                resolved: dict[str, ResolvedPackage] = {
                    name: ResolvedPackage(apt_name=name) for name in names
                }
                for pkg in pkg_array:
                    pk_id = pkg.get_id()
                    name, version = _split_pk_id(pk_id)
                    if name not in resolved:
                        continue
                    entry = resolved[name]
                    info = pkg.get_info()
                    if info == pk.InfoEnum.INSTALLED:
                        entry.installed_pk_id = pk_id
                        entry.installed_version = version
                    elif info == pk.InfoEnum.AVAILABLE:
                        entry.available_pk_id = pk_id
                        entry.available_version = version
                on_done(resolved, None)
            except Exception as exc:
                msg, _cancelled = self._extract_error(exc)
                on_done({}, msg)

        self._client.resolve_async(
            filters,
            list(names),
            cancellable,
            lambda *_args: None,
            (),
            _finish,
            (),
        )

    def get_details(
        self,
        pk_id: str,
        on_done: DetailsDoneCallback,
    ) -> None:
        ok, _err = self.is_available()
        if not ok or not pk_id:
            on_done(None)
            return

        cancellable = self._gio.Cancellable()

        def _finish(client: Any, res: Any, *_user_data: Any) -> None:
            try:
                results = client.generic_finish(res)
                details_arr = results.get_details_array() or []
                if not details_arr:
                    on_done(None)
                    return
                d = details_arr[0]
                group_enum = d.get_group()
                group_name = getattr(group_enum, "value_nick", "") or ""
                if group_name == "unknown":
                    group_name = ""
                on_done(
                    PackageDetails(
                        summary=(d.get_summary() or "").strip(),
                        description=(d.get_description() or "").strip(),
                        size_bytes=int(d.get_size() or 0),
                        download_size_bytes=int(d.get_download_size() or 0),
                        license=(d.get_license() or "").strip(),
                        url=(d.get_url() or "").strip(),
                        group=group_name,
                    )
                )
            except Exception:
                on_done(None)

        self._client.get_details_async(
            [pk_id],
            cancellable,
            lambda *_args: None,
            (),
            _finish,
            (),
        )

    def _finish_action(
        self,
        client: Any,
        res: Any,
        on_done: ActionDoneCallback,
    ) -> None:
        self._cancellable = None
        try:
            results = client.generic_finish(res)
            err_code_obj = results.get_error_code() if results is not None else None
            if err_code_obj is not None:
                code_enum = err_code_obj.get_code()
                code_nick = getattr(code_enum, "value_nick", "").upper().replace("-", "_")
                details = err_code_obj.get_details() or ""
                msg, is_cancelled = map_pk_error(code_nick, details)
                on_done(False, msg, is_cancelled)
                return
            on_done(True, "", False)
        except Exception as exc:
            msg, is_cancelled = self._extract_error(exc)
            on_done(False, msg, is_cancelled)

    def refresh_cache(
        self,
        force: bool,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done(False, err, False)
            return

        cancellable = self._gio.Cancellable()
        self._cancellable = cancellable
        self._client.refresh_cache_async(
            bool(force),
            cancellable,
            self._make_progress_cb(on_progress, on_log),
            (),
            lambda c, r, *_u: self._finish_action(c, r, on_done),
            (),
        )

    def install_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done(False, err, False)
            return

        pk = self._pk
        tx_flags = _pk_bitfield(pk.TransactionFlagEnum.ONLY_TRUSTED)
        cancellable = self._gio.Cancellable()
        self._cancellable = cancellable
        self._client.install_packages_async(
            tx_flags,
            [pk_id],
            cancellable,
            self._make_progress_cb(on_progress, on_log),
            (),
            lambda c, r, *_u: self._finish_action(c, r, on_done),
            (),
        )

    def update_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done(False, err, False)
            return

        pk = self._pk
        tx_flags = _pk_bitfield(pk.TransactionFlagEnum.ONLY_TRUSTED)
        cancellable = self._gio.Cancellable()
        self._cancellable = cancellable
        self._client.update_packages_async(
            tx_flags,
            [pk_id],
            cancellable,
            self._make_progress_cb(on_progress, on_log),
            (),
            lambda c, r, *_u: self._finish_action(c, r, on_done),
            (),
        )

    def remove_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done(False, err, False)
            return

        cancellable = self._gio.Cancellable()
        self._cancellable = cancellable
        self._client.remove_packages_async(
            0,
            [pk_id],
            True,   # allow_deps
            False,  # autoremove
            cancellable,
            self._make_progress_cb(on_progress, on_log),
            (),
            lambda c, r, *_u: self._finish_action(c, r, on_done),
            (),
        )


SNAP_PK_PREFIX = "snap:"


def _parse_snap_list(output: str) -> dict[str, str]:
    """Parse `snap list` stdout into `{name: version}`."""
    result: dict[str, str] = {}
    for idx, raw_line in enumerate(output.splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if idx == 0 and parts[0].lower() == "name":
            continue
        if len(parts) >= 2:
            result[parts[0]] = parts[1]
    return result


def _parse_snap_refresh_list(output: str) -> dict[str, str]:
    """Parse `snap refresh --list` stdout into `{name: new_version}`."""
    result: dict[str, str] = {}
    for idx, raw_line in enumerate(output.splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if idx == 0 and parts[0].lower() == "name":
            continue
        if len(parts) >= 2:
            result[parts[0]] = parts[1]
    return result


_HUMAN_SIZE_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(B|kB|KB|MB|GB|KiB|MiB|GiB)\b")
_HUMAN_SIZE_MULT = {
    "B": 1,
    "kB": 1000,
    "KB": 1024,
    "KiB": 1024,
    "MB": 1024 * 1024,
    "MiB": 1024 * 1024,
    "GB": 1024 * 1024 * 1024,
    "GiB": 1024 * 1024 * 1024,
}


def _parse_human_size(text: str) -> int:
    """Parse a human-readable size token (e.g. '140MB', '1.2GB') into bytes."""
    m = _HUMAN_SIZE_RE.search(text)
    if not m:
        return 0
    return int(float(m.group(1)) * _HUMAN_SIZE_MULT[m.group(2)])


def _parse_snap_info(output: str, channel: str | None = None) -> tuple[str, PackageDetails]:
    """Parse `snap info <name>` output into `(available_version, PackageDetails)`."""
    summary = ""
    license_str = ""
    url = ""
    store_url = ""
    desc_lines: list[str] = []
    channels: dict[str, tuple[str, int]] = {}
    in_description = False
    in_channels = False

    for raw_line in output.splitlines():
        if in_description:
            if raw_line.startswith("  ") or raw_line == "":
                desc_lines.append(raw_line[2:] if raw_line.startswith("  ") else "")
                continue
            in_description = False

        if in_channels:
            if raw_line.startswith("  "):
                m = re.match(r"^\s+([^:\s]+):\s+([^\s]+)(.*)$", raw_line)
                if m:
                    ch_name, ch_ver, ch_rest = m.group(1), m.group(2), m.group(3)
                    if ch_ver not in ("–", "-", "↑"):
                        channels[ch_name] = (ch_ver, _parse_human_size(ch_rest))
                continue
            in_channels = False

        if raw_line.startswith("summary:"):
            summary = raw_line.split(":", 1)[1].strip()
        elif raw_line.startswith("license:"):
            val = raw_line.split(":", 1)[1].strip()
            if val.lower() != "unset":
                license_str = val
        elif raw_line.startswith("website:") or raw_line.startswith("contact:"):
            val = raw_line.split(":", 1)[1].strip()
            if val and not url and (val.startswith("http://") or val.startswith("https://")):
                url = val
        elif raw_line.startswith("store-url:"):
            val = raw_line.split(":", 1)[1].strip()
            if val and (val.startswith("http://") or val.startswith("https://")):
                store_url = val
        elif raw_line.startswith("description:"):
            rest = raw_line.split(":", 1)[1].strip()
            if rest and rest != "|":
                desc_lines.append(rest)
            in_description = True
        elif raw_line.startswith("channels:"):
            in_channels = True

    available_version = ""
    download_size_bytes = 0
    if channel and channel in channels:
        available_version, download_size_bytes = channels[channel]
    elif "latest/stable" in channels:
        available_version, download_size_bytes = channels["latest/stable"]
    elif channels:
        available_version, download_size_bytes = next(iter(channels.values()))

    details = PackageDetails(
        summary=summary,
        description="\n".join(desc_lines).strip(),
        download_size_bytes=download_size_bytes,
        license=license_str,
        url=url or store_url,
    )
    return available_version, details


class SnapBackend:
    """CLI-based backend for Snap packages using `snap`."""

    def __init__(self) -> None:
        self._specs: dict[str, PackageItemSpec] = {}
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._cancelled = False

    def set_package_specs(self, specs: dict[str, PackageItemSpec]) -> None:
        with self._lock:
            self._specs = dict(specs)

    def _get_spec(self, name: str) -> PackageItemSpec | None:
        with self._lock:
            return self._specs.get(name)

    @staticmethod
    def _strip_prefix(pk_id: str) -> str:
        return pk_id[len(SNAP_PK_PREFIX):] if pk_id.startswith(SNAP_PK_PREFIX) else pk_id

    def is_available(self) -> tuple[bool, str]:
        if shutil.which("snap") is None:
            return False, "Команда 'snap' недоступна. Встановіть пакет snapd."
        return True, ""

    def cancel_current(self) -> None:
        with self._lock:
            self._cancelled = True
            proc = self._process
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()

    def resolve_packages(
        self,
        names: list[str],
        on_done: ResolveDoneCallback,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done({}, err)
            return

        if not names:
            on_done({}, None)
            return

        def _worker() -> None:
            resolved: dict[str, ResolvedPackage] = {n: ResolvedPackage(apt_name=n) for n in names}
            try:
                list_proc = subprocess.run(
                    ["snap", "list"],
                    capture_output=True,
                    text=True,
                    timeout=15.0,
                    check=False,
                )
                installed = _parse_snap_list(list_proc.stdout) if list_proc.returncode == 0 else {}
            except (OSError, subprocess.TimeoutExpired):
                installed = {}

            try:
                refresh_proc = subprocess.run(
                    ["snap", "refresh", "--list"],
                    capture_output=True,
                    text=True,
                    timeout=20.0,
                    check=False,
                )
                updates = _parse_snap_refresh_list(refresh_proc.stdout) if refresh_proc.returncode == 0 else {}
            except (OSError, subprocess.TimeoutExpired):
                updates = {}

            for name in names:
                rec = resolved[name]
                pk_id = f"{SNAP_PK_PREFIX}{name}"
                if name in installed:
                    rec.installed_pk_id = pk_id
                    rec.installed_version = installed[name]
                if name in updates:
                    rec.available_pk_id = pk_id
                    rec.available_version = updates[name]
                elif name not in installed:
                    spec = self._get_spec(name)
                    channel = spec.channel if spec is not None else None
                    try:
                        info_proc = subprocess.run(
                            ["snap", "info", name],
                            capture_output=True,
                            text=True,
                            timeout=15.0,
                            check=False,
                        )
                        if info_proc.returncode == 0:
                            avail_ver, _ = _parse_snap_info(info_proc.stdout, channel=channel)
                            rec.available_pk_id = pk_id
                            rec.available_version = avail_ver
                    except (OSError, subprocess.TimeoutExpired):
                        pass

            on_done(resolved, None)

        threading.Thread(target=_worker, daemon=True).start()

    def get_details(
        self,
        pk_id: str,
        on_done: DetailsDoneCallback,
    ) -> None:
        ok, _ = self.is_available()
        if not ok or not pk_id:
            on_done(None)
            return

        name = self._strip_prefix(pk_id)

        def _worker() -> None:
            spec = self._get_spec(name)
            channel = spec.channel if spec is not None else None
            try:
                proc = subprocess.run(
                    ["snap", "info", name],
                    capture_output=True,
                    text=True,
                    timeout=15.0,
                    check=False,
                )
                if proc.returncode == 0:
                    _, details = _parse_snap_info(proc.stdout, channel=channel)
                    on_done(details)
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass
            on_done(None)

        threading.Thread(target=_worker, daemon=True).start()

    def refresh_cache(
        self,
        force: bool,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done(False, err, False)
            return

        def _worker() -> None:
            on_progress(-1, PackageState.RUNNING, "Оновлення списку Snap-пакетів…")
            if on_log is not None:
                on_log("Checking Snap updates...")
            try:
                subprocess.run(
                    ["snap", "refresh", "--list"],
                    capture_output=True,
                    text=True,
                    timeout=20.0,
                    check=False,
                )
                on_done(True, "", False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                on_done(False, str(exc), False)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_snap_action(
        self,
        cmd: list[str],
        status_message: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        ok, err = self.is_available()
        if not ok:
            on_done(False, err, False)
            return

        def _worker() -> None:
            with self._lock:
                self._cancelled = False
            on_progress(-1, PackageState.RUNNING, status_message)
            if on_log is not None:
                on_log(f"$ {' '.join(cmd)}")

            output_lines: list[str] = []
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                with self._lock:
                    self._process = proc

                if proc.stdout is not None:
                    try:
                        for raw_line in proc.stdout:
                            line = raw_line.strip()
                            if not line:
                                continue
                            output_lines.append(line)
                            if on_log is not None:
                                on_log(line)
                    finally:
                        proc.stdout.close()

                rc = proc.wait()
            except OSError as exc:
                with self._lock:
                    self._process = None
                on_done(False, str(exc), False)
                return

            with self._lock:
                self._process = None
                was_cancelled = self._cancelled

            if was_cancelled:
                on_done(False, "Скасовано користувачем.", True)
            elif rc == 0:
                on_done(True, "", False)
            else:
                err_msg = output_lines[-1] if output_lines else f"snap завершився з кодом {rc}"
                on_done(False, err_msg, False)

        threading.Thread(target=_worker, daemon=True).start()

    def install_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        name = self._strip_prefix(pk_id)
        spec = self._get_spec(name)
        cmd = ["snap", "install", name]
        if spec is not None and spec.channel:
            cmd.append(f"--channel={spec.channel}")
        if spec is not None and spec.classic:
            cmd.append("--classic")
        self._run_snap_action(cmd, "Встановлення Snap-пакета…", on_progress, on_done, on_log)

    def update_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        name = self._strip_prefix(pk_id)
        spec = self._get_spec(name)
        cmd = ["snap", "refresh", name]
        if spec is not None and spec.channel:
            cmd.append(f"--channel={spec.channel}")
        self._run_snap_action(cmd, "Оновлення Snap-пакета…", on_progress, on_done, on_log)

    def remove_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        name = self._strip_prefix(pk_id)
        cmd = ["snap", "remove", name]
        self._run_snap_action(cmd, "Видалення Snap-пакета…", on_progress, on_done, on_log)


class CompositePackageBackend:
    """Routes package operations between APT (PackageKit) and Snap backends."""

    def __init__(
        self,
        apt_backend: PackageBackend,
        snap_backend: PackageBackend,
    ) -> None:
        self._apt = apt_backend
        self._snap = snap_backend
        self._lock = threading.Lock()
        self._specs: dict[str, PackageItemSpec] = {}

    def set_package_specs(self, specs: list[PackageItemSpec]) -> None:
        with self._lock:
            self._specs = {s.id: s for s in specs}
            snap_specs = {s.id: s for s in specs if s.source == "snap"}
        if hasattr(self._snap, "set_package_specs"):
            self._snap.set_package_specs(snap_specs)  # type: ignore[attr-defined]

    def _is_snap_name(self, name: str) -> bool:
        with self._lock:
            spec = self._specs.get(name)
            return spec is not None and spec.source == "snap"

    @staticmethod
    def _is_snap_pk_id(pk_id: str) -> bool:
        return pk_id.startswith(SNAP_PK_PREFIX)

    def _has_sources(self) -> tuple[bool, bool]:
        with self._lock:
            has_apt = any(s.source == "apt" for s in self._specs.values())
            has_snap = any(s.source == "snap" for s in self._specs.values())
        return has_apt, has_snap

    def is_available(self) -> tuple[bool, str]:
        has_apt, has_snap = self._has_sources()
        if not has_apt and not has_snap:
            return self._apt.is_available()

        errors: list[str] = []
        any_ok = False
        if has_apt:
            ok, err = self._apt.is_available()
            if ok:
                any_ok = True
            elif err:
                errors.append(err)
        if has_snap:
            ok, err = self._snap.is_available()
            if ok:
                any_ok = True
            elif err:
                errors.append(err)

        if any_ok:
            return True, ""
        return False, "; ".join(errors) or "Немає доступного менеджера пакетів."

    def resolve_packages(
        self,
        names: list[str],
        on_done: ResolveDoneCallback,
    ) -> None:
        apt_names = [n for n in names if not self._is_snap_name(n)]
        snap_names = [n for n in names if self._is_snap_name(n)]

        tasks: list[tuple[PackageBackend, list[str]]] = []
        if apt_names:
            tasks.append((self._apt, apt_names))
        if snap_names:
            tasks.append((self._snap, snap_names))

        if not tasks:
            on_done({}, None)
            return

        lock = threading.Lock()
        merged: dict[str, ResolvedPackage] = {}
        errors: list[str] = []
        remaining = len(tasks)

        def _finish_one(res: dict[str, ResolvedPackage], err: str | None) -> None:
            nonlocal remaining
            with lock:
                merged.update(res)
                if err:
                    errors.append(err)
                remaining -= 1
                is_last = remaining == 0
                final_merged = dict(merged) if is_last else None
                final_err = "; ".join(errors) if (is_last and errors and not merged) else None
            if is_last and final_merged is not None:
                on_done(final_merged, final_err)

        for backend, sub_names in tasks:
            ok, err = backend.is_available()
            if not ok:
                _finish_one({}, err)
            else:
                backend.resolve_packages(sub_names, _finish_one)

    def get_details(
        self,
        pk_id: str,
        on_done: DetailsDoneCallback,
    ) -> None:
        if self._is_snap_pk_id(pk_id):
            self._snap.get_details(pk_id, on_done)
        else:
            self._apt.get_details(pk_id, on_done)

    def refresh_cache(
        self,
        force: bool,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        has_apt, has_snap = self._has_sources()
        backends: list[PackageBackend] = []
        if has_apt and self._apt.is_available()[0]:
            backends.append(self._apt)
        if has_snap and self._snap.is_available()[0]:
            backends.append(self._snap)
        if not backends:
            ok, err = self.is_available()
            on_done(ok, err, False)
            return

        def _run_next(idx: int) -> None:
            if idx >= len(backends):
                on_done(True, "", False)
                return

            def _step_done(ok: bool, err: str, cancelled: bool) -> None:
                if not ok or cancelled:
                    on_done(ok, err, cancelled)
                else:
                    _run_next(idx + 1)

            backends[idx].refresh_cache(force, on_progress, _step_done, on_log)

        _run_next(0)

    def install_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        if self._is_snap_pk_id(pk_id):
            self._snap.install_package(pk_id, on_progress, on_done, on_log)
        else:
            self._apt.install_package(pk_id, on_progress, on_done, on_log)

    def update_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        if self._is_snap_pk_id(pk_id):
            self._snap.update_package(pk_id, on_progress, on_done, on_log)
        else:
            self._apt.update_package(pk_id, on_progress, on_done, on_log)

    def remove_package(
        self,
        pk_id: str,
        on_progress: ProgressCallback,
        on_done: ActionDoneCallback,
        on_log: LogCallback | None = None,
    ) -> None:
        if self._is_snap_pk_id(pk_id):
            self._snap.remove_package(pk_id, on_progress, on_done, on_log)
        else:
            self._apt.remove_package(pk_id, on_progress, on_done, on_log)

    def cancel_current(self) -> None:
        self._apt.cancel_current()
        self._snap.cancel_current()


@dataclass(slots=True)
class PackageExecutionReport:
    """Snapshot of a completed, cancelled, or failed package operation."""

    kind: str  # "install" | "update" | "remove"
    apt_name: str
    ok: bool
    message: str
    cancelled: bool = False
    duration_sec: float = 0.0
    target_pk_id: str = ""
    from_version: str = ""
    to_version: str = ""
    log_text: str = ""


StateListener = Callable[[dict[str, PackageStatus]], None]
EventListener = Callable[[str, str], None]  # (level, message)
CompletedListener = Callable[[PackageExecutionReport], None]


class PackageQueueManager:
    """Sequential queue ensuring only one PackageKit transaction runs at a time."""

    def __init__(
        self,
        backend: PackageBackend,
        on_state_changed: StateListener | None = None,
        on_event: EventListener | None = None,
        on_completed: CompletedListener | None = None,
    ) -> None:
        self._backend = backend
        self._on_state_changed = on_state_changed
        self._on_event = on_event
        self._on_completed = on_completed
        self._lock = threading.Lock()
        self._statuses: dict[str, PackageStatus] = {}
        self._details_cache: dict[str, PackageDetails] = {}
        self._logs: dict[str, list[str]] = {}
        self._last_log_key: dict[str, tuple[str, int, str]] = {}
        self._queue: deque[QueueJob] = deque()
        self._active_job: QueueJob | None = None
        self._refreshing = False
        self._refresh_message = ""
        self._waiting_lock = False
        self._waiting_lock_message = ""

    @property
    def is_busy(self) -> bool:
        with self._lock:
            return self._active_job is not None

    @property
    def active_job(self) -> QueueJob | None:
        with self._lock:
            return self._active_job

    @property
    def lock_banner_message(self) -> str | None:
        with self._lock:
            if self._waiting_lock:
                return self._waiting_lock_message or (
                    "Менеджер пакетів зайнятий. Очікування завершення…"
                )
            return None

    @property
    def is_refreshing(self) -> bool:
        with self._lock:
            return self._refreshing

    def set_packages(self, apt_names: list[str]) -> None:
        with self._lock:
            new_statuses: dict[str, PackageStatus] = {}
            for name in apt_names:
                new_statuses[name] = self._statuses.get(name, PackageStatus(apt_name=name))
            self._statuses = new_statuses
        self._emit_state()

    def get_statuses(self) -> dict[str, PackageStatus]:
        with self._lock:
            return {name: replace(st) for name, st in self._statuses.items()}

    def get_log(self, apt_name: str) -> str:
        with self._lock:
            lines = self._logs.get(apt_name, [])
            return "\n".join(lines)

    def get_cached_details(self, apt_name: str) -> PackageDetails | None:
        with self._lock:
            return self._details_cache.get(apt_name)

    def fetch_details(self, apt_name: str, on_done: DetailsDoneCallback) -> None:
        with self._lock:
            cached = self._details_cache.get(apt_name)
            st = self._statuses.get(apt_name)
            pk_id = (st.available_pk_id or st.installed_pk_id) if st is not None else None
        if cached is not None:
            on_done(cached)
            return
        if not pk_id:
            on_done(None)
            return

        def _done(details: PackageDetails | None) -> None:
            if details is not None:
                with self._lock:
                    self._details_cache[apt_name] = details
            on_done(details)

        self._backend.get_details(pk_id, _done)

    def _append_log_locked(self, apt_name: str, line: str) -> None:
        if not apt_name or not line:
            return
        buf = self._logs.setdefault(apt_name, [])
        if buf and buf[-1] == line:
            return
        buf.append(line)
        if len(buf) > 500:
            del buf[:-500]

    def _emit_state(self) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed(self.get_statuses())

    def _emit_event(self, level: str, message: str) -> None:
        if self._on_event is not None:
            self._on_event(level, message)

    def _emit_completed(self, report: PackageExecutionReport) -> None:
        if self._on_completed is not None:
            self._on_completed(report)

    def resolve_all(self, apt_names: list[str] | None = None) -> None:
        with self._lock:
            names = list(apt_names) if apt_names is not None else list(self._statuses.keys())
        if not names:
            return

        def _done(resolved: dict[str, ResolvedPackage], error: str | None) -> None:
            if error:
                self._emit_event("error", error)
                return
            with self._lock:
                for name in names:
                    st = self._statuses.get(name)
                    if st is None:
                        continue
                    # Don't overwrite active/queued visual states during background resolve.
                    if st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK):
                        continue
                    entry = resolved.get(name)
                    if entry is None:
                        st.state = PackageState.NOT_FOUND
                        st.installed_pk_id = None
                        st.available_pk_id = None
                        st.installed_version = ""
                        st.available_version = ""
                        st.has_update = False
                    elif entry.installed_pk_id:
                        st.state = PackageState.INSTALLED
                        st.installed_pk_id = entry.installed_pk_id
                        st.installed_version = entry.installed_version
                        st.available_pk_id = entry.available_pk_id
                        st.available_version = entry.available_version
                        st.has_update = bool(
                            entry.available_pk_id
                            and is_version_newer(entry.available_version, entry.installed_version)
                        )
                        st.error_message = ""
                    elif entry.available_pk_id:
                        st.state = PackageState.AVAILABLE
                        st.installed_pk_id = None
                        st.installed_version = ""
                        st.available_pk_id = entry.available_pk_id
                        st.available_version = entry.available_version
                        st.has_update = False
                        st.error_message = ""
                    else:
                        st.state = PackageState.NOT_FOUND
                        st.installed_pk_id = None
                        st.available_pk_id = None
                        st.installed_version = ""
                        st.available_version = ""
                        st.has_update = False
            self._emit_state()

        self._backend.resolve_packages(names, _done)

    def enqueue_install(self, apt_name: str) -> bool:
        with self._lock:
            st = self._statuses.get(apt_name)
            if st is None or st.installed_pk_id or not st.available_pk_id:
                return False
            if st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK):
                return False
            st.state = PackageState.QUEUED
            st.pending_action = "install"
            st.progress_percent = -1
            st.status_message = "В черзі…"
            st.error_message = ""
            self._logs[apt_name] = []
            self._append_log_locked(apt_name, f"$ pkcon install {apt_name}")
            self._queue.append(QueueJob(kind="install", apt_name=apt_name))
        self._emit_state()
        self._pump()
        return True

    def enqueue_update(self, apt_name: str) -> bool:
        with self._lock:
            st = self._statuses.get(apt_name)
            if st is None or not st.installed_pk_id or not st.available_pk_id:
                return False
            if st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK):
                return False
            st.state = PackageState.QUEUED
            st.pending_action = "update"
            st.progress_percent = -1
            st.status_message = "В черзі…"
            st.error_message = ""
            self._logs[apt_name] = []
            self._append_log_locked(apt_name, f"$ pkcon update {apt_name}")
            self._queue.append(QueueJob(kind="update", apt_name=apt_name))
        self._emit_state()
        self._pump()
        return True

    def enqueue_remove(self, apt_name: str) -> bool:
        with self._lock:
            st = self._statuses.get(apt_name)
            if st is None or not st.installed_pk_id:
                return False
            if st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK):
                return False
            st.state = PackageState.QUEUED
            st.pending_action = "remove"
            st.progress_percent = -1
            st.status_message = "В черзі…"
            st.error_message = ""
            self._logs[apt_name] = []
            self._append_log_locked(apt_name, f"$ pkcon remove {apt_name}")
            self._queue.append(QueueJob(kind="remove", apt_name=apt_name))
        self._emit_state()
        self._pump()
        return True

    def enqueue_refresh(self) -> bool:
        with self._lock:
            if any(job.kind == "refresh" for job in self._queue):
                return False
            if self._active_job is not None and self._active_job.kind == "refresh":
                return False
            self._queue.append(QueueJob(kind="refresh"))
        self._pump()
        return True

    def cancel(self, apt_name: str | None = None) -> None:
        cancel_backend = False
        with self._lock:
            if apt_name is None:
                cancel_backend = self._active_job is not None
                for job in list(self._queue):
                    if job.apt_name and job.apt_name in self._statuses:
                        self._restore_idle_state(self._statuses[job.apt_name])
                self._queue.clear()
            elif self._active_job is not None and self._active_job.apt_name == apt_name:
                cancel_backend = True
            else:
                remaining: deque[QueueJob] = deque()
                for job in self._queue:
                    if job.apt_name == apt_name:
                        st = self._statuses.get(apt_name)
                        if st is not None:
                            self._restore_idle_state(st)
                    else:
                        remaining.append(job)
                self._queue = remaining
        self._emit_state()
        if cancel_backend:
            self._backend.cancel_current()

    def _restore_idle_state(self, st: PackageStatus) -> None:
        st.pending_action = None
        st.progress_percent = -1
        st.status_message = ""
        if st.installed_pk_id:
            st.state = PackageState.INSTALLED
        elif st.available_pk_id:
            st.state = PackageState.AVAILABLE
        else:
            st.state = PackageState.NOT_FOUND

    def _pump(self) -> None:
        with self._lock:
            if self._active_job is not None or not self._queue:
                return
            job = self._queue.popleft()
            self._active_job = job
            self._waiting_lock = False
            self._waiting_lock_message = ""

            from_version = ""
            to_version = ""
            if job.kind == "refresh":
                self._refreshing = True
                self._refresh_message = "Оновлення списку пакетів…"
                target_id = ""
            else:
                st = self._statuses.get(job.apt_name)
                if st is None:
                    self._active_job = None
                    target_id = ""
                else:
                    st.state = PackageState.RUNNING
                    st.status_message = "Запуск…"
                    st.progress_percent = -1
                    from_version = st.installed_version
                    to_version = st.available_version if job.kind in ("install", "update") else ""
                    target_id = (
                        st.available_pk_id if job.kind in ("install", "update") else st.installed_pk_id
                    ) or ""
                    if target_id:
                        self._append_log_locked(job.apt_name, f"Target: {target_id}")

        if job.kind != "refresh" and not target_id:
            self._emit_state()
            self._pump()
            return

        started_at = time.monotonic()
        self._emit_state()

        def _on_log(line: str) -> None:
            if not job.apt_name:
                return
            with self._lock:
                self._append_log_locked(job.apt_name, line)
            self._emit_state()

        def _on_progress(state: PackageState, percent: int, message: str) -> None:
            with self._lock:
                if state == PackageState.WAITING_LOCK:
                    self._waiting_lock = True
                    self._waiting_lock_message = message
                else:
                    self._waiting_lock = False
                    self._waiting_lock_message = ""

                if job.kind == "refresh":
                    self._refresh_message = message
                else:
                    st = self._statuses.get(job.apt_name)
                    if st is not None:
                        st.state = state
                        st.progress_percent = percent
                        st.status_message = message
            self._emit_state()

        def _on_done(ok: bool, message: str, cancelled: bool) -> None:
            needs_resolve = False
            duration_sec = round(time.monotonic() - started_at, 2)
            log_snapshot = ""
            with self._lock:
                self._active_job = None
                self._waiting_lock = False
                self._waiting_lock_message = ""
                if job.kind == "refresh":
                    self._refreshing = False
                    self._refresh_message = ""
                    needs_resolve = ok
                else:
                    st = self._statuses.get(job.apt_name)
                    if st is not None:
                        st.pending_action = None
                        st.progress_percent = -1
                        st.status_message = ""
                        if ok:
                            st.error_message = ""
                            if job.kind in ("install", "update"):
                                st.state = PackageState.INSTALLED
                                st.installed_pk_id = st.available_pk_id
                                st.installed_version = st.available_version
                                st.has_update = False
                                verb = "installed" if job.kind == "install" else "updated"
                                self._append_log_locked(job.apt_name, f"Done: {job.apt_name} {verb} successfully.")
                            else:
                                st.state = PackageState.AVAILABLE
                                st.installed_pk_id = None
                                st.installed_version = ""
                                st.has_update = False
                                self._append_log_locked(job.apt_name, f"Done: {job.apt_name} removed successfully.")
                            needs_resolve = True
                        elif cancelled:
                            self._append_log_locked(job.apt_name, "Cancelled.")
                            self._restore_idle_state(st)
                        else:
                            st.state = PackageState.ERROR
                            st.error_message = message
                            self._append_log_locked(job.apt_name, f"Error: {message}")
                    log_snapshot = "\n".join(self._logs.get(job.apt_name, []))

            self._emit_state()
            if job.kind == "refresh":
                if ok:
                    self._emit_event("info", "Список пакетів оновлено")
                elif cancelled:
                    self._emit_event("info", message)
                else:
                    self._emit_event("error", message)
            else:
                if ok:
                    if job.kind == "install":
                        verb = "встановлено"
                    elif job.kind == "update":
                        verb = "оновлено"
                    else:
                        verb = "видалено"
                    self._emit_event("info", f"Пакет «{job.apt_name}» {verb}")
                elif cancelled:
                    self._emit_event("info", message)
                else:
                    self._emit_event("error", f"{job.apt_name}: {message}")
                self._emit_completed(
                    PackageExecutionReport(
                        kind=job.kind,
                        apt_name=job.apt_name,
                        ok=ok,
                        message=message,
                        cancelled=cancelled,
                        duration_sec=duration_sec,
                        target_pk_id=target_id,
                        from_version=from_version,
                        to_version=to_version,
                        log_text=log_snapshot,
                    )
                )

            if needs_resolve:
                self.resolve_all([job.apt_name] if job.apt_name else None)
            self._pump()

        if job.kind == "refresh":
            self._backend.refresh_cache(True, _on_progress, _on_done, _on_log)
        elif job.kind == "install":
            self._backend.install_package(target_id, _on_progress, _on_done, _on_log)
        elif job.kind == "update":
            self._backend.update_package(target_id, _on_progress, _on_done, _on_log)
        else:
            self._backend.remove_package(target_id, _on_progress, _on_done, _on_log)
