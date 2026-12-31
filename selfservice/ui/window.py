"""Main GTK4 + libadwaita application window."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango  # noqa: E402

from selfservice.config import (  # noqa: E402
    ActionButtonSpec,
    ActionSpec,
    AppConfig,
    ConfigError,
    DashboardItemSpec,
    PackageItemSpec,
    load_config,
)
from selfservice.packages import (  # noqa: E402
    CompositePackageBackend,
    PackageDetails,
    PackageExecutionReport,
    PackageKitBackend,
    PackageQueueManager,
    PackageState,
    PackageStatus,
    SnapBackend,
    format_bytes,
)
from selfservice.runner import (  # noqa: E402
    ExecutionResult,
    RunningTask,
    append_history,
    load_history,
    run_dashboard_probe,
)
from selfservice.search import (  # noqa: E402
    filter_actions,
    filter_history,
    filter_packages,
)
from selfservice.ui.dialogs import ArgumentForm, ExecutionDialog, show_confirm_dialog  # noqa: E402


def _build_action_icon(action: ActionSpec, pixel_size: int) -> Gtk.Image:
    """Create a Gtk.Image from a local action icon file or system icon name."""
    if action.icon_path is not None and action.icon_path.is_file():
        img = Gtk.Image.new_from_file(str(action.icon_path))
    else:
        img = Gtk.Image.new_from_icon_name(action.icon)
    img.set_pixel_size(pixel_size)
    return img


class MainWindow(Adw.ApplicationWindow):
    """Primary SelfService window with sidebar navigation and action grid/list."""

    def __init__(self, app: Adw.Application, config: AppConfig) -> None:
        super().__init__(
            application=app,
            title=config.title,
            default_width=config.window.width,
            default_height=config.window.height,
        )
        self._config = config
        self._selected_category = self._resolve_start_page()
        self._search_query = ""
        self._layout_mode = config.layout
        self._home_generation = 0
        self._home_refresh_source_id: int | None = None
        self._action_statuses: dict[str, tuple[str, bool]] = {}
        self._action_status_tokens: dict[str, int] = {}
        self._status_generation = 0
        self._active_page_status_lbl: Gtk.Label | None = None
        self._pkg_backend = CompositePackageBackend(PackageKitBackend(), SnapBackend())
        self._pkg_backend.set_package_specs(config.packages)
        self._pkg_manager = PackageQueueManager(
            self._pkg_backend,
            on_state_changed=self._on_packages_state_changed,
            on_event=self._on_packages_event,
            on_completed=self._on_package_completed,
        )
        self._pkg_statuses: dict[str, PackageStatus] = {}
        self._pkg_resolved_once = False
        self._active_pkg_detail_id: str | None = None
        self._pkg_detail_refs: dict[str, Any] | None = None
        self._pkg_manager.set_packages([pkg.id for pkg in config.packages])

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        self._split_view = Adw.NavigationSplitView()
        self._toast_overlay.set_child(self._split_view)

        self._build_sidebar()
        self._build_content()
        self._setup_shortcuts()
        self._apply_ui_visibility()
        self._populate_sidebar()
        self._render_current_view()

    def _setup_shortcuts(self) -> None:
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        ctrl_pressed = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl_pressed and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            if (
                self._config.ui.show_search
                and self._content_nav.get_visible_page() == self._content_page
            ):
                self._search_entry.grab_focus()
                self._search_entry.select_region(0, -1)
                return True
        if keyval == Gdk.KEY_Escape:
            if self._search_entry.has_focus() or self._search_entry.get_text():
                if self._content_nav.get_visible_page() == self._content_page:
                    self._search_entry.set_text("")
                    return True
        return False

    def _resolve_start_page(self) -> str:
        start = self._config.start_page
        known_cats = {cat.id for cat in self._config.categories}

        if start == "home":
            if self._config.dashboard:
                return "__home__"
        elif start == "all":
            if self._config.ui.show_all_actions:
                return "__all__"
        elif start == "packages":
            if self._config.ui.show_packages and self._config.packages:
                return "__packages__"
        elif start == "history":
            if self._config.ui.show_history:
                return "__history__"
        elif start and start in known_cats:
            return start

        if self._config.dashboard:
            return "__home__"
        if self._config.ui.show_all_actions:
            return "__all__"
        if self._config.categories:
            return self._config.categories[0].id
        if self._config.ui.show_history:
            return "__history__"
        return "__all__"

    def _clear_search_silently(self) -> None:
        self._search_query = ""
        if self._search_entry.get_text():
            self._search_entry.handler_block_by_func(self._on_search_changed)
            try:
                self._search_entry.set_text("")
            finally:
                self._search_entry.handler_unblock_by_func(self._on_search_changed)

    def _apply_ui_visibility(self) -> None:
        ui = self._config.ui
        self._search_entry.set_visible(ui.show_search)
        if not ui.show_search:
            self._clear_search_silently()
        self._layout_btn.set_visible(ui.show_layout_toggle)
        self._reload_btn.set_visible(ui.show_reload_button)

    def _cancel_home_refresh(self) -> None:
        if self._home_refresh_source_id is not None:
            GLib.source_remove(self._home_refresh_source_id)
            self._home_refresh_source_id = None

    def _build_sidebar(self) -> None:
        sidebar_toolbar = Adw.ToolbarView()
        sidebar_header = Adw.HeaderBar()
        sidebar_toolbar.add_top_bar(sidebar_header)

        self._sidebar_list = Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.SINGLE,
            activate_on_single_click=True,
        )
        self._sidebar_list.add_css_class("navigation-sidebar")
        self._sidebar_list.connect("row-selected", self._on_category_selected)
        self._sidebar_list.connect("row-activated", self._on_category_activated)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_child(self._sidebar_list)
        sidebar_toolbar.set_content(scroll)

        sidebar_page = Adw.NavigationPage(title="Розділи", child=sidebar_toolbar)
        self._split_view.set_sidebar(sidebar_page)

    def _build_content(self) -> None:
        content_toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self._search_entry = Gtk.SearchEntry(
            placeholder_text="Пошук…",
            tooltip_text="Пошук (Ctrl+F)",
            width_request=240,
        )
        self._search_entry.connect("search-changed", self._on_search_changed)
        self._search_entry.connect("stop-search", self._on_search_stopped)
        header.set_title_widget(self._search_entry)

        self._layout_btn = Gtk.Button(
            icon_name="view-list-symbolic" if self._layout_mode == "grid" else "view-grid-symbolic",
            tooltip_text="Змінити вигляд (сітка / список)",
        )
        self._layout_btn.connect("clicked", self._toggle_layout)
        header.pack_end(self._layout_btn)

        self._reload_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Перезавантажити дії")
        self._reload_btn.connect("clicked", self._reload_config)
        header.pack_end(self._reload_btn)

        content_toolbar.add_top_bar(header)

        self._content_scroll = Gtk.ScrolledWindow(
            hexpand=True,
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        self._content_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
            margin_top=20,
            margin_bottom=20,
            margin_start=20,
            margin_end=20,
        )
        self._content_scroll.set_child(self._content_box)
        content_toolbar.set_content(self._content_scroll)

        self._content_page = Adw.NavigationPage(title=self._config.title, child=content_toolbar)
        self._content_nav = Adw.NavigationView()
        self._content_nav.add(self._content_page)
        self._content_nav.connect("popped", self._on_content_nav_popped)
        self._content_wrapper = Adw.NavigationPage(title=self._config.title, child=self._content_nav)
        self._split_view.set_content(self._content_wrapper)

    def _on_content_nav_popped(self, _nav: Adw.NavigationView, page: Adw.NavigationPage) -> None:
        if page.get_tag() == "package-detail":
            self._active_pkg_detail_id = None
            self._pkg_detail_refs = None

    def _make_sidebar_row(self, item_id: str, title: str, icon_name: str) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.item_id = item_id  # type: ignore[attr-defined]
        box = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
        box.append(Gtk.Image.new_from_icon_name(icon_name))
        box.append(Gtk.Label(label=title, xalign=0))
        row.set_child(box)
        return row

    def _populate_sidebar(self) -> None:
        while (child := self._sidebar_list.get_first_child()) is not None:
            self._sidebar_list.remove(child)

        first_row: Gtk.ListBoxRow | None = None
        selected_row: Gtk.ListBoxRow | None = None

        def _append_row(item_id: str, title: str, icon_name: str) -> None:
            nonlocal first_row, selected_row
            row = self._make_sidebar_row(item_id, title, icon_name)
            self._sidebar_list.append(row)
            if first_row is None:
                first_row = row
            if item_id == self._selected_category:
                selected_row = row

        if self._config.dashboard:
            _append_row("__home__", "Головна", "go-home-symbolic")

        if self._config.ui.show_all_actions:
            _append_row("__all__", "Усі дії", "view-app-grid-symbolic")

        if self._config.ui.show_packages and self._config.packages:
            _append_row("__packages__", "Програми", "system-software-install-symbolic")

        for cat in self._config.categories:
            _append_row(cat.id, cat.title, cat.icon)

        if self._config.ui.show_history:
            _append_row("__history__", "Історія запусків", "document-open-recent-symbolic")

        target_row = selected_row or first_row
        if target_row is not None:
            self._selected_category = getattr(target_row, "item_id", self._selected_category)
            self._sidebar_list.select_row(target_row)

    def _render_current_view(self) -> None:
        self._cancel_home_refresh()
        if self._selected_category == "__home__":
            if self._search_query:
                self._render_global_search()
            else:
                self._render_home()
        elif self._selected_category == "__packages__":
            if not self._pkg_resolved_once:
                self._pkg_resolved_once = True
                self._pkg_manager.resolve_all()
            self._render_packages()
        elif self._selected_category == "__history__":
            self._render_history()
        else:
            self._render_actions()

    def _activate_category_row(self, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        self._content_nav.pop_to_page(self._content_page)
        category_id = getattr(row, "item_id", "__all__")
        if category_id != self._selected_category:
            self._selected_category = category_id
            self._clear_search_silently()
            self._render_current_view()

    def _on_category_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        self._activate_category_row(row)

    def _on_category_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        self._activate_category_row(row)

    def _on_search_stopped(self, entry: Gtk.SearchEntry) -> None:
        if entry.get_text():
            entry.set_text("")

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_query = entry.get_text().strip().lower()
        if self._selected_category == "__home__":
            if self._search_query:
                self._render_global_search()
            else:
                self._render_home()
        elif self._selected_category == "__packages__":
            self._render_packages()
        elif self._selected_category == "__history__":
            self._render_history()
        else:
            self._render_actions()

    def _toggle_layout(self, *_args: object) -> None:
        self._layout_mode = "list" if self._layout_mode == "grid" else "grid"
        self._layout_btn.set_icon_name(
            "view-list-symbolic" if self._layout_mode == "grid" else "view-grid-symbolic"
        )
        if self._selected_category == "__home__":
            if self._search_query:
                self._render_global_search()
        elif self._selected_category == "__packages__":
            self._render_packages()
        elif self._selected_category != "__history__":
            self._render_actions()

    def _clear_content(self) -> None:
        while (child := self._content_box.get_first_child()) is not None:
            self._content_box.remove(child)

    def _filtered_actions(self) -> list[ActionSpec]:
        candidates = (
            self._config.actions
            if self._selected_category == "__all__"
            else [a for a in self._config.actions if a.category == self._selected_category]
        )
        return filter_actions(candidates, self._search_query, self._config.categories)

    def _append_actions_section(self, actions: list[ActionSpec], title: str) -> None:
        if self._layout_mode == "list":
            group = Adw.PreferencesGroup(title=title)
            for action in actions:
                row = Adw.ActionRow(title=action.title, subtitle=action.description, activatable=True)
                row.add_prefix(_build_action_icon(action, pixel_size=24))
                if action.id in self._action_statuses:
                    status_text, ok = self._action_statuses[action.id]
                    status_lbl = Gtk.Label(label=status_text, valign=Gtk.Align.CENTER)
                    status_lbl.add_css_class("caption")
                    status_lbl.add_css_class("success" if ok else "error")
                    row.add_suffix(status_lbl)
                if action.task_type == "page":
                    suffix_icon = "go-next-symbolic"
                    tooltip = "Відкрити задачу"
                elif action.url:
                    suffix_icon = "adw-external-link-symbolic"
                    tooltip = "Відкрити посилання"
                else:
                    suffix_icon = "media-playback-start-symbolic"
                    tooltip = "Запустити одразу"
                indicator = Gtk.Image.new_from_icon_name(suffix_icon)
                indicator.set_tooltip_text(tooltip)
                indicator.add_css_class("dim-label")
                row.add_suffix(indicator)
                row.connect("activated", lambda _r, a=action: self._trigger_action(a))
                group.add(row)
            self._content_box.append(group)
            return

        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("title-4")
        self._content_box.append(heading)

        flow = Gtk.FlowBox(
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.START,
            hexpand=True,
            max_children_per_line=self._config.grid.max_columns,
            min_children_per_line=self._config.grid.min_columns,
            row_spacing=12,
            column_spacing=12,
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
        )
        for action in actions:
            flow.append(self._build_action_card(action))
        self._content_box.append(flow)

    def _render_actions(self) -> None:
        self._clear_content()
        actions = self._filtered_actions()

        if not actions:
            status = Adw.StatusPage(
                icon_name="system-search-symbolic",
                title="Дій не знайдено",
                description="Додайте підтеки з action.yaml у теку actions або змініть запит пошуку.",
            )
            self._content_box.append(status)
            return

        if self._layout_mode == "list":
            self._append_actions_section(actions, "Доступні дії")
            return

        flow = Gtk.FlowBox(
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.START,
            hexpand=True,
            max_children_per_line=self._config.grid.max_columns,
            min_children_per_line=self._config.grid.min_columns,
            row_spacing=12,
            column_spacing=12,
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
        )
        for action in actions:
            flow.append(self._build_action_card(action))
        self._content_box.append(flow)

    def _render_global_search(self) -> None:
        self._clear_content()
        self._cancel_home_refresh()

        actions = filter_actions(self._config.actions, self._search_query, self._config.categories)
        packages: list[PackageItemSpec] = []
        if self._config.ui.show_packages and self._config.packages:
            packages = filter_packages(self._config.packages, self._search_query)

        if not actions and not packages:
            self._content_box.append(
                Adw.StatusPage(
                    icon_name="system-search-symbolic",
                    title="Нічого не знайдено",
                    description="Спробуйте інший запит пошуку.",
                )
            )
            return

        header_lbl = Gtk.Label(label="Результати пошуку", xalign=0)
        header_lbl.add_css_class("title-2")
        self._content_box.append(header_lbl)

        if actions:
            self._append_actions_section(actions, "Дії")

        if packages:
            statuses = self._pkg_statuses or self._pkg_manager.get_statuses()
            if self._layout_mode == "list":
                group = Adw.PreferencesGroup(title="Програми")
                for pkg in packages:
                    st = statuses.get(pkg.id, PackageStatus(apt_name=pkg.id))
                    row_subtitle = pkg.description
                    if st.state == PackageState.ERROR and st.error_message:
                        row_subtitle = f"Помилка: {st.error_message}"
                    elif st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK):
                        pct = f" ({st.progress_percent}%)" if 0 <= st.progress_percent <= 100 else ""
                        row_subtitle = f"{st.status_message}{pct}"

                    row = Adw.ActionRow(title=pkg.title, subtitle=row_subtitle, activatable=True)
                    icon_img = Gtk.Image.new_from_icon_name(pkg.icon)
                    icon_img.set_pixel_size(24)
                    row.add_prefix(icon_img)

                    badge_text, badge_css = self._format_package_badge(st)
                    if badge_text:
                        lbl = Gtk.Label(
                            label=badge_text,
                            valign=Gtk.Align.CENTER,
                            ellipsize=Pango.EllipsizeMode.END,
                            max_width_chars=24,
                        )
                        lbl.add_css_class("caption")
                        if badge_css:
                            lbl.add_css_class(badge_css)
                        row.add_suffix(lbl)

                    chevron = Gtk.Image.new_from_icon_name("go-next-symbolic")
                    chevron.add_css_class("dim-label")
                    row.add_suffix(chevron)
                    row.connect("activated", lambda _r, p=pkg: self._open_package_details(p))
                    group.add(row)
                self._content_box.append(group)
            else:
                pkg_heading = Gtk.Label(label="Програми", xalign=0)
                pkg_heading.add_css_class("title-4")
                self._content_box.append(pkg_heading)

                flow = Gtk.FlowBox(
                    halign=Gtk.Align.FILL,
                    valign=Gtk.Align.START,
                    hexpand=True,
                    max_children_per_line=self._config.grid.max_columns,
                    min_children_per_line=self._config.grid.min_columns,
                    row_spacing=12,
                    column_spacing=12,
                    selection_mode=Gtk.SelectionMode.NONE,
                    homogeneous=True,
                )
                for pkg in packages:
                    st = statuses.get(pkg.id, PackageStatus(apt_name=pkg.id))
                    flow.append(self._build_package_card(pkg, st))
                self._content_box.append(flow)

    def _build_action_card(self, action: ActionSpec) -> Gtk.Widget:
        card = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=14,
            margin_bottom=12,
            margin_start=12,
            margin_end=12,
            valign=Gtk.Align.FILL,
            hexpand=True,
        )

        # Compact top bar for badges (elevate / task type)
        badge_row = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        if action.elevate:
            lock_icon = Gtk.Image.new_from_icon_name("channel-secure-symbolic")
            tooltip_elevate = (
                "Права адміністратора без пароля (Polkit-хелпер)"
                if action.elevate == "polkit"
                else "Потрібні права адміністратора (pkexec)"
            )
            lock_icon.set_tooltip_text(tooltip_elevate)
            lock_icon.add_css_class("dim-label")
            badge_row.append(lock_icon)
        if action.task_type == "page":
            type_icon_name = "go-next-symbolic"
            type_tooltip = "Відкрити задачу"
        elif action.url:
            type_icon_name = "adw-external-link-symbolic"
            type_tooltip = "Відкрити сайт"
        else:
            type_icon_name = "media-playback-start-symbolic"
            type_tooltip = "Запустити одразу"
        type_icon = Gtk.Image.new_from_icon_name(type_icon_name)
        type_icon.set_tooltip_text(type_tooltip)
        type_icon.add_css_class("dim-label")
        badge_row.append(type_icon)
        card.append(badge_row)

        icon = _build_action_icon(action, pixel_size=40)
        icon.set_halign(Gtk.Align.CENTER)
        card.append(icon)

        title_lbl = Gtk.Label(
            label=action.title,
            halign=Gtk.Align.CENTER,
            justify=Gtk.Justification.CENTER,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            lines=2,
            max_width_chars=20,
            ellipsize=Pango.EllipsizeMode.END,
        )
        title_lbl.add_css_class("heading")
        card.append(title_lbl)

        if action.description:
            desc = Gtk.Label(
                label=action.description,
                halign=Gtk.Align.CENTER,
                justify=Gtk.Justification.CENTER,
                wrap=True,
                wrap_mode=Pango.WrapMode.WORD_CHAR,
                lines=2,
                max_width_chars=24,
                ellipsize=Pango.EllipsizeMode.END,
                vexpand=True,
                valign=Gtk.Align.START,
            )
            desc.add_css_class("dim-label")
            desc.add_css_class("caption")
            card.append(desc)

        status_lbl = Gtk.Label(
            label=" ",
            halign=Gtk.Align.CENTER,
            max_width_chars=24,
            lines=1,
            ellipsize=Pango.EllipsizeMode.END,
            valign=Gtk.Align.END,
        )
        status_lbl.add_css_class("caption")
        if action.id in self._action_statuses:
            status_text, ok = self._action_statuses[action.id]
            status_lbl.set_label(status_text)
            status_lbl.add_css_class("success" if ok else "error")
        else:
            status_lbl.set_opacity(0.0)
        card.append(status_lbl)

        btn = Gtk.Button(child=card, width_request=170, height_request=165, hexpand=True)
        btn.add_css_class("card")
        btn.connect("clicked", lambda _b, a=action: self._trigger_action(a))
        return btn

    def _render_home(self) -> None:
        self._clear_content()
        self._cancel_home_refresh()
        self._home_generation += 1
        generation = self._home_generation

        if not self._config.dashboard:
            self._content_box.append(
                Adw.StatusPage(
                    icon_name="go-home-symbolic",
                    title="Головна сторінка порожня",
                    description="Додайте елементи у dashboard.yaml, щоб бачити стан системи.",
                )
            )
            return

        header_box = Gtk.Box(spacing=12)
        title_lbl = Gtk.Label(label="Стан системи", xalign=0, hexpand=True)
        title_lbl.add_css_class("title-2")
        header_box.append(title_lbl)

        refresh_btn = Gtk.Button(label="Оновити", icon_name="view-refresh-symbolic")
        refresh_btn.connect("clicked", lambda _b: self._render_home())
        header_box.append(refresh_btn)
        self._content_box.append(header_box)

        items = self._config.dashboard

        flow = Gtk.FlowBox(
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.START,
            hexpand=True,
            max_children_per_line=self._config.grid.max_columns,
            min_children_per_line=self._config.grid.min_columns,
            row_spacing=12,
            column_spacing=12,
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
        )
        for item in items:
            flow.append(self._build_dashboard_card(item, generation))
        self._content_box.append(flow)

        refresh_sec = self._config.dashboard_auto_refresh_sec
        if refresh_sec > 0:
            self._home_refresh_source_id = GLib.timeout_add_seconds(
                refresh_sec,
                self._on_home_auto_refresh,
            )

    def _on_home_auto_refresh(self) -> bool:
        self._home_refresh_source_id = None
        if self._selected_category == "__home__":
            self._render_home()
        return False

    def _on_dashboard_card_clicked(self, item: DashboardItemSpec) -> None:
        if not item.click_action:
            return
        target = next((a for a in self._config.actions if a.id == item.click_action), None)
        if target is None:
            self._toast_overlay.add_toast(
                Adw.Toast(title=f"Дію «{item.click_action}» не знайдено")
            )
            return
        self._trigger_action(target)

    def _build_dashboard_card(self, item: DashboardItemSpec, generation: int) -> Gtk.Widget:
        card = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            margin_top=8,
            margin_bottom=8,
            margin_start=12,
            margin_end=12,
            valign=Gtk.Align.FILL,
            hexpand=True,
        )

        top_row = Gtk.Box(spacing=8)
        icon = Gtk.Image.new_from_icon_name(item.icon)
        icon.set_pixel_size(20)
        icon.set_valign(Gtk.Align.START)
        top_row.append(icon)

        title_lbl = Gtk.Label(
            label=item.title,
            xalign=0,
            hexpand=True,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            lines=2,
            max_width_chars=22,
            ellipsize=Pango.EllipsizeMode.END,
        )
        title_lbl.add_css_class("heading")
        top_row.append(title_lbl)

        spinner = Gtk.Spinner(spinning=True, valign=Gtk.Align.START)
        top_row.append(spinner)
        card.append(top_row)

        if item.service and item.show_service_name:
            svc_lbl = Gtk.Label(
                label=item.service,
                xalign=0,
                max_width_chars=26,
                ellipsize=Pango.EllipsizeMode.END,
            )
            svc_lbl.add_css_class("caption")
            svc_lbl.add_css_class("dim-label")
            card.append(svc_lbl)

        value_lbl = Gtk.Label(
            label="Перевірка…",
            xalign=0,
            yalign=1,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            lines=2,
            max_width_chars=26,
            ellipsize=Pango.EllipsizeMode.END,
            vexpand=True,
            valign=Gtk.Align.END,
        )
        value_lbl.add_css_class("dim-label")
        card.append(value_lbl)

        if item.click_action:
            state_box: Gtk.Widget = Gtk.Button(
                child=card,
                width_request=185,
                height_request=84,
                hexpand=True,
            )
            state_box.connect("clicked", lambda _b, it=item: self._on_dashboard_card_clicked(it))
        else:
            state_box = Adw.Bin(child=card, width_request=185, height_request=84, hexpand=True)
        state_box.add_css_class("card")

        self._probe_dashboard_item(item, generation, spinner, value_lbl, state_box)
        return state_box

    def _probe_dashboard_item(
        self,
        item: DashboardItemSpec,
        generation: int,
        spinner: Gtk.Spinner,
        value_lbl: Gtk.Label,
        card_widget: Gtk.Widget,
    ) -> None:
        def _worker() -> None:
            text, ok = run_dashboard_probe(item)

            def _apply() -> bool:
                if generation != self._home_generation:
                    return False
                spinner.stop()
                spinner.set_visible(False)
                value_lbl.remove_css_class("dim-label")
                value_lbl.set_text(text)
                card_widget.set_tooltip_text(f"{item.title}\n{text}")
                if item.service or item.ok_values is not None:
                    value_lbl.add_css_class("success" if ok else "error")
                elif not ok:
                    value_lbl.add_css_class("warning")
                else:
                    value_lbl.add_css_class("monospace")
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_history(self) -> None:
        self._clear_content()
        records = load_history(limit=50)
        if not records:
            self._content_box.append(
                Adw.StatusPage(
                    icon_name="document-open-recent-symbolic",
                    title="Історія порожня",
                    description="Тут з'являться результати запущених дій.",
                )
            )
            return

        if self._search_query:
            records = filter_history(records, self._search_query)
            if not records:
                self._content_box.append(
                    Adw.StatusPage(
                        icon_name="system-search-symbolic",
                        title="Записів не знайдено",
                        description="Змініть пошуковий запит.",
                    )
                )
                return

        group = Adw.PreferencesGroup(title="Останні запуски")
        for rec in records:
            status_text = "Скасовано" if rec.cancelled else f"Код {rec.exit_code}"
            row = Adw.ActionRow(
                title=rec.action_title,
                subtitle=f"{rec.timestamp} • {status_text} • {rec.duration_sec} с",
            )
            icon_name = "emblem-ok-symbolic" if rec.exit_code == 0 else "dialog-warning-symbolic"
            row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
            view_btn = Gtk.Button(icon_name="utilities-terminal-symbolic", valign=Gtk.Align.CENTER)
            view_btn.add_css_class("flat")
            view_btn.connect("clicked", lambda _b, r=rec: self._show_history_output(r))
            row.add_suffix(view_btn)
            row.set_activatable_widget(view_btn)
            group.add(row)
        self._content_box.append(group)

    def _show_history_output(self, record: ExecutionResult) -> None:
        safe_name = f"{record.action_id.replace(':', '_')}.txt"
        dlg = ExecutionDialog(
            title=record.action_title,
            task=None,
            allow_save=True,
            default_filename=safe_name,
        )
        dlg.set_result(record)
        dlg.present(self)

    def _trigger_action(self, action: ActionSpec) -> None:
        if action.task_type == "page":
            self._open_task_page(action)
            return
        self._confirm_and_execute(action, {})

    def _confirm_and_execute(self, action: ActionSpec, values: dict[str, Any]) -> None:
        if action.confirm:
            show_confirm_dialog(self, action, lambda: self._execute_action(action, values))
        else:
            self._execute_action(action, values)

    def _open_task_page(self, action: ActionSpec) -> None:
        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(Adw.HeaderBar())

        scroll = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        clamp = Adw.Clamp(maximum_size=720)
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=20,
            margin_top=24,
            margin_bottom=24,
            margin_start=20,
            margin_end=20,
        )

        header_box = Gtk.Box(spacing=16)
        header_box.append(_build_action_icon(action, pixel_size=48))
        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        title_lbl = Gtk.Label(label=action.title, xalign=0, wrap=True)
        title_lbl.add_css_class("title-2")
        title_col.append(title_lbl)
        if action.description:
            desc_lbl = Gtk.Label(label=action.description, xalign=0, wrap=True)
            desc_lbl.add_css_class("dim-label")
            title_col.append(desc_lbl)
        header_box.append(title_col)
        if action.elevate:
            lock_icon = Gtk.Image.new_from_icon_name("channel-secure-symbolic")
            tooltip_elevate = (
                "Права адміністратора без пароля (Polkit-хелпер)"
                if action.elevate == "polkit"
                else "Потрібні права адміністратора (pkexec)"
            )
            lock_icon.set_tooltip_text(tooltip_elevate)
            header_box.append(lock_icon)
        box.append(header_box)

        form = ArgumentForm(action.arguments)
        if action.arguments:
            box.append(form)

        buttons_box = Gtk.Box(spacing=10, halign=Gtk.Align.END)
        if action.buttons:
            for btn_spec in action.buttons:
                btn = self._build_page_button(action, btn_spec, form)
                buttons_box.append(btn)
        else:
            run_btn = Gtk.Button(label="Виконати")
            run_btn.add_css_class("suggested-action")
            run_btn.add_css_class("pill")
            run_btn.connect("clicked", lambda _b: self._submit_page_action(action, form))
            buttons_box.append(run_btn)
        box.append(buttons_box)

        page_status_lbl = Gtk.Label(xalign=0, wrap=True)
        page_status_lbl.add_css_class("caption")
        if action.id in self._action_statuses:
            status_text, ok = self._action_statuses[action.id]
            page_status_lbl.set_text(f"Останній запуск: {status_text}")
            page_status_lbl.add_css_class("success" if ok else "error")
        else:
            page_status_lbl.set_visible(False)
        box.append(page_status_lbl)
        self._active_page_status_lbl = page_status_lbl

        clamp.set_child(box)
        scroll.set_child(clamp)
        toolbar_view.set_content(scroll)

        page = Adw.NavigationPage(title=action.title, child=toolbar_view)
        self._content_nav.push(page)

    def _build_page_button(
        self,
        parent_action: ActionSpec,
        btn_spec: ActionButtonSpec,
        form: ArgumentForm,
    ) -> Gtk.Button:
        if btn_spec.icon:
            content = Adw.ButtonContent(icon_name=btn_spec.icon, label=btn_spec.title)
            btn = Gtk.Button(child=content)
        else:
            btn = Gtk.Button(label=btn_spec.title)

        btn.add_css_class("pill")
        if btn_spec.style == "suggested":
            btn.add_css_class("suggested-action")
        elif btn_spec.style == "destructive":
            btn.add_css_class("destructive-action")

        target_action = parent_action.resolve_button_action(btn_spec)
        btn.connect("clicked", lambda _b: self._submit_page_action(target_action, form))
        return btn

    def _submit_page_action(self, action: ActionSpec, form: ArgumentForm) -> None:
        values = form.collect_values()
        if values is None:
            return
        self._confirm_and_execute(action, values)

    @staticmethod
    def _format_action_status(action: ActionSpec, result: ExecutionResult) -> tuple[str, bool]:
        if result.cancelled:
            return "Скасовано", False
        if result.exit_code == 0:
            return action.success_message or "Виконано", True
        return action.error_message or f"Помилка (код {result.exit_code})", False

    def _execute_action(self, action: ActionSpec, values: dict[str, Any]) -> None:
        exec_dialog: ExecutionDialog | None = None

        def _on_output(line: str) -> None:
            if exec_dialog is not None:
                GLib.idle_add(exec_dialog.append_line, line)

        def _on_finished(result: ExecutionResult) -> None:
            def _update_ui() -> bool:
                status_text, ok = self._format_action_status(action, result)
                self._status_generation += 1
                token = self._status_generation
                keys = [action.id]
                if ":" in action.id:
                    keys.append(action.id.split(":", 1)[0])

                for key in keys:
                    self._action_statuses[key] = (status_text, ok)
                    self._action_status_tokens[key] = token

                page_lbl = self._active_page_status_lbl
                if page_lbl is not None:
                    page_lbl.set_text(f"Статус: {status_text}")
                    page_lbl.remove_css_class("success")
                    page_lbl.remove_css_class("error")
                    page_lbl.add_css_class("success" if ok else "error")
                    page_lbl.set_visible(True)

                if self._selected_category not in ("__home__", "__history__"):
                    self._render_actions()

                def _clear_status() -> bool:
                    changed = False
                    for key in keys:
                        if self._action_status_tokens.get(key) == token:
                            self._action_statuses.pop(key, None)
                            self._action_status_tokens.pop(key, None)
                            changed = True
                    if changed:
                        if page_lbl is not None and page_lbl == self._active_page_status_lbl:
                            page_lbl.set_visible(False)
                        if self._selected_category not in ("__home__", "__history__"):
                            self._render_actions()
                    return False

                duration_sec = self._config.status_duration_sec
                if duration_sec > 0:
                    GLib.timeout_add_seconds(duration_sec, _clear_status)

                if exec_dialog is not None:
                    exec_dialog.set_result(result)
                return False

            GLib.idle_add(_update_ui)

        task = RunningTask(action, values, on_output=_on_output, on_finished=_on_finished)
        if action.output == "dialog":
            safe_name = f"{action.id.replace(':', '_')}.txt"
            exec_dialog = ExecutionDialog(
                title=action.title,
                task=task,
                allow_save=action.save_to_file,
                default_filename=safe_name,
            )
            exec_dialog.present(self)

        task.start()

    def _on_packages_state_changed(self, statuses: dict[str, PackageStatus]) -> None:
        def _apply() -> bool:
            self._pkg_statuses = statuses
            if self._selected_category == "__packages__":
                self._render_packages()
            if self._active_pkg_detail_id is not None:
                self._update_package_detail_view(self._active_pkg_detail_id)
            return False

        GLib.idle_add(_apply)

    def _on_packages_event(self, _level: str, _message: str) -> None:
        # Package status, errors, and progress are shown inline instead of bottom toast popups.
        return

    def _on_package_completed(self, report: PackageExecutionReport) -> None:
        pkg_spec = next((p for p in self._config.packages if p.id == report.apt_name), None)
        title = pkg_spec.title if pkg_spec is not None else report.apt_name
        if report.kind == "install":
            verb = "Встановлення"
            done_verb = "встановлено"
        elif report.kind == "update":
            verb = "Оновлення"
            done_verb = "оновлено"
        else:
            verb = "Видалення"
            done_verb = "видалено"

        cmd_display = f"packagekit {report.kind} {report.apt_name}"
        timestamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

        pkg_label = (
            f"{report.apt_name} ({report.target_pk_id})"
            if report.target_pk_id
            else report.apt_name
        )
        summary_lines = [
            f"Операція: {verb} ({title})",
            f"Пакет: {pkg_label}",
        ]
        if report.kind == "update" and (report.from_version or report.to_version):
            summary_lines.append(
                f"Версія: {report.from_version or '?'} → {report.to_version or '?'}"
            )
        elif report.kind == "install" and report.to_version:
            summary_lines.append(f"Версія: {report.to_version}")
        elif report.kind == "remove" and report.from_version:
            summary_lines.append(f"Видалено версію: {report.from_version}")

        if report.ok:
            status_text = f"Успішно ({done_verb})"
        elif report.cancelled:
            status_text = "Скасовано"
        else:
            status_text = f"Помилка: {report.message or 'Помилка транзакції PackageKit.'}"

        summary_lines.append(f"Статус: {status_text}")
        summary_lines.append(f"Тривалість: {report.duration_sec} с")

        if report.log_text:
            output = "\n".join(summary_lines) + "\n\n--- Журнал виконання ---\n" + report.log_text
        else:
            output = "\n".join(summary_lines)

        append_history(
            ExecutionResult(
                action_id=f"pkg:{report.kind}:{report.apt_name}",
                action_title=f"{verb}: {title}",
                command_display=cmd_display,
                exit_code=0 if report.ok else 1,
                output=output,
                duration_sec=report.duration_sec,
                timestamp=timestamp,
                cancelled=report.cancelled,
            )
        )

    def _filtered_packages(self) -> list[PackageItemSpec]:
        return filter_packages(self._config.packages, self._search_query)

    def _confirm_and_remove_package(self, pkg: PackageItemSpec) -> None:
        dialog = Adw.AlertDialog(
            heading=f"Видалити «{pkg.title}»?",
            body=f"Пакет «{pkg.id}» буде видалено з системи.",
        )
        dialog.add_response("cancel", "Скасувати")
        dialog.add_response("remove", "Видалити")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def _on_response(_dlg: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._pkg_manager.enqueue_remove(pkg.id)

        dialog.connect("response", _on_response)
        dialog.present(self)

    def _build_package_controls(self, pkg: PackageItemSpec, status: PackageStatus) -> Gtk.Widget:
        box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        is_active = status.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK)

        if is_active:
            cancel_btn = Gtk.Button(label="Скасувати", valign=Gtk.Align.CENTER)
            cancel_btn.connect("clicked", lambda _b, name=pkg.id: self._pkg_manager.cancel(name))
            box.append(cancel_btn)
            return box

        if status.state == PackageState.INSTALLED:
            if pkg.allow_remove:
                rm_btn = Gtk.Button(label="Видалити", valign=Gtk.Align.CENTER)
                rm_btn.add_css_class("flat")
                rm_btn.add_css_class("error")
                rm_btn.connect("clicked", lambda _b, p=pkg: self._confirm_and_remove_package(p))
                box.append(rm_btn)
            if status.has_update and status.available_pk_id:
                upd_btn = Gtk.Button(label="Оновити", valign=Gtk.Align.CENTER)
                upd_btn.add_css_class("suggested-action")
                upd_btn.connect("clicked", lambda _b, name=pkg.id: self._pkg_manager.enqueue_update(name))
                box.append(upd_btn)
            return box

        if status.state == PackageState.ERROR:
            if status.installed_pk_id:
                if pkg.allow_remove:
                    rm_btn = Gtk.Button(label="Видалити", valign=Gtk.Align.CENTER)
                    rm_btn.add_css_class("flat")
                    rm_btn.add_css_class("error")
                    rm_btn.connect("clicked", lambda _b, p=pkg: self._confirm_and_remove_package(p))
                    box.append(rm_btn)
                if status.has_update and status.available_pk_id:
                    upd_btn = Gtk.Button(label="Оновити", valign=Gtk.Align.CENTER)
                    upd_btn.add_css_class("suggested-action")
                    upd_btn.connect("clicked", lambda _b, name=pkg.id: self._pkg_manager.enqueue_update(name))
                    box.append(upd_btn)
                return box
            if status.available_pk_id:
                retry_btn = Gtk.Button(label="Повторити", valign=Gtk.Align.CENTER)
                retry_btn.add_css_class("suggested-action")
                retry_btn.connect("clicked", lambda _b, name=pkg.id: self._pkg_manager.enqueue_install(name))
                box.append(retry_btn)
                return box
            recheck_btn = Gtk.Button(label="Перевірити знову", valign=Gtk.Align.CENTER)
            recheck_btn.connect("clicked", lambda _b, name=pkg.id: self._pkg_manager.resolve_all([name]))
            box.append(recheck_btn)
            return box

        if status.state == PackageState.AVAILABLE and status.available_pk_id:
            inst_btn = Gtk.Button(label="Встановити", valign=Gtk.Align.CENTER)
            inst_btn.add_css_class("suggested-action")
            inst_btn.connect("clicked", lambda _b, name=pkg.id: self._pkg_manager.enqueue_install(name))
            box.append(inst_btn)
            return box

        return box

    def _render_packages(self) -> None:
        self._clear_content()

        pk_ok, pk_err = self._pkg_backend.is_available()
        if not pk_ok:
            self._content_box.append(
                Adw.StatusPage(
                    icon_name="dialog-error-symbolic",
                    title="PackageKit недоступний",
                    description=pk_err,
                )
            )
            return

        statuses = self._pkg_statuses or self._pkg_manager.get_statuses()
        installed_count = sum(1 for st in statuses.values() if st.state == PackageState.INSTALLED)
        total_count = len(self._config.packages)

        header_row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        heading = Gtk.Label(label="Програми", xalign=0)
        heading.add_css_class("title-2")
        sub_text = (
            "Оновлення списку пакетів…"
            if self._pkg_manager.is_refreshing
            else f"Встановлено: {installed_count} з {total_count}"
        )
        subtitle = Gtk.Label(label=sub_text, xalign=0)
        subtitle.add_css_class("dim-label")
        title_box.append(heading)
        title_box.append(subtitle)
        header_row.append(title_box)

        refresh_btn = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text="Оновити список пакетів із репозиторіїв")
        refresh_btn.set_child(Adw.ButtonContent(icon_name="view-refresh-symbolic", label="Оновити"))
        refresh_btn.set_sensitive(not self._pkg_manager.is_refreshing)
        refresh_btn.connect("clicked", lambda _b: self._pkg_manager.enqueue_refresh())
        header_row.append(refresh_btn)
        self._content_box.append(header_row)

        packages = self._filtered_packages()
        if not packages:
            self._content_box.append(
                Adw.StatusPage(
                    icon_name="system-search-symbolic",
                    title="Програм не знайдено",
                    description="Додайте пакети в packages.yaml або змініть пошуковий запит.",
                )
            )
            return

        if self._layout_mode == "list":
            group = Adw.PreferencesGroup(title="Доступні пакети з репозиторіїв")
            for pkg in packages:
                st = statuses.get(pkg.id, PackageStatus(apt_name=pkg.id))
                row_subtitle = pkg.description
                if st.state == PackageState.ERROR and st.error_message:
                    row_subtitle = f"Помилка: {st.error_message}"
                elif st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK):
                    pct = f" ({st.progress_percent}%)" if 0 <= st.progress_percent <= 100 else ""
                    row_subtitle = f"{st.status_message}{pct}"

                row = Adw.ActionRow(title=pkg.title, subtitle=row_subtitle, activatable=True)
                icon_img = Gtk.Image.new_from_icon_name(pkg.icon)
                icon_img.set_pixel_size(24)
                row.add_prefix(icon_img)

                badge_text, badge_css = self._format_package_badge(st)
                if badge_text:
                    lbl = Gtk.Label(
                        label=badge_text,
                        valign=Gtk.Align.CENTER,
                        ellipsize=Pango.EllipsizeMode.END,
                        max_width_chars=24,
                    )
                    lbl.add_css_class("caption")
                    if badge_css:
                        lbl.add_css_class(badge_css)
                    row.add_suffix(lbl)

                chevron = Gtk.Image.new_from_icon_name("go-next-symbolic")
                chevron.add_css_class("dim-label")
                row.add_suffix(chevron)
                row.connect("activated", lambda _r, p=pkg: self._open_package_details(p))
                group.add(row)
            self._content_box.append(group)
            return

        flow = Gtk.FlowBox(
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.START,
            hexpand=True,
            max_children_per_line=self._config.grid.max_columns,
            min_children_per_line=self._config.grid.min_columns,
            row_spacing=12,
            column_spacing=12,
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
        )
        for pkg in packages:
            st = statuses.get(pkg.id, PackageStatus(apt_name=pkg.id))
            flow.append(self._build_package_card(pkg, st))
        self._content_box.append(flow)

    def _format_package_badge(self, st: PackageStatus, compact: bool = False) -> tuple[str, str]:
        if st.state == PackageState.INSTALLED:
            if st.has_update and st.available_version:
                return f"↑ Є оновлення · {st.available_version}", "accent"
            if compact:
                return f"● {st.installed_version}" if st.installed_version else "●", "success"
            ver = f" · {st.installed_version}" if st.installed_version else ""
            return f"● Встановлено{ver}", "success"
        if st.state == PackageState.AVAILABLE:
            ver = f" · {st.available_version}" if st.available_version else ""
            return f"Доступно{ver}", "dim-label"
        if st.state == PackageState.NOT_FOUND:
            return "Не знайдено", "error"
        if st.state == PackageState.ERROR:
            return "Помилка", "error"
        if st.state == PackageState.WAITING_LOCK:
            return "Очікування apt…", "warning"
        if st.state == PackageState.QUEUED:
            return "В черзі…", "dim-label"
        if st.state == PackageState.RUNNING:
            return "Виконання…", "accent"
        return "Перевірка…", "dim-label"

    def _build_package_card(self, pkg: PackageItemSpec, st: PackageStatus) -> Gtk.Widget:
        card = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=14,
            margin_bottom=12,
            margin_start=12,
            margin_end=12,
            valign=Gtk.Align.FILL,
            hexpand=True,
        )

        # Compact top bar matching action cards
        badge_row = Gtk.Box(spacing=6, hexpand=True)
        if pkg.source == "snap":
            src_lbl = Gtk.Label(label="Snap", halign=Gtk.Align.START, hexpand=True)
            src_lbl.add_css_class("caption")
            src_lbl.add_css_class("dim-label")
            badge_row.append(src_lbl)
        else:
            badge_row.set_halign(Gtk.Align.END)
        type_icon = Gtk.Image.new_from_icon_name("go-next-symbolic")
        type_icon.set_tooltip_text("Відкрити деталі пакету")
        type_icon.add_css_class("dim-label")
        badge_row.append(type_icon)
        card.append(badge_row)

        icon = Gtk.Image.new_from_icon_name(pkg.icon)
        icon.set_pixel_size(40)
        icon.set_halign(Gtk.Align.CENTER)
        card.append(icon)

        title_lbl = Gtk.Label(
            label=pkg.title,
            halign=Gtk.Align.CENTER,
            justify=Gtk.Justification.CENTER,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            lines=2,
            max_width_chars=20,
            ellipsize=Pango.EllipsizeMode.END,
        )
        title_lbl.add_css_class("heading")
        card.append(title_lbl)

        if pkg.description:
            desc = Gtk.Label(
                label=pkg.description,
                halign=Gtk.Align.CENTER,
                justify=Gtk.Justification.CENTER,
                wrap=True,
                wrap_mode=Pango.WrapMode.WORD_CHAR,
                lines=2,
                max_width_chars=24,
                ellipsize=Pango.EllipsizeMode.END,
                vexpand=True,
                valign=Gtk.Align.START,
            )
            desc.add_css_class("dim-label")
            desc.add_css_class("caption")
            card.append(desc)

        is_active = st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK)
        if is_active:
            progress = Gtk.ProgressBar(
                show_text=True,
                can_target=False,
                ellipsize=Pango.EllipsizeMode.END,
                valign=Gtk.Align.END,
            )
            if st.state == PackageState.RUNNING and 0 <= st.progress_percent <= 100:
                progress.set_fraction(st.progress_percent / 100.0)
                progress.set_text(f"{st.status_message} ({st.progress_percent}%)")
            else:
                progress.set_fraction(0.0)
                progress.set_text(st.status_message or "Виконання…")
            card.append(progress)
        else:
            badge_text, badge_css = self._format_package_badge(st, compact=True)
            status_lbl = Gtk.Label(
                label=badge_text or " ",
                halign=Gtk.Align.CENTER,
                max_width_chars=24,
                lines=1,
                ellipsize=Pango.EllipsizeMode.END,
                valign=Gtk.Align.END,
            )
            status_lbl.add_css_class("caption")
            if badge_css:
                status_lbl.add_css_class(badge_css)
            if not badge_text:
                status_lbl.set_opacity(0.0)
            card.append(status_lbl)

        btn = Gtk.Button(child=card, width_request=170, height_request=165, hexpand=True)
        btn.add_css_class("card")
        btn.connect("clicked", lambda _b, p=pkg: self._open_package_details(p))
        return btn

    def _open_package_details(self, pkg: PackageItemSpec) -> None:
        self._active_pkg_detail_id = pkg.id

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(
            hexpand=True,
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        clamp = Adw.Clamp(
            maximum_size=760,
            tightening_threshold=600,
            hexpand=True,
            margin_top=24,
            margin_bottom=24,
            margin_start=20,
            margin_end=20,
        )
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, hexpand=True)
        clamp.set_child(body)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)

        hero = Gtk.Box(spacing=16, valign=Gtk.Align.CENTER, hexpand=True)
        icon = Gtk.Image.new_from_icon_name(pkg.icon)
        icon.set_pixel_size(64)
        hero.append(icon)

        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        title_lbl = Gtk.Label(label=pkg.title, xalign=0, wrap=True)
        title_lbl.add_css_class("title-1")
        subtitle_lbl = Gtk.Label(label=pkg.description or pkg.id, xalign=0, wrap=True)
        subtitle_lbl.add_css_class("dim-label")
        badge_lbl = Gtk.Label(xalign=0)
        badge_lbl.add_css_class("caption")
        hero_text.append(title_lbl)
        hero_text.append(subtitle_lbl)
        hero_text.append(badge_lbl)
        hero.append(hero_text)

        controls_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        hero.append(controls_box)
        body.append(hero)

        status_stack = Gtk.Stack(
            hhomogeneous=True,
            vhomogeneous=True,
            hexpand=True,
            height_request=36,
        )
        status_stack.add_named(Gtk.Box(), "empty")

        progress_bar = Gtk.ProgressBar(
            show_text=True,
            can_target=False,
            ellipsize=Pango.EllipsizeMode.END,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        status_stack.add_named(progress_bar, "progress")

        error_lbl = Gtk.Label(
            xalign=0,
            wrap=True,
            lines=2,
            ellipsize=Pango.EllipsizeMode.END,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        error_lbl.add_css_class("error")
        status_stack.add_named(error_lbl, "error")

        status_stack.set_visible_child_name("empty")
        body.append(status_stack)

        meta_grid = Gtk.Grid(
            column_spacing=24,
            row_spacing=8,
            margin_top=12,
            margin_bottom=12,
            margin_start=14,
            margin_end=14,
        )

        def _add_meta_cell(col: int, row_idx: int, label_text: str) -> Gtk.Label:
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            k = Gtk.Label(label=label_text, xalign=0)
            k.add_css_class("caption")
            k.add_css_class("dim-label")
            v = Gtk.Label(label="—", xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.END)
            cell.append(k)
            cell.append(v)
            meta_grid.attach(cell, col, row_idx, 1, 1)
            return v

        source_label = "Пакет (snap)" if pkg.source == "snap" else "Пакет (apt)"
        pkg_val = _add_meta_cell(0, 0, source_label)
        pkg_val.set_text(pkg.id)
        installed_val = _add_meta_cell(1, 0, "Встановлена версія")
        available_val = _add_meta_cell(2, 0, "Доступна версія")
        size_val = _add_meta_cell(0, 1, "Розмір")
        license_val = _add_meta_cell(1, 1, "Ліцензія")

        url_cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        url_key = Gtk.Label(label="Сайт", xalign=0)
        url_key.add_css_class("caption")
        url_key.add_css_class("dim-label")
        url_val_box = Gtk.Box(halign=Gtk.Align.START)
        url_placeholder = Gtk.Label(label="—", xalign=0)
        url_val_box.append(url_placeholder)
        url_cell.append(url_key)
        url_cell.append(url_val_box)
        meta_grid.attach(url_cell, 2, 1, 1, 1)

        if pkg.source == "snap" and pkg.channel:
            channel_val = _add_meta_cell(0, 2, "Канал")
            channel_val.set_text(pkg.channel)

        meta_frame = Gtk.Frame(child=meta_grid)
        meta_frame.add_css_class("card")
        body.append(meta_frame)

        desc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False)
        desc_heading = Gtk.Label(label="Опис", xalign=0)
        desc_heading.add_css_class("heading")
        desc_body = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
        desc_body.add_css_class("dim-label")
        desc_box.append(desc_heading)
        desc_box.append(desc_body)
        body.append(desc_box)

        log_buffer = Gtk.TextBuffer()
        log_view = Gtk.TextView(
            buffer=log_buffer,
            editable=False,
            cursor_visible=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            left_margin=10,
            right_margin=10,
            top_margin=8,
            bottom_margin=8,
        )
        log_view.add_css_class("monospace")
        log_scroll = Gtk.ScrolledWindow(
            min_content_height=180,
            max_content_height=360,
            propagate_natural_height=True,
        )
        log_scroll.set_child(log_view)
        log_frame = Gtk.Frame(child=log_scroll, margin_top=8)

        expander = Gtk.Expander(label="Деталі (журнал виконання)", expanded=False)
        expander.set_child(log_frame)
        body.append(expander)

        self._pkg_detail_refs = {
            "pkg": pkg,
            "badge_lbl": badge_lbl,
            "controls_box": controls_box,
            "status_stack": status_stack,
            "progress_bar": progress_bar,
            "error_lbl": error_lbl,
            "installed_val": installed_val,
            "available_val": available_val,
            "size_val": size_val,
            "license_val": license_val,
            "url_val_box": url_val_box,
            "desc_box": desc_box,
            "desc_body": desc_body,
            "log_buffer": log_buffer,
            "log_view": log_view,
            "expander": expander,
            "details_loaded": False,
            "details_loading": False,
        }
        self._update_package_detail_view(pkg.id)

        page = Adw.NavigationPage(title=pkg.title, tag="package-detail", child=toolbar)
        self._content_nav.push(page)

    def _maybe_fetch_package_details(self, apt_name: str, st: PackageStatus) -> None:
        refs = self._pkg_detail_refs
        if refs is None or refs["pkg"].id != apt_name:
            return
        if refs["details_loaded"] or refs["details_loading"]:
            return
        if not (st.available_pk_id or st.installed_pk_id):
            return
        refs["details_loading"] = True
        self._pkg_manager.fetch_details(
            apt_name,
            lambda d, name=apt_name: GLib.idle_add(self._apply_package_details_meta, name, d),
        )

    def _apply_package_details_meta(self, apt_name: str, details: PackageDetails | None) -> bool:
        refs = self._pkg_detail_refs
        if refs is None or refs["pkg"].id != apt_name:
            return False
        refs["details_loading"] = False
        if details is None:
            return False
        refs["details_loaded"] = True

        size_bytes = details.size_bytes or details.download_size_bytes
        refs["size_val"].set_text(format_bytes(size_bytes) or "—")
        refs["license_val"].set_text(details.license or "—")

        url_box: Gtk.Box = refs["url_val_box"]
        while (child := url_box.get_first_child()) is not None:
            url_box.remove(child)
        if details.url:
            link = Gtk.LinkButton(uri=details.url, label="Відкрити")
            link.set_margin_start(-8)
            url_box.append(link)
        else:
            url_box.append(Gtk.Label(label="—", xalign=0))

        desc_text = details.description or details.summary
        if desc_text:
            refs["desc_body"].set_text(desc_text)
            refs["desc_box"].set_visible(True)
        return False

    def _update_package_detail_view(self, apt_name: str) -> None:
        refs = self._pkg_detail_refs
        if refs is None or refs["pkg"].id != apt_name:
            return

        pkg: PackageItemSpec = refs["pkg"]
        statuses = self._pkg_statuses or self._pkg_manager.get_statuses()
        st = statuses.get(apt_name, PackageStatus(apt_name=apt_name))
        self._maybe_fetch_package_details(apt_name, st)

        badge_text, badge_css = self._format_package_badge(st)
        badge_lbl: Gtk.Label = refs["badge_lbl"]
        badge_lbl.set_text(badge_text)
        for cls in ("success", "accent", "warning", "error", "dim-label"):
            badge_lbl.remove_css_class(cls)
        if badge_css:
            badge_lbl.add_css_class(badge_css)

        controls_box: Gtk.Box = refs["controls_box"]
        while (child := controls_box.get_first_child()) is not None:
            controls_box.remove(child)
        controls_box.append(self._build_package_controls(pkg, st))

        status_stack: Gtk.Stack = refs["status_stack"]
        progress_bar: Gtk.ProgressBar = refs["progress_bar"]
        error_lbl: Gtk.Label = refs["error_lbl"]
        is_active = st.state in (PackageState.QUEUED, PackageState.RUNNING, PackageState.WAITING_LOCK)
        if is_active:
            if st.state == PackageState.RUNNING and 0 <= st.progress_percent <= 100:
                progress_bar.set_fraction(st.progress_percent / 100.0)
                progress_bar.set_text(f"{st.status_message} ({st.progress_percent}%)")
            else:
                progress_bar.set_fraction(0.0)
                progress_bar.set_text(st.status_message or "Виконання…")
            status_stack.set_visible_child_name("progress")
        elif st.state == PackageState.ERROR and st.error_message:
            error_lbl.set_text(f"Помилка: {st.error_message}")
            status_stack.set_visible_child_name("error")
        else:
            status_stack.set_visible_child_name("empty")

        refs["installed_val"].set_text(st.installed_version or "—")
        refs["available_val"].set_text(st.available_version or "—")

        log_text = self._pkg_manager.get_log(apt_name)
        log_buffer: Gtk.TextBuffer = refs["log_buffer"]
        if not log_text:
            log_text = "Журнал порожній. Натисніть «Встановити», «Оновити» або «Видалити», щоб побачити процес."
        log_buffer.set_text(log_text)
        end_iter = log_buffer.get_end_iter()
        refs["log_view"].scroll_to_iter(end_iter, 0.0, False, 0.0, 1.0)

    def _reload_config(self, *_args: object) -> None:
        if self._config.source_path is None:
            return
        try:
            self._cancel_home_refresh()
            self._config = load_config(
                self._config.source_path,
                actions_dir=self._config.actions_dir,
                dashboard_path=self._config.dashboard_path,
                packages_path=self._config.packages_path,
            )
            self._pkg_backend.set_package_specs(self._config.packages)
            self._pkg_manager.set_packages([pkg.id for pkg in self._config.packages])
            self._pkg_resolved_once = False
            self._content_nav.pop_to_page(self._content_page)
            self._content_page.set_title(self._config.title)
            self._content_wrapper.set_title(self._config.title)
            self.set_title(self._config.title)
            self._apply_ui_visibility()
            self._populate_sidebar()
            self._render_current_view()
            self._toast_overlay.add_toast(Adw.Toast(title="Дії та конфігурацію перезавантажено"))
        except ConfigError as exc:
            self._toast_overlay.add_toast(Adw.Toast(title=f"Помилка конфігу: {exc}"))
