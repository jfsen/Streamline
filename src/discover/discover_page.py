# discover_page.py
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

"""Discover root page — top categories and channel search."""

from __future__ import annotations

import gettext
import logging

from gi.repository import Adw, Gtk, Pango

from ..card_grid import ResponsiveCardGrid, build_show_more_footer
from ..config import (
    CARD_GRID_MARGIN,
    CARD_GRID_MAX_WIDTH,
    CATEGORY_GRID_MAX_COLUMNS,
    CATEGORY_GRID_MIN_WIDTH,
    CATEGORY_ART_FALLBACK_ICON_SIZE,
    CATEGORY_ART_FETCH_HEIGHT,
    CATEGORY_ART_FETCH_WIDTH,
    CATEGORY_ART_HEIGHT,
    CATEGORY_ART_WIDTH,
    DISCOVER_FETCH_LIMIT,
    DISCOVER_PAGE_SIZE,
    SEARCH_MAX_WIDTH,
)
from ..tasks import run_in_background
from ..thumbnails import build_async_thumbnail
from ..widgets import build_group_header
from .channel_widgets import make_channel_row
from .page_base import (
    DiscoverBasePage,
    error_message,
    loading_page,
    message_page,
    section_group,
)

_ = gettext.gettext
logger = logging.getLogger(__name__)


class DiscoverPage(DiscoverBasePage):
    """Browse top categories and search Twitch channels."""

    _show_language_filter = True

    def __init__(self, parent, service, player):
        self._games: list[dict] | None = None
        self._games_loading = False
        self._games_gen = 0
        self._games_shown_count = 0
        self._games_grid: ResponsiveCardGrid | None = None
        self._games_container: Gtk.Box | None = None
        self._games_show_more_row: Gtk.Widget | None = None

        self._search_text = ""
        self._search_generation = 0
        self._search_inflight_key: tuple[str, str | None] | None = None
        self._search_channels: list[dict] = []
        self._search_display_limit = 0
        self._search_rendered_count = 0
        self._search_cursor: str | None = None
        self._search_loading_more = False
        self._search_online_group: Adw.PreferencesGroup | None = None
        self._search_online_list: Gtk.ListBox | None = None
        self._search_offline_group: Adw.PreferencesGroup | None = None
        self._search_offline_list: Gtk.ListBox | None = None
        self._search_empty_list: Gtk.ListBox | None = None
        self._search_footer_row: Gtk.Widget | None = None

        super().__init__(parent, _("Discover"), service, player)
        self._load_top_games()

    def _build_top_content(self, content: Gtk.Box) -> None:
        clamp = Adw.Clamp(maximum_size=SEARCH_MAX_WIDTH)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)
        clamp.set_margin_top(8)
        clamp.set_margin_bottom(6)

        self._search_entry = Gtk.SearchEntry(
            placeholder_text=_("Search Twitch channels"),
            hexpand=True,
        )
        self._search_entry.add_css_class("discover-search-entry")
        self._search_entry.connect("search-changed", self._on_search_changed)
        self._search_entry.connect("activate", self._on_search_activate)
        self._search_entry.connect("stop-search", self._on_search_stop)
        if not self.service.configured:
            self._search_entry.set_sensitive(False)
        clamp.set_child(self._search_entry)
        content.append(clamp)

    def _on_destroyed(self) -> None:
        self._games_gen += 1
        self._search_generation += 1
        self._search_inflight_key = None
        self._games = None
        self._games_grid = None
        self._games_container = None
        self._games_show_more_row = None
        self._search_channels = []
        self._search_online_group = None
        self._search_online_list = None
        self._search_offline_group = None
        self._search_offline_list = None
        self._search_empty_list = None
        self._search_footer_row = None
        self._search_entry = None

    def _on_languages_updated(self) -> None:
        if self._search_text:
            self._render_search()

    def _on_display_settings_updated(self) -> None:
        if self._search_text:
            scroll = self._scroll_value()
            self._render_search()
            self._restore_scroll_soon(scroll)
        elif self._games is not None:
            scroll = self._scroll_value()
            self._render_categories()
            self._restore_scroll_soon(scroll)

    # ── Top categories ───────────────────────────────────────

    def _load_top_games(self, force: bool = False) -> None:
        if not self.service.configured:
            self._games = []
            self._games_loading = False
            self._set_content(
                message_page(
                    _("Twitch API is not configured"),
                    _("Add your Twitch credentials to browse categories."),
                    icon_name="network-error-symbolic",
                )
            )
            return
        if self._games_loading and not force:
            return
        self._games_gen += 1
        gen = self._games_gen
        self._games_loading = True
        self._set_content(loading_page(_("Loading top categories…")))
        run_in_background(
            lambda: self.service.get_top_games(
                limit=DISCOVER_FETCH_LIMIT, force=force
            ),
            on_done=lambda games: self._on_games_loaded(gen, games),
            on_error=lambda exc: self._on_games_error(gen, exc),
            name="top-games",
        )

    def _on_games_loaded(self, gen: int, games: list[dict]) -> None:
        if gen != self._games_gen or self._destroyed:
            return
        self._games_loading = False
        self._games = games
        self._games_shown_count = min(DISCOVER_PAGE_SIZE, len(games))
        if not self._search_text:
            self._render_categories()

    def _on_games_error(self, gen: int, exc: BaseException) -> None:
        if gen != self._games_gen or self._destroyed:
            return
        logger.warning("Top categories load failed: %s", exc)
        self._games_loading = False
        self._games = None
        self._games_shown_count = 0
        if not self._search_text:
            self._set_content(
                message_page(
                    _("Could not load categories"),
                    error_message(exc, _("Failed to load categories.")),
                    icon_name="network-error-symbolic",
                    on_activate=lambda: self._load_top_games(force=True),
                )
            )

    def _make_category_tile(self, game: dict) -> Gtk.Button:
        tile = Gtk.Button()
        tile.add_css_class("card")
        tile.add_css_class("discover-category-tile")
        tile.set_hexpand(True)
        tile.set_halign(Gtk.Align.FILL)
        tile.set_valign(Gtk.Align.START)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.set_margin_start(10)
        content.set_margin_end(10)
        content.set_margin_top(8)
        content.set_margin_bottom(8)
        if self._show_discover_images:
            content.append(
                build_async_thumbnail(
                    game.get("box_art_url", ""),
                    width=CATEGORY_ART_WIDTH,
                    height=CATEGORY_ART_HEIGHT,
                    fallback_icon="applications-games-symbolic",
                    icon_size=CATEGORY_ART_FALLBACK_ICON_SIZE,
                    expand=False,
                    css_class="thumbnail discover-category-art",
                    fetch_width=CATEGORY_ART_FETCH_WIDTH,
                    fetch_height=CATEGORY_ART_FETCH_HEIGHT,
                )
            )
        label = Gtk.Label(
            label=game["name"],
            xalign=0,
            max_width_chars=24,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.END,
            lines=1,
        )
        content.append(label)
        content.append(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        tile.set_child(content)
        tile.set_tooltip_text(game["name"])
        tile.connect(
            "clicked",
            lambda _button, gid=game["id"], gname=game["name"]: (
                self.parent.show_category_page(gid, gname)
                if self.parent is not None
                else None
            ),
        )
        return tile

    def _update_games_show_more(self) -> None:
        if self._games_show_more_row is not None:
            self._clear_focus()
            parent = self._games_show_more_row.get_parent()
            if parent is not None:
                parent.remove(self._games_show_more_row)
            self._games_show_more_row = None
        games = self._games or []
        if (
            self._games_grid is None
            or self._games_container is None
            or self._games_shown_count >= len(games)
        ):
            return
        footer = build_show_more_footer(
            _("Show more…"), self._show_more_games
        )
        self._games_show_more_row = footer
        self._games_container.append(footer)

    def _render_categories(self) -> None:
        self._games_grid = None
        self._games_container = None
        self._games_show_more_row = None
        games = self._games or []
        if not games:
            page = Adw.PreferencesPage()
            group, list_box = section_group(_("Top Categories"))
            list_box.append(Adw.ActionRow(title=_("No categories found")))
            page.add(group)
            self._set_content(page)
            return

        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header, _label = build_group_header(_("Top Categories"))
        header.add_css_class("grid-header")
        container.append(header)
        grid = ResponsiveCardGrid(
            min_width=CATEGORY_GRID_MIN_WIDTH,
            max_columns=CATEGORY_GRID_MAX_COLUMNS,
        )
        self._games_grid = grid
        self._games_container = container
        for game in games[: self._games_shown_count]:
            grid.append_card(self._make_category_tile(game))
        container.append(grid)
        clamp = Adw.Clamp()
        clamp.set_maximum_size(CARD_GRID_MAX_WIDTH + 2 * CARD_GRID_MARGIN)
        clamp.set_hexpand(True)
        clamp.set_child(container)
        self._set_content(clamp)
        self._update_games_show_more()

    def _show_more_games(self) -> None:
        games = self._games or []
        if self._games_shown_count >= len(games) or self._games_grid is None:
            return
        scroll_value = self._scroll_value()
        start = self._games_shown_count
        end = min(start + DISCOVER_PAGE_SIZE, len(games))
        for game in games[start:end]:
            self._games_grid.append_card(self._make_category_tile(game))
        self._games_shown_count = end
        self._update_games_show_more()
        self._restore_scroll_soon(scroll_value)

    # ── Search ───────────────────────────────────────────────

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if not entry.get_text().strip():
            self._clear_search()

    def _clear_search(self) -> None:
        self._search_generation += 1
        self._search_inflight_key = None
        self._search_text = ""
        self._search_loading_more = False
        self._search_channels = []
        self._search_display_limit = 0
        self._search_rendered_count = 0
        self._search_cursor = None
        self._search_online_group = None
        self._search_online_list = None
        self._search_offline_group = None
        self._search_offline_list = None
        self._search_empty_list = None
        self._search_footer_row = None
        if self._games is not None:
            self._render_categories()
        elif self._games_loading:
            self._set_content(loading_page(_("Loading top categories…")))
        else:
            self._load_top_games()

    def _on_search_activate(self, _source) -> None:
        entry = self._search_entry
        if entry is None:
            return
        text = entry.get_text().strip()
        if text:
            self._begin_search(text, after=None, append=False)
        else:
            self._clear_search()

    def _on_search_stop(self, entry: Gtk.SearchEntry) -> None:
        entry.set_text("")

    def _begin_search(
        self, text: str, *, after, append: bool, force: bool = False
    ) -> None:
        if not self.service.configured:
            self._set_content(
                message_page(
                    _("Twitch API is not configured"),
                    _("Add your Twitch credentials to search channels."),
                    icon_name="network-error-symbolic",
                )
            )
            return
        text = text.strip()
        if not text:
            return
        self._search_text = text
        key = (text.lower(), after)
        if not force and key == self._search_inflight_key:
            return
        if append:
            if self._search_loading_more or not self._search_cursor:
                return
            if not force:
                cached = self.service.cached_search(
                    text, limit=DISCOVER_FETCH_LIMIT, after=after
                )
                if cached is not None:
                    channels, cursor = cached
                    self._search_generation += 1
                    self._search_inflight_key = None
                    self._search_loading_more = False
                    self._search_channels.extend(channels)
                    self._search_display_limit += DISCOVER_PAGE_SIZE
                    self._search_cursor = cursor
                    self._append_new_search_rows()
                    return
        elif not force:
            cached = self.service.cached_search(
                text, limit=DISCOVER_FETCH_LIMIT, after=after
            )
            if cached is not None:
                channels, cursor = cached
                self._search_generation += 1
                self._search_inflight_key = None
                self._search_loading_more = False
                self._search_channels = channels
                self._search_display_limit = DISCOVER_PAGE_SIZE
                self._search_cursor = cursor
                self._render_search()
                return

        self._search_generation += 1
        gen = self._search_generation
        self._search_inflight_key = key
        if append:
            self._search_loading_more = True
            self._update_search_footer(
                len(self._filtered_search_channels())
            )
        else:
            self._search_channels = []
            self._search_display_limit = 0
            self._search_rendered_count = 0
            self._search_cursor = None
            self._search_loading_more = False
            self._search_online_group = None
            self._search_online_list = None
            self._search_offline_group = None
            self._search_offline_list = None
            self._search_empty_list = None
            self._search_footer_row = None
            self._set_content(loading_page(_("Searching channels…")))

        run_in_background(
            lambda: self.service.search_channels(
                text,
                limit=DISCOVER_FETCH_LIMIT,
                after=after,
                force=force,
            ),
            on_done=lambda result: self._on_search_loaded(
                gen, append, key, result
            ),
            on_error=lambda exc: self._on_search_error(
                gen, append, key, exc
            ),
            name="discover-search",
        )

    def _on_search_loaded(
        self, gen: int, append: bool, key, result
    ) -> None:
        if gen == self._search_generation and self._search_inflight_key == key:
            self._search_inflight_key = None
        if gen != self._search_generation or self._destroyed:
            return
        channels, cursor = result
        self._search_loading_more = False
        if append:
            self._search_channels.extend(channels)
            self._search_display_limit += DISCOVER_PAGE_SIZE
        else:
            self._search_channels = channels
            self._search_display_limit = DISCOVER_PAGE_SIZE
        self._search_cursor = cursor
        if not self._search_text:
            return
        if append:
            self._append_new_search_rows()
        else:
            self._render_search()

    def _on_search_error(
        self, gen: int, append: bool, key, exc: BaseException
    ) -> None:
        if gen == self._search_generation and self._search_inflight_key == key:
            self._search_inflight_key = None
        if gen != self._search_generation or self._destroyed:
            return
        logger.warning(
            "Search failed for %r (append=%s): %s",
            self._search_text,
            append,
            exc,
        )
        self._search_loading_more = False
        if append:
            self._update_search_footer(
                len(self._filtered_search_channels())
            )
            self.show_toast(_("Could not load more results"), 4)
            return
        self._set_content(
            message_page(
                _("Search failed"),
                error_message(exc, _("Failed to search channels.")),
                icon_name="network-error-symbolic",
                on_activate=self._retry_search,
            )
        )

    def _retry_search(self) -> None:
        if self._search_text:
            self._begin_search(
                self._search_text, after=None, append=False, force=True
            )

    def _filtered_search_channels(self) -> list[dict]:
        selected_languages = set(self._languages)
        if selected_languages:
            return [
                channel
                for channel in self._search_channels
                if channel.get("language") in selected_languages
            ]
        return list(self._search_channels)

    def _on_search_show_more(self) -> None:
        if not self._search_text:
            return
        channels = self._filtered_search_channels()
        if len(channels) > self._search_display_limit:
            self._search_display_limit += DISCOVER_PAGE_SIZE
            self._append_new_search_rows()
            return
        if self._search_loading_more or not self._search_cursor:
            return
        self._begin_search(
            self._search_text, after=self._search_cursor, append=True
        )

    def _remove_search_footer(self) -> None:
        if self._search_footer_row is not None:
            self._clear_focus()
            parent = self._search_footer_row.get_parent()
            if isinstance(parent, Gtk.ListBox):
                parent.remove(self._search_footer_row)
            self._search_footer_row = None

    def _update_search_footer(self, filtered_count: int) -> None:
        scroll_value = self._scroll_value()
        self._remove_search_footer()
        has_more = (
            filtered_count > self._search_display_limit
            or bool(self._search_cursor)
        )
        if not has_more:
            self._restore_scroll_soon(scroll_value)
            return
        if self._search_empty_list is not None:
            target = self._search_empty_list
        elif (
            self._search_offline_group is not None
            and self._search_offline_group.get_visible()
        ):
            target = self._search_offline_list
        elif (
            self._search_online_group is not None
            and self._search_online_group.get_visible()
        ):
            target = self._search_online_list
        else:
            self._restore_scroll_soon(scroll_value)
            return
        if target is None:
            self._restore_scroll_soon(scroll_value)
            return
        if self._search_loading_more:
            row = Adw.ActionRow(title=_("Loading more…"))
            row.add_prefix(Gtk.Spinner(spinning=True))
        else:
            row = Adw.ActionRow(title=_("Show more results"))
            row.set_title_lines(1)
            row.add_css_class("action-row")
            row.set_activatable(True)
            row.add_prefix(Gtk.Image.new_from_icon_name("go-down-symbolic"))
            row.connect("activated", lambda _r: self._on_search_show_more())
        target.append(row)
        self._search_footer_row = row
        self._restore_scroll_soon(scroll_value)

    def _update_search_group_visibility(self) -> None:
        if self._search_online_group is not None:
            self._search_online_group.set_visible(
                self._search_online_list is not None
                and self._search_online_list.get_first_child() is not None
            )
        if self._search_offline_group is not None:
            self._search_offline_group.set_visible(
                self._search_offline_list is not None
                and self._search_offline_list.get_first_child() is not None
            )

    def _append_new_search_rows(self) -> None:
        channels = self._filtered_search_channels()
        visible_channels = channels[: self._search_display_limit]
        if (
            self._search_online_list is None
            or self._search_offline_list is None
        ):
            self._render_search()
            return
        scroll_value = self._scroll_value()
        new_channels = visible_channels[self._search_rendered_count :]
        self._remove_search_footer()
        for channel in new_channels:
            target = (
                self._search_online_list
                if channel.get("live")
                else self._search_offline_list
            )
            target.append(make_channel_row(self, channel))
        if new_channels:
            self._update_search_group_visibility()
        self._search_rendered_count = len(visible_channels)
        self._update_search_footer(len(channels))
        self._restore_scroll_soon(scroll_value)

    def _render_search(self) -> None:
        page = Adw.PreferencesPage()
        channels = self._filtered_search_channels()
        visible_channels = channels[: self._search_display_limit]
        self._search_online_group = None
        self._search_online_list = None
        self._search_offline_group = None
        self._search_offline_list = None
        self._search_empty_list = None
        self._search_footer_row = None
        self._search_rendered_count = 0

        if not channels:
            group, list_box = section_group(_("Channels"))
            subtitle = (
                _("Try a different search")
                if not self._search_channels
                else _("Try a different search or language")
            )
            list_box.append(
                Adw.ActionRow(
                    title=_("No channels found"),
                    subtitle=subtitle,
                )
            )
            page.add(group)
            self._search_empty_list = list_box
            self._set_content(page)
            self._update_search_footer(0)
            return

        online_group, online_list = section_group(_("Online"))
        offline_group, offline_list = section_group(_("Offline"))
        page.add(online_group)
        page.add(offline_group)
        self._search_online_group = online_group
        self._search_online_list = online_list
        self._search_offline_group = offline_group
        self._search_offline_list = offline_list

        for channel in visible_channels:
            target = online_list if channel.get("live") else offline_list
            target.append(make_channel_row(self, channel))
        self._search_rendered_count = len(visible_channels)
        self._update_search_group_visibility()
        self._set_content(page)
        self._update_search_footer(len(channels))
