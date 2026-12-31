"""Native libadwaita dialogs for arguments, confirmation, and live output."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from selfservice.config import ActionSpec, ArgumentSpec, ValidationError, validate_argument  # noqa: E402
from selfservice.runner import ExecutionResult, RunningTask  # noqa: E402


class ArgumentForm(Gtk.Box):
    """Reusable preferences-group form for action arguments with validation."""

    def __init__(self, arguments: list[ArgumentSpec]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._arguments = arguments
        self._getters: dict[str, Callable[[], Any]] = {}

        self._error_banner = Adw.Banner()
        self._error_banner.set_revealed(False)
        self.append(self._error_banner)

        if arguments:
            group = Adw.PreferencesGroup(title="Параметри")
            for arg in arguments:
                group.add(self._build_row(arg))
            self.append(group)

    def _build_row(self, arg: ArgumentSpec) -> Gtk.Widget:
        if arg.type == "bool":
            row = Adw.SwitchRow(title=arg.title, subtitle=arg.description)
            row.set_active(bool(arg.default))
            self._getters[arg.name] = row.get_active
            return row

        if arg.type == "int":
            min_v = arg.min_val if arg.min_val is not None else -999999
            max_v = arg.max_val if arg.max_val is not None else 999999
            default_v = int(arg.default) if arg.default is not None else max(0, min_v)
            adj = Gtk.Adjustment(value=default_v, lower=min_v, upper=max_v, step_increment=1)
            row = Adw.SpinRow(title=arg.title, subtitle=arg.description, adjustment=adj)
            self._getters[arg.name] = lambda r=row: int(r.get_value())
            return row

        if arg.type == "choice":
            model = Gtk.StringList.new(arg.choices)
            row = Adw.ComboRow(title=arg.title, subtitle=arg.description, model=model)
            if arg.default and str(arg.default) in arg.choices:
                row.set_selected(arg.choices.index(str(arg.default)))
            self._getters[arg.name] = (
                lambda r=row, c=arg.choices: c[r.get_selected()] if r.get_selected() < len(c) else ""
            )
            return row

        if arg.type in {"file", "folder"}:
            row = Adw.ActionRow(
                title=arg.title,
                subtitle=str(arg.default) if arg.default else (arg.description or "Не обрано"),
            )
            selected_path = {"value": str(arg.default) if arg.default else ""}
            pick_btn = Gtk.Button(label="Обрати…", valign=Gtk.Align.CENTER)
            pick_btn.connect(
                "clicked",
                lambda *_: self._pick_path(arg.type == "folder", row, selected_path),
            )
            row.add_suffix(pick_btn)
            self._getters[arg.name] = lambda sp=selected_path: sp["value"]
            return row

        row = Adw.EntryRow(title=arg.title)
        if arg.default is not None:
            row.set_text(str(arg.default))
        self._getters[arg.name] = row.get_text
        return row

    def _pick_path(self, is_folder: bool, row: Adw.ActionRow, state: dict[str, str]) -> None:
        dialog = Gtk.FileDialog()
        parent = self.get_root()

        def _on_done(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gfile = dlg.select_folder_finish(res) if is_folder else dlg.open_finish(res)
                if gfile and gfile.get_path():
                    state["value"] = gfile.get_path()
                    row.set_subtitle(state["value"])
            except GLib.Error:
                pass

        if is_folder:
            dialog.select_folder(parent if isinstance(parent, Gtk.Window) else None, None, _on_done)
        else:
            dialog.open(parent if isinstance(parent, Gtk.Window) else None, None, _on_done)

    def collect_values(self) -> dict[str, Any] | None:
        """Validate all argument inputs and return values dict, or None on error."""
        values: dict[str, Any] = {}
        try:
            for arg in self._arguments:
                raw_val = self._getters[arg.name]()
                validate_argument(arg, raw_val)
                values[arg.name] = raw_val
        except ValidationError as exc:
            self._error_banner.set_title(str(exc))
            self._error_banner.set_revealed(True)
            return None

        self._error_banner.set_revealed(False)
        return values


class ArgumentsDialog(Adw.Dialog):
    """Modal dialog prompting the user for action arguments."""

    def __init__(
        self,
        action: ActionSpec,
        on_submit: Callable[[dict[str, Any]], None],
    ) -> None:
        super().__init__(title=action.title, content_width=460)
        self._on_submit = on_submit

        toolbar_view = Adw.ToolbarView()
        toolbar_view.set_top_bar_style(Adw.ToolbarStyle.RAISED_BORDER)
        header = Adw.HeaderBar()
        header.set_show_end_title_buttons(False)
        header.set_show_start_title_buttons(False)

        cancel_btn = Gtk.Button(label="Скасувати")
        cancel_btn.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_btn)

        run_btn = Gtk.Button(label="Виконати")
        run_btn.add_css_class("suggested-action")
        run_btn.connect("clicked", self._handle_submit)
        header.pack_end(run_btn)
        toolbar_view.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(propagate_natural_height=True, max_content_height=520)
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
            margin_top=16,
            margin_bottom=16,
            margin_start=16,
            margin_end=16,
        )

        if action.description:
            desc = Gtk.Label(label=action.description, xalign=0, wrap=True)
            desc.add_css_class("dim-label")
            box.append(desc)

        self._form = ArgumentForm(action.arguments)
        box.append(self._form)

        scroll.set_child(box)
        toolbar_view.set_content(scroll)
        self.set_child(toolbar_view)

    def _handle_submit(self, *_args: object) -> None:
        values = self._form.collect_values()
        if values is None:
            return
        self.close()
        self._on_submit(values)


class ExecutionDialog(Adw.Window):
    """Resizable window displaying live stdout/stderr output of a running or finished action."""

    _last_size: tuple[int, int] | None = None

    def __init__(
        self,
        title: str,
        task: RunningTask | None = None,
        allow_save: bool = False,
        default_filename: str = "output.txt",
    ) -> None:
        width, height = self._last_size or (760, 520)
        super().__init__(
            title=title,
            default_width=width,
            default_height=height,
            resizable=True,
            modal=False,
        )
        self.set_size_request(420, 260)
        self.connect("close-request", self._on_close_request)
        self._task = task
        self._default_filename = default_filename

        toolbar_view = Adw.ToolbarView()
        toolbar_view.set_top_bar_style(Adw.ToolbarStyle.RAISED_BORDER)
        header = Adw.HeaderBar()

        self._spinner = Gtk.Spinner(spinning=task is not None)
        header.pack_start(self._spinner)

        self._status_label = Gtk.Label(label="Виконується…" if task else "Завершено")
        self._status_label.add_css_class("caption")
        header.pack_start(self._status_label)

        copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Копіювати вивід")
        copy_btn.connect("clicked", self._copy_output)
        header.pack_end(copy_btn)

        if allow_save:
            save_btn = Gtk.Button(icon_name="document-save-symbolic", tooltip_text="Зберегти у файл")
            save_btn.connect("clicked", self._save_output)
            header.pack_end(save_btn)

        self._stop_btn = Gtk.Button(label="Зупинити")
        self._stop_btn.add_css_class("destructive-action")
        self._stop_btn.set_visible(task is not None)
        self._stop_btn.connect("clicked", self._on_stop)
        header.pack_end(self._stop_btn)

        toolbar_view.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        self._buffer = Gtk.TextBuffer()
        self._text_view = Gtk.TextView(
            buffer=self._buffer,
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=12,
            bottom_margin=12,
            left_margin=12,
            right_margin=12,
        )
        scroll.set_child(self._text_view)
        toolbar_view.set_content(scroll)
        self.set_content(toolbar_view)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

    def present(self, parent: Gtk.Widget | None = None) -> None:  # type: ignore[override]
        """Show the output window, optionally transient for a parent window/widget."""
        if parent is not None:
            root = parent if isinstance(parent, Gtk.Window) else parent.get_root()
            if isinstance(root, Gtk.Window):
                self.set_transient_for(root)
        super().present()

    def _on_close_request(self, *_args: object) -> bool:
        if not self.is_maximized():
            width, height = self.get_width(), self.get_height()
            if width > 0 and height > 0:
                ExecutionDialog._last_size = (width, height)
        return False

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def append_line(self, line: str) -> None:
        """Append a line of output and scroll to bottom."""
        end_iter = self._buffer.get_end_iter()
        self._buffer.insert(end_iter, line)
        mark = self._buffer.create_mark(None, self._buffer.get_end_iter(), False)
        self._text_view.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        self._buffer.delete_mark(mark)

    def set_result(self, result: ExecutionResult) -> None:
        """Update UI state when execution completes."""
        self._spinner.stop()
        self._spinner.set_visible(False)
        self._stop_btn.set_visible(False)

        if not self._buffer.get_char_count() and result.output:
            self._buffer.set_text(result.output)

        if result.cancelled:
            self._status_label.set_text(f"Скасовано ({result.duration_sec} с)")
        elif result.exit_code == 0:
            self._status_label.set_text(f"Успішно • код 0 ({result.duration_sec} с)")
        else:
            self._status_label.set_text(f"Помилка • код {result.exit_code} ({result.duration_sec} с)")

    def _on_stop(self, *_args: object) -> None:
        if self._task is not None:
            self._stop_btn.set_sensitive(False)
            self._task.cancel()

    def _copy_output(self, *_args: object) -> None:
        start, end = self._buffer.get_bounds()
        text = self._buffer.get_text(start, end, True)
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)

    def _save_output(self, *_args: object) -> None:
        start, end = self._buffer.get_bounds()
        text = self._buffer.get_text(start, end, True)
        dialog = Gtk.FileDialog(title="Зберегти результат", initial_name=self._default_filename)
        parent = self.get_root()

        def _on_done(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gfile = dlg.save_finish(res)
                if gfile and gfile.get_path():
                    target = Path(gfile.get_path())
                    target.write_text(text, encoding="utf-8")
                    self._status_label.set_text(f"Збережено: {target.name}")
            except (GLib.Error, OSError) as exc:
                if not isinstance(exc, GLib.Error):
                    self._status_label.set_text(f"Помилка збереження: {exc}")

        dialog.save(parent if isinstance(parent, Gtk.Window) else None, None, _on_done)


def show_confirm_dialog(
    parent: Gtk.Widget,
    action: ActionSpec,
    on_confirm: Callable[[], None],
) -> None:
    """Show a native libadwaita confirmation dialog before running an action."""
    body = action.confirm_message or f"Запустити дію «{action.title}»?"
    dialog = Adw.AlertDialog(heading="Підтвердження дії", body=body)
    dialog.add_response("cancel", "Скасувати")
    dialog.add_response("run", "Виконати")
    dialog.set_response_appearance("run", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")

    def _on_response(_dlg: Adw.AlertDialog, response: str) -> None:
        if response == "run":
            on_confirm()

    dialog.connect("response", _on_response)
    dialog.present(parent)
