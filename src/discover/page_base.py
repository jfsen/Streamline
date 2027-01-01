# page_base.py
#
# Copyright 2025 jfsen
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared Discover page chrome, language filter and status views."""

from __future__ import annotations

import gettext
import logging

import requests
from gi.repository import Adw, GLib, Gtk

from ..theme import ensure_app_css
from ..widgets import build_group_header
from .language_filter import LANGUAGE_NAMES, LanguageSelectionDialog

_ = gettext.gettext
logger = logging.getLogger(__name__)


# ── Shared helpers ──────────────────────────────────────────


def escape_markup(text: str) -> str:
    return GLib.markup_escape_text(text or "")


def loading_page(text: str) -> Adw.PreferencesPage:
    page = Adw.PreferencesPage()
    group = Adw.PreferencesGroup()
    row = Adw.ActionRow(title=escape_markup(text))
    spinner = Gtk.Spinner(spinning=True)
    row.add_prefix(spinner)
    group.add(row)
    page.add(group)
    return page


def message_page(
    title: str,
    subtitle: str = "",
    *,
    icon_name: str | None = None,
    on_activate=None,
) -> Adw.PreferencesPage:
    page = Adw.PreferencesPage()
    group = Adw.PreferencesGroup()
    row = Adw.ActionRow(
        title=escape_markup(title), subtitle=escape_markup(subtitle)
    )
    if icon_name:
        row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
    if on_activate is not None:
        row.set_activatable(True)
        row.connect("activated", lambda _row: on_activate())
    group.add(row)
    page.add(group)
    return page


def error_message(exc: BaseException, fallback: str) -> str:
    if isinstance(exc, requests.ConnectionError):
        return _(
            "No internet connection. Check your network and try again."
        )
    return fallback


# ── Section groups ──────────────────────────────────────────


def section_group(title: str) -> tuple[Adw.PreferencesGroup, Gtk.ListBox]:
    group = Adw.PreferencesGroup()
    header, _label = build_group_header(title)
    group.add(header)
    list_box = Gtk.ListBox()
    list_box.set_selection_mode(Gtk.SelectionMode.NONE)
    list_box.add_css_class("boxed-list")
    list_box.add_css_class("streamer-list")
    group.add(list_box)
    return group, list_box


# ── Shared navigation page chrome ───────────────────────────


class DiscoverBasePage(Adw.NavigationPage):
    """Shared toolbar, scrolled content and toast scaffolding."""

    _refresh_tooltip = _("Refresh")
    _show_language_filter = False
    _show_refresh_button = False

    def __init__(self, parent, title, service, player):
        super().__init__(title=title)
        self.parent = parent
        self.service = service
        self.player = player
        self._destroyed = False
        self._settings = getattr(parent, "settings", None)
        self._show_profile_pictures = True
        self._show_discover_thumbnails = True
        self._display_handler_ids = []
        if self._settings is not None:
            self._show_profile_pictures = self._settings.get_boolean(
                "show-profile-pictures"
            )
            self._show_discover_thumbnails = self._settings.get_boolean(
                "show-discover-stream-thumbnails"
            )
            for key in (
                "show-profile-pictures",
                "show-discover-stream-thumbnails",
            ):
                self._display_handler_ids.append(
                    self._settings.connect(
                        f"changed::{key}", self._on_display_settings_changed
                    )
                )
        self._languages = self._read_languages()
        self._language_dialog = None
        self._language_button = None
        self._language_handler_id = None
        if self._show_language_filter and self._settings is not None:
            self._language_handler_id = self._settings.connect(
                "changed::discover-languages", self._on_languages_changed
            )

        display = parent.get_display() if parent is not None else self.get_display()
        ensure_app_css(display)
        self._build_scaffold(title)

    def _read_languages(self) -> tuple[str, ...]:
        if self._settings is None:
            return ()
        return tuple(
            code
            for code in (
                str(raw).strip().lower()
                for raw in self._settings.get_strv("discover-languages")
            )
            if code in LANGUAGE_NAMES
        )

    def _language_tooltip(self) -> str:
        names = [LANGUAGE_NAMES.get(code, code) for code in self._languages]
        if names:
            return _("Languages: {}").format(", ".join(names))
        return _("Languages")

    def _build_scaffold(self, title: str) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_back_button(True)
        header.set_title_widget(Adw.WindowTitle(title=title))

        if self._show_language_filter:
            self._language_button = Gtk.Button(
                icon_name="preferences-desktop-locale-symbolic",
                tooltip_text=self._language_tooltip(),
            )
            self._language_button.add_css_class("flat")
            self._language_button.connect("clicked", self._on_language_clicked)
            header.pack_end(self._language_button)

        if self._show_refresh_button:
            refresh_button = Gtk.Button(
                icon_name="view-refresh-symbolic",
                tooltip_text=self._refresh_tooltip,
            )
            refresh_button.add_css_class("flat")
            refresh_button.connect("clicked", self._on_refresh_clicked)
            header.pack_end(refresh_button)
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.set_vexpand(True)
        content.set_hexpand(True)
        self._build_top_content(content)

        self._scrolled = Gtk.ScrolledWindow()
        self._scrolled.set_vexpand(True)
        self._scrolled.set_hexpand(True)
        self._scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content.append(self._scrolled)

        toolbar.set_content(content)
        self._toast_overlay = Adw.ToastOverlay()
        self._toast_overlay.set_child(toolbar)
        self.set_child(self._toast_overlay)

    def _build_top_content(self, content: Gtk.Box) -> None:
        """Hook for controls placed above the scrolled area."""

    def _set_content(self, widget: Gtk.Widget) -> None:
        if not self._destroyed and self._scrolled is not None:
            self._scrolled.set_child(widget)

    def _clear_focus(self) -> None:
        root = self.get_root()
        if root is not None and hasattr(root, "set_focus"):
            root.set_focus(None)

    def _scroll_value(self) -> float:
        if self._scrolled is None:
            return 0.0
        return self._scrolled.get_vadjustment().get_value()

    def _restore_scroll(self, value: float) -> bool:
        if not self._destroyed and self._scrolled is not None:
            self._scrolled.get_vadjustment().set_value(value)
        return GLib.SOURCE_REMOVE

    def _restore_scroll_soon(self, value: float) -> None:
        if self._scrolled is not None:
            GLib.idle_add(self._restore_scroll, value)

    def show_toast(self, message: str, timeout: int = 2) -> None:
        if self._toast_overlay is None:
            return
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self._toast_overlay.add_toast(toast)

    def _on_language_clicked(self, _button) -> None:
        if self._settings is None:
            return
        if self._language_dialog is not None:
            self._language_dialog.present(self)
            return
        dialog = LanguageSelectionDialog(self._settings)
        dialog.connect("closed", self._on_language_dialog_closed)
        self._language_dialog = dialog
        dialog.present(self)

    def _on_language_dialog_closed(self, _dialog) -> None:
        self._language_dialog = None

    def _on_languages_changed(self, _settings, _key) -> None:
        self._languages = self._read_languages()
        logger.debug(
            "Discover language filter: %s",
            ", ".join(self._languages) or "none",
        )
        if self._language_button is not None:
            self._language_button.set_tooltip_text(self._language_tooltip())
        self._on_languages_updated()

    def _on_languages_updated(self) -> None:
        """Hook for pages reacting to a language filter change."""

    def _on_display_settings_changed(self, settings, _key) -> None:
        self._show_profile_pictures = settings.get_boolean(
            "show-profile-pictures"
        )
        self._show_discover_thumbnails = settings.get_boolean(
            "show-discover-stream-thumbnails"
        )
        self._on_display_settings_updated()

    def _on_display_settings_updated(self) -> None:
        """Hook for pages reacting to profile/thumbnail setting changes."""

    def _cleanup(self) -> None:
        """Release settings handlers and pending work once the page is gone."""
        if self._destroyed:
            return
        self._destroyed = True
        if self._settings is not None:
            for handler_id in self._display_handler_ids:
                try:
                    if self._settings.handler_is_connected(handler_id):
                        self._settings.disconnect(handler_id)
                except (TypeError, ValueError):
                    pass
            self._display_handler_ids.clear()
        if self._settings is not None and self._language_handler_id is not None:
            try:
                if self._settings.handler_is_connected(
                    self._language_handler_id
                ):
                    self._settings.disconnect(self._language_handler_id)
            except (TypeError, ValueError):
                pass
            self._language_handler_id = None
        if self._language_dialog is not None:
            try:
                self._language_dialog.close()
            except Exception:
                pass
            self._language_dialog = None
        if self._scrolled is not None:
            self._scrolled.set_child(None)
            self._scrolled = None
        if self._toast_overlay is not None:
            self._toast_overlay.set_child(None)
            self._toast_overlay = None
        self._language_button = None
        self._on_destroyed()

    def _on_destroyed(self) -> None:
        """Hook for cancelling pending work on page destruction."""

    def _on_refresh_clicked(self, _button) -> None:
        raise NotImplementedError
