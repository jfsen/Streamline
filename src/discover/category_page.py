# category_page.py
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

"""Discover category page — live streams for one Twitch category."""

from __future__ import annotations

import gettext
import logging

from gi.repository import Adw, Gtk

from ..card_grid import (
    ResponsiveCardGrid,
    build_show_more_card,
    build_show_more_footer,
)
from ..config import (
    DISCOVER_CATEGORY_REFRESH_COOLDOWN_SECONDS,
    DISCOVER_FETCH_LIMIT,
    DISCOVER_PAGE_SIZE,
)
from ..tasks import run_in_background
from .channel_widgets import build_compact_stream_card, build_stream_card
from .page_base import (
    DiscoverBasePage,
    error_message,
    loading_page,
    message_page,
)

_ = gettext.gettext
logger = logging.getLogger(__name__)


class CategoryPage(DiscoverBasePage):
    """Live streams for one Twitch category."""

    _refresh_tooltip = _("Refresh streams")
    _show_refresh_button = True

    def __init__(self, parent, game_id: str, game_name: str, service, player):
        self.game_id = game_id
        self.game_name = game_name
        self._request_gen = 0
        self._loading = False
        self._cursor: str | None = None
        self._streams: list[dict] = []
        self._shown_count = 0
        self._list_box: Gtk.ListBox | None = None
        self._grid: ResponsiveCardGrid | None = None
        self._grid_container: Gtk.Box | None = None
        self._show_more_row: Gtk.Widget | None = None
        self._loading_row: Gtk.Widget | None = None

        super().__init__(parent, game_name, service, player)
        self._load_page(reset=True)

    def _on_destroyed(self) -> None:
        self._request_gen += 1
        self._streams = []
        self._cursor = None
        self._list_box = None
        self._grid = None
        self._grid_container = None
        self._show_more_row = None
        self._loading_row = None

    def _on_display_settings_updated(self) -> None:
        if not self._streams:
            return
        scroll = self._scroll_value()
        self._clear_focus()
        self._remove_show_more()
        self._remove_loading_row()
        if self._list_box is not None:
            while child := self._list_box.get_first_child():
                self._list_box.remove(child)
        if self._grid is not None:
            self._grid.clear()
        self._list_box = None
        self._grid = None
        self._grid_container = None
        self._shown_count = 0
        self._reveal_next_streams()
        self._restore_scroll_soon(scroll)

    def _on_refresh_clicked(self, _button) -> None:
        if self._loading:
            return
        age = self.service.category_cache_age(self.game_id, self._languages)
        if (
            age is not None
            and age < DISCOVER_CATEGORY_REFRESH_COOLDOWN_SECONDS
        ):
            logger.debug(
                "Skipping refresh for %s (cached %.0fs ago, cooldown %ss)",
                self.game_name,
                age,
                DISCOVER_CATEGORY_REFRESH_COOLDOWN_SECONDS,
            )
            return
        self._load_page(reset=True, force=True)

    # ── Data loading ─────────────────────────────────────────

    def _load_page(self, reset: bool, force: bool = False) -> None:
        if not self.service.configured:
            self._loading = False
            self._cursor = None
            self._streams = []
            self._shown_count = 0
            self._list_box = None
            self._set_content(
                message_page(
                    _("Twitch API is not configured"),
                    _("Add your Twitch credentials to browse live streams."),
                    icon_name="network-error-symbolic",
                )
            )
            return

        if not reset:
            if self._shown_count < len(self._streams):
                self._reveal_next_streams()
                return
            if self._loading or not self._cursor:
                return

        if reset:
            self._request_gen += 1
            self._loading = False
            self._cursor = None
            self._streams = []
            self._shown_count = 0
            self._list_box = None
            self._grid = None
            self._grid_container = None
            self._show_more_row = None
            self._loading_row = None
            self._set_content(loading_page(_("Loading streams…")))

        self._request_gen += 1
        gen = self._request_gen
        self._loading = True
        cursor = None if reset else self._cursor
        if not reset:
            self._remove_show_more()
            self._append_loading_row()

        languages = self._languages
        run_in_background(
            lambda: self.service.get_streams_by_game(
                self.game_id,
                limit=DISCOVER_FETCH_LIMIT,
                after=cursor,
                languages=languages,
                force=force,
            ),
            on_done=lambda result: self._on_streams_loaded(gen, reset, result),
            on_error=lambda exc: self._on_streams_error(gen, reset, exc),
            name="category-streams",
        )

    def _on_streams_loaded(self, gen: int, reset: bool, result) -> None:
        if gen != self._request_gen or self._destroyed:
            return
        self._loading = False
        streams, cursor = result
        self._cursor = cursor
        self._remove_loading_row()

        if reset:
            if not streams:
                self._set_content(
                    message_page(
                        _("No live streams"),
                        _("This category has no live streams right now."),
                        icon_name="video-x-generic-symbolic",
                    )
                )
                return
            self._streams = list(streams)
            self._shown_count = 0
        else:
            self._streams.extend(streams)

        self._reveal_next_streams()

    def _reveal_next_streams(self) -> None:
        start = self._shown_count
        end = min(start + DISCOVER_PAGE_SIZE, len(self._streams))
        if self._show_discover_images:
            if self._grid is None:
                self._grid = ResponsiveCardGrid()
                container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                container.append(self._grid)
                self._grid_container = container
                self._set_content(container)
            for stream in self._streams[start:end]:
                self._grid.append_card(build_stream_card(self, stream))
        else:
            list_box = self._list_box
            if list_box is None:
                list_box = self._ensure_list_page()
            for stream in self._streams[start:end]:
                wrapper = Gtk.ListBoxRow()
                wrapper.set_child(build_compact_stream_card(self, stream))
                list_box.append(wrapper)
        self._shown_count = end
        self._remove_show_more()
        if self._shown_count < len(self._streams) or self._cursor:
            self._append_show_more()

    def _on_streams_error(self, gen: int, reset: bool, exc: BaseException) -> None:
        if gen != self._request_gen or self._destroyed:
            return
        logger.warning(
            "Category %s stream load failed (reset=%s): %s",
            self.game_name,
            reset,
            exc,
        )
        self._loading = False
        self._remove_loading_row()
        if reset:
            self._set_content(
                message_page(
                    _("Could not load streams"),
                    error_message(exc, _("Failed to load live streams.")),
                    icon_name="network-error-symbolic",
                    on_activate=lambda: self._load_page(reset=True, force=True),
                )
            )
        else:
            self.show_toast(_("Could not load more streams"), 4)
            if self._cursor:
                self._append_show_more()

    # ── List plumbing ────────────────────────────────────────

    def _ensure_list_page(self) -> Gtk.ListBox:
        if self._list_box is not None:
            return self._list_box
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup()
        list_box = Gtk.ListBox()
        list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        list_box.add_css_class("streamer-list")
        group.add(list_box)
        page.add(group)
        self._list_box = list_box
        self._set_content(page)
        return list_box

    def _remove_show_more(self) -> None:
        if self._show_more_row is not None:
            parent = self._show_more_row.get_parent()
            if parent is not None:
                parent.remove(self._show_more_row)
            self._show_more_row = None

    def _append_show_more(self) -> None:
        self._remove_show_more()
        if self._show_discover_images:
            if self._grid_container is None:
                return
            footer = build_show_more_footer(
                _("Show more…"), lambda: self._load_page(reset=False)
            )
            self._show_more_row = footer
            self._grid_container.append(footer)
            return
        if self._list_box is None:
            return
        wrapper = Gtk.ListBoxRow()
        wrapper.set_child(
            build_show_more_card(
                _("Show more…"), lambda: self._load_page(reset=False)
            )
        )
        self._show_more_row = wrapper
        self._list_box.append(wrapper)

    def _append_loading_row(self) -> None:
        self._remove_loading_row()
        if self._show_discover_images:
            if self._grid_container is None:
                return
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("card")
            row.set_halign(Gtk.Align.CENTER)
            row.set_margin_top(4)
            row.set_margin_bottom(12)
            row.append(Gtk.Spinner(spinning=True))
            row.append(Gtk.Label(label=_("Loading more…")))
            self._loading_row = row
            self._grid_container.append(row)
            return
        if self._list_box is None:
            return
        row = Adw.ActionRow(title=_("Loading more…"))
        row.add_prefix(Gtk.Spinner(spinning=True))
        wrapper = Gtk.ListBoxRow()
        wrapper.set_child(row)
        self._loading_row = wrapper
        self._list_box.append(wrapper)

    def _remove_loading_row(self) -> None:
        if self._loading_row is not None:
            parent = self._loading_row.get_parent()
            if parent is not None:
                parent.remove(self._loading_row)
            self._loading_row = None
