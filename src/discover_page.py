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

"""Discover pages — top categories, channel search and category streams."""

from __future__ import annotations

import gettext
import logging

import requests
from gi.repository import Adw, GLib, Gtk, Pango

from .config import (
    CATEGORY_ART_FALLBACK_ICON_SIZE,
    CATEGORY_ART_FETCH_HEIGHT,
    CATEGORY_ART_FETCH_WIDTH,
    CATEGORY_ART_HEIGHT,
    CATEGORY_ART_WIDTH,
    DISCOVER_AVATAR_SIZE,
    DISCOVER_PAGE_SIZE,
    DISCOVER_SEARCH_MAX_WIDTH,
    DISCOVER_TOP_CATEGORIES_LIMIT,
    SEARCH_DEBOUNCE_MS,
    STREAM_THUMBNAIL_STALE_SECONDS,
    THUMBNAIL_DISPLAY_HEIGHT,
)
from .formatting import calculate_uptime
from .streamer_menu import make_plain_menu_row
from .tasks import run_in_background
from .thumbnails import build_async_avatar, build_async_thumbnail
from .widgets import build_group_header, ensure_app_css

_ = gettext.gettext
logger = logging.getLogger(__name__)


# ── Shared helpers ──────────────────────────────────────────


def _escape(text: str) -> str:
    return GLib.markup_escape_text(text or "")


def _loading_page(text: str) -> Adw.PreferencesPage:
    page = Adw.PreferencesPage()
    group = Adw.PreferencesGroup()
    row = Adw.ActionRow(title=_escape(text))
    spinner = Gtk.Spinner(spinning=True)
    row.add_prefix(spinner)
    group.add(row)
    page.add(group)
    return page


def _message_page(
    title: str,
    subtitle: str = "",
    *,
    icon_name: str | None = None,
    on_activate=None,
) -> Adw.PreferencesPage:
    page = Adw.PreferencesPage()
    group = Adw.PreferencesGroup()
    row = Adw.ActionRow(title=_escape(title), subtitle=_escape(subtitle))
    if icon_name:
        row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
    if on_activate is not None:
        row.set_activatable(True)
        row.connect("activated", lambda _row: on_activate())
    group.add(row)
    page.add(group)
    return page


def _error_message(exc: BaseException, fallback: str) -> str:
    if isinstance(exc, requests.ConnectionError):
        return _(
            "No internet connection. Check your network and try again."
        )
    return fallback


# ── Follow / play / menu actions ────────────────────────────


def _is_followed(page, login: str) -> bool:
    parent = getattr(page, "parent", None)
    if parent is None:
        return False
    try:
        return login.lower() in {s.lower() for s in parent.all_streamers}
    except Exception:
        return False


def _update_follow_button(page, button, login: str) -> None:
    followed = _is_followed(page, login)
    try:
        button.set_icon_name(
            "object-select-symbolic" if followed else "list-add-symbolic"
        )
        button.set_tooltip_text(_("Following") if followed else _("Follow"))
    except Exception:
        pass


def _make_follow_button(
    page,
    login: str,
    display: str,
    stream_info: dict | None = None,
    user_info: dict | None = None,
) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name("list-add-symbolic")
    button.add_css_class("flat")
    button.set_valign(Gtk.Align.CENTER)
    _update_follow_button(page, button, login)
    button.connect(
        "clicked",
        _on_follow_clicked,
        page,
        login,
        display,
        button,
        stream_info,
        user_info,
    )
    return button


def _on_follow_clicked(
    _button, page, login: str, display: str, button, stream_info, user_info
) -> None:
    button.set_sensitive(False)
    follow = not _is_followed(page, login)
    if page.parent is None:
        button.set_sensitive(True)
        return
    page.parent.set_followed(
        login,
        follow,
        on_done=lambda outcome: _on_follow_done(
            page, button, login, display, follow, outcome
        ),
        stream_info=stream_info if follow else None,
        user_info=user_info if follow else None,
    )


def _on_follow_done(page, button, login, display, follow, outcome) -> None:
    if getattr(page, "_destroyed", False):
        return
    try:
        button.set_sensitive(True)
    except Exception:
        pass
    if follow and outcome.api_failed:
        page.show_toast(_("Could not reach the Twitch API"), 4)
        _update_follow_button(page, button, login)
        return
    if follow and outcome.invalid:
        page.show_toast(_("'{}' is invalid").format(login), 4)
        _update_follow_button(page, button, login)
        return
    _update_follow_button(page, button, login)
    if follow:
        if outcome.added:
            page.show_toast(_("Followed {}").format(display), 2)
        elif outcome.already:
            page.show_toast(_("Already following {}").format(display), 2)
    else:
        page.show_toast(_("Unfollowed {}").format(display), 2)


def _play(page, channel: dict) -> None:
    login = channel["login"]
    page.player.play_content(
        f"twitch.tv/{login}",
        is_vod=False,
        display_name=channel.get("name") or login,
    )


def _build_result_menu(page, channel: dict) -> Gtk.Popover:
    popover = Gtk.Popover()
    popover.add_css_class("streamer-more-popover")
    popover.set_has_arrow(False)
    listbox = Gtk.ListBox()
    listbox.set_selection_mode(Gtk.SelectionMode.NONE)
    login = channel["login"]

    def add(label_text: str, callback) -> None:
        def _activate(*_args):
            popover.popdown()
            callback()

        listbox.append(make_plain_menu_row(label_text, _activate))

    if channel.get("live", False):
        add(_("Watch"), lambda: _play(page, channel))
    add(_("Open chat"), lambda: page.parent.show_chat_page(login))
    add(_("Show VODs"), lambda: page.parent.show_vods_page(login))
    add(_("Open in browser"), lambda: page.parent.open_stream_in_browser(login))

    popover.set_child(listbox)
    return popover


def _make_menu_button(page, channel: dict) -> Gtk.MenuButton:
    button = Gtk.MenuButton()
    button.set_icon_name("view-more-symbolic")
    button.add_css_class("flat")
    button.set_valign(Gtk.Align.CENTER)
    button.set_tooltip_text(_("More"))
    button.set_popover(_build_result_menu(page, channel))
    return button


# ── Row / card builders ─────────────────────────────────────


def _section_group(title: str) -> tuple[Adw.PreferencesGroup, Gtk.ListBox]:
    group = Adw.PreferencesGroup()
    header, _label = build_group_header(title)
    group.add(header)
    list_box = Gtk.ListBox()
    list_box.set_selection_mode(Gtk.SelectionMode.NONE)
    list_box.add_css_class("boxed-list")
    list_box.add_css_class("streamer-list")
    group.add(list_box)
    return group, list_box


def _make_channel_row(page, channel: dict) -> Adw.ActionRow:
    login = channel["login"]
    row = Adw.ActionRow()
    row.set_title(_escape(channel.get("name") or login))
    row.set_title_lines(1)
    row.add_css_class("action-row")
    row.add_css_class(
        "online-row" if channel.get("live", False) else "offline-row"
    )

    game = _escape(channel.get("game") or _("No category"))
    title_text = channel.get("title") or ""
    subtitle_lines = [game]
    if title_text:
        subtitle_lines.append(_escape(title_text))
    row.set_subtitle("\n".join(subtitle_lines))
    row.set_subtitle_lines(2)
    if title_text:
        row.set_tooltip_text(title_text)

    display_name = channel.get("name") or login
    avatar = build_async_avatar(
        channel.get("profile_image_url", ""),
        size=DISCOVER_AVATAR_SIZE,
        name=display_name,
    )
    row.add_prefix(avatar)
    follow_info = {
        "live": bool(channel.get("live", False)),
        "game": channel.get("game", ""),
        "title": channel.get("title", ""),
        "started_at": channel.get("started_at"),
    }
    user_info = {
        "id": channel.get("id", ""),
        "name": display_name,
        "profile_image_url": channel.get("profile_image_url", ""),
    }
    row.add_suffix(
        _make_follow_button(
            page, login, display_name, follow_info, user_info
        )
    )
    row.add_suffix(_make_menu_button(page, channel))
    if channel.get("live", False):
        row.set_activatable(True)
        row.connect(
            "activated", lambda _row, ch=channel: _play(page, ch)
        )
    return row


def _build_stream_card(page, stream: dict) -> Gtk.Box:
    login = stream["login"]
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    card.add_css_class("card")
    card.append(
        build_async_thumbnail(
            stream.get("thumbnail_url", ""),
            height=THUMBNAIL_DISPLAY_HEIGHT,
            expand=True,
            max_age=STREAM_THUMBNAIL_STALE_SECONDS,
        )
    )

    text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    text_box.set_margin_start(10)
    text_box.set_margin_end(10)
    text_box.set_margin_top(8)
    text_box.set_margin_bottom(8)

    name_label = Gtk.Label(
        label=stream.get("name") or login,
        xalign=0,
        ellipsize=Pango.EllipsizeMode.END,
        lines=1,
    )
    name_label.add_css_class("heading")
    text_box.append(name_label)

    game = stream.get("game") or _("No category")
    viewers = stream.get("viewers", 0)
    meta_label = Gtk.Label(
        label=_("{} — {} viewers").format(game, viewers),
        xalign=0,
        wrap=True,
        wrap_mode=Pango.WrapMode.WORD,
    )
    meta_label.add_css_class("dim-label")
    meta_label.add_css_class("caption")
    text_box.append(meta_label)

    title = stream.get("title") or ""
    if title:
        title_label = Gtk.Label(
            label=title,
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD,
            max_width_chars=40,
            ellipsize=Pango.EllipsizeMode.END,
            lines=2,
        )
        title_label.set_tooltip_text(title)
        text_box.append(title_label)

    bottom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    bottom_row.set_margin_top(4)
    started_at = stream.get("started_at")
    uptime_label = Gtk.Label(
        label=calculate_uptime(started_at) if started_at else "",
        xalign=0,
        hexpand=True,
    )
    uptime_label.add_css_class("dim-label")
    uptime_label.add_css_class("caption")
    bottom_row.append(uptime_label)

    stream_follow_info = {
        "live": True,
        "game": stream.get("game", ""),
        "title": stream.get("title", ""),
        "viewers": stream.get("viewers", 0),
        "started_at": stream.get("started_at"),
        "thumbnail_url": stream.get("thumbnail_url", ""),
    }
    bottom_row.append(
        _make_follow_button(
            page,
            login,
            stream.get("name") or login,
            stream_follow_info,
        )
    )
    play_button = Gtk.Button(icon_name="media-playback-start-symbolic")
    play_button.add_css_class("flat")
    play_button.set_valign(Gtk.Align.CENTER)
    play_button.set_tooltip_text(_("Play stream"))
    play_button.connect("clicked", lambda _b, s=stream: _play(page, s))
    bottom_row.append(play_button)
    bottom_row.append(_make_menu_button(page, stream))

    text_box.append(bottom_row)
    card.append(text_box)
    return card


# ── Shared navigation page chrome ───────────────────────────


class _DiscoverBasePage(Adw.NavigationPage):
    """Shared toolbar, scrolled content and toast scaffolding."""

    _refresh_tooltip = _("Refresh")

    def __init__(self, parent, title, service, player):
        super().__init__(title=title)
        self.parent = parent
        self.service = service
        self.player = player
        self._destroyed = False

        display = parent.get_display() if parent is not None else self.get_display()
        ensure_app_css(display)
        self._build_scaffold(title)
        self.connect("destroy", self._on_destroy)

    def _build_scaffold(self, title: str) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_back_button(True)
        header.set_title_widget(Adw.WindowTitle(title=title))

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

    def show_toast(self, message: str, timeout: int = 2) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self._toast_overlay.add_toast(toast)

    def _on_destroy(self, _widget) -> None:
        self._destroyed = True
        self._on_destroyed()

    def _on_destroyed(self) -> None:
        """Hook for cancelling pending work on page destruction."""

    def _on_refresh_clicked(self, _button) -> None:
        raise NotImplementedError


# ── Discover root page ──────────────────────────────────────


class DiscoverPage(_DiscoverBasePage):
    """Browse top categories and search Twitch channels."""

    _refresh_tooltip = _("Refresh Discover")

    def __init__(self, parent, service, player):
        self._games: list[dict] | None = None
        self._games_loading = False
        self._games_gen = 0

        self._search_text = ""
        self._search_generation = 0
        self._search_timeout_id: int | None = None
        self._search_inflight_key: tuple[str, str | None] | None = None
        self._search_channels: list[dict] = []
        self._search_cursor: str | None = None
        self._search_loading_more = False
        self._search_scroll_value = 0.0

        super().__init__(parent, _("Discover"), service, player)
        self._load_top_games()

    def _build_top_content(self, content: Gtk.Box) -> None:
        clamp = Adw.Clamp(maximum_size=DISCOVER_SEARCH_MAX_WIDTH)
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
        if not self.service.configured:
            self._search_entry.set_sensitive(False)
        clamp.set_child(self._search_entry)
        content.append(clamp)

    def _on_destroyed(self) -> None:
        self._games_gen += 1
        self._search_generation += 1
        self._search_inflight_key = None
        if self._search_timeout_id is not None:
            try:
                GLib.source_remove(self._search_timeout_id)
            except Exception:
                pass
            self._search_timeout_id = None

    # ── Top categories ───────────────────────────────────────

    def _load_top_games(self, force: bool = False) -> None:
        if not self.service.configured:
            self._games = []
            self._games_loading = False
            self._set_content(
                _message_page(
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
        self._set_content(_loading_page(_("Loading top categories…")))
        run_in_background(
            lambda: self.service.get_top_games(
                limit=DISCOVER_TOP_CATEGORIES_LIMIT, force=force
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
        if not self._search_entry.get_text().strip():
            self._render_categories()

    def _on_games_error(self, gen: int, exc: BaseException) -> None:
        if gen != self._games_gen or self._destroyed:
            return
        self._games_loading = False
        self._games = None
        if not self._search_entry.get_text().strip():
            self._set_content(
                _message_page(
                    _("Could not load categories"),
                    _error_message(exc, _("Failed to load categories.")),
                    icon_name="network-error-symbolic",
                    on_activate=lambda: self._load_top_games(force=True),
                )
            )

    def _render_categories(self) -> None:
        page = Adw.PreferencesPage()
        group, list_box = _section_group(_("Top Categories"))
        games = self._games or []
        if not games:
            list_box.append(Adw.ActionRow(title=_("No categories found")))
        for game in games:
            row = Adw.ActionRow()
            row.set_title(_escape(game["name"]))
            row.set_title_lines(1)
            row.add_css_class("action-row")
            row.set_activatable(True)
            row.add_prefix(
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
            row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            row.connect(
                "activated",
                lambda _row, gid=game["id"], gname=game["name"]: (
                    self.parent.show_category_page(gid, gname)
                    if self.parent is not None
                    else None
                ),
            )
            list_box.append(row)
        page.add(group)
        self._set_content(page)

    # ── Search ───────────────────────────────────────────────

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_generation += 1
        self._search_inflight_key = None
        self._search_text = entry.get_text().strip()
        self._search_loading_more = False
        if self._search_timeout_id is not None:
            try:
                GLib.source_remove(self._search_timeout_id)
            except Exception:
                pass
            self._search_timeout_id = None

        if not self._search_text:
            self._search_channels = []
            self._search_cursor = None
            if self._games is not None:
                self._render_categories()
            elif self._games_loading:
                self._set_content(_loading_page(_("Loading top categories…")))
            else:
                self._load_top_games()
            return

        self._search_timeout_id = GLib.timeout_add(
            SEARCH_DEBOUNCE_MS, self._start_search
        )

    def _on_search_activate(self, entry: Gtk.SearchEntry) -> None:
        if self._search_timeout_id is not None:
            try:
                GLib.source_remove(self._search_timeout_id)
            except Exception:
                pass
            self._search_timeout_id = None
        text = entry.get_text().strip()
        if text:
            self._begin_search(text, after=None, append=False)

    def _start_search(self) -> bool:
        self._search_timeout_id = None
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        text = self._search_entry.get_text().strip()
        if text:
            self._begin_search(text, after=None, append=False)
        return GLib.SOURCE_REMOVE

    def _begin_search(
        self, text: str, *, after, append: bool, force: bool = False
    ) -> None:
        if not self.service.configured:
            self._set_content(
                _message_page(
                    _("Twitch API is not configured"),
                    _("Add your Twitch credentials to search channels."),
                    icon_name="network-error-symbolic",
                )
            )
            return
        key = (text.lower(), after)
        if not force and key == self._search_inflight_key:
            return
        if append:
            if self._search_loading_more or not self._search_cursor:
                return
            self._search_scroll_value = (
                self._scrolled.get_vadjustment().get_value()
                if self._scrolled is not None
                else 0.0
            )
            if not force:
                cached = self.service.cached_search(
                    text, limit=DISCOVER_PAGE_SIZE, after=after
                )
                if cached is not None:
                    channels, cursor = cached
                    self._search_generation += 1
                    self._search_inflight_key = None
                    self._search_loading_more = False
                    self._search_channels.extend(channels)
                    self._search_cursor = cursor
                    self._render_search()
                    if self._search_scroll_value > 0:
                        GLib.idle_add(
                            self._restore_scroll, self._search_scroll_value
                        )
                    return
        elif not force:
            cached = self.service.cached_search(
                text, limit=DISCOVER_PAGE_SIZE, after=after
            )
            if cached is not None:
                channels, cursor = cached
                self._search_generation += 1
                self._search_inflight_key = None
                self._search_loading_more = False
                self._search_channels = channels
                self._search_cursor = cursor
                self._search_text = self._search_entry.get_text().strip()
                if self._search_text:
                    self._render_search()
                return

        self._search_generation += 1
        gen = self._search_generation
        self._search_inflight_key = key
        if append:
            self._search_loading_more = True
            self._render_search()
        else:
            self._search_channels = []
            self._search_cursor = None
            self._search_loading_more = False
            self._set_content(_loading_page(_("Searching channels…")))

        run_in_background(
            lambda: self.service.search_channels(
                text,
                limit=DISCOVER_PAGE_SIZE,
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
        else:
            self._search_channels = channels
        self._search_cursor = cursor
        self._search_text = self._search_entry.get_text().strip()
        if not self._search_text:
            return
        self._render_search()
        if append and self._search_scroll_value > 0:
            GLib.idle_add(self._restore_scroll, self._search_scroll_value)

    def _restore_scroll(self, value: float) -> bool:
        if not self._destroyed and self._scrolled is not None:
            self._scrolled.get_vadjustment().set_value(value)
        return GLib.SOURCE_REMOVE

    def _on_search_error(
        self, gen: int, append: bool, key, exc: BaseException
    ) -> None:
        if gen == self._search_generation and self._search_inflight_key == key:
            self._search_inflight_key = None
        if gen != self._search_generation or self._destroyed:
            return
        self._search_loading_more = False
        if append:
            self._render_search()
            self.show_toast(_("Could not load more results"), 4)
            return
        self._set_content(
            _message_page(
                _("Search failed"),
                _error_message(exc, _("Failed to search channels.")),
                icon_name="network-error-symbolic",
                on_activate=self._retry_search,
            )
        )

    def _retry_search(self) -> None:
        text = self._search_entry.get_text().strip()
        if text:
            self._begin_search(text, after=None, append=False, force=True)

    def _render_search(self) -> None:
        page = Adw.PreferencesPage()
        if not self._search_channels:
            group, list_box = _section_group(_("Channels"))
            list_box.append(
                Adw.ActionRow(
                    title=_("No channels found"),
                    subtitle=_("Try a different search"),
                )
            )
            page.add(group)
            self._set_content(page)
            return

        online = [c for c in self._search_channels if c.get("live")]
        offline = [c for c in self._search_channels if not c.get("live")]
        last_list: Gtk.ListBox | None = None
        for title, channels in ((_("Online"), online), (_("Offline"), offline)):
            if not channels:
                continue
            group, list_box = _section_group(title)
            for channel in channels:
                list_box.append(_make_channel_row(self, channel))
            page.add(group)
            last_list = list_box

        if self._search_cursor and last_list is not None:
            if self._search_loading_more:
                row = Adw.ActionRow(title=_("Loading more…"))
                row.add_prefix(Gtk.Spinner(spinning=True))
                last_list.append(row)
            else:
                row = Adw.ActionRow(title=_("Show more results"))
                row.set_title_lines(1)
                row.add_css_class("action-row")
                row.set_activatable(True)
                row.add_prefix(Gtk.Image.new_from_icon_name("go-down-symbolic"))
                row.connect(
                    "activated",
                    lambda _r: self._begin_search(
                        self._search_entry.get_text().strip(),
                        after=self._search_cursor,
                        append=True,
                    ),
                )
                last_list.append(row)
        self._set_content(page)

    def _on_refresh_clicked(self, _button) -> None:
        text = self._search_entry.get_text().strip()
        if text:
            self._begin_search(text, after=None, append=False, force=True)
        else:
            self._load_top_games(force=True)


# ── Category stream list page ───────────────────────────────


class CategoryPage(_DiscoverBasePage):
    """Live streams for one Twitch category."""

    _refresh_tooltip = _("Refresh streams")

    def __init__(self, parent, game_id: str, game_name: str, service, player):
        self.game_id = game_id
        self.game_name = game_name
        self._request_gen = 0
        self._loading = False
        self._cursor: str | None = None
        self._list_box: Gtk.ListBox | None = None
        self._show_more_row: Gtk.ListBoxRow | None = None
        self._loading_row: Gtk.ListBoxRow | None = None

        super().__init__(parent, game_name, service, player)
        self._load_page(reset=True)

    def _on_destroyed(self) -> None:
        self._request_gen += 1

    def _on_refresh_clicked(self, _button) -> None:
        self._load_page(reset=True, force=True)

    # ── Data loading ─────────────────────────────────────────

    def _load_page(self, reset: bool, force: bool = False) -> None:
        if not self.service.configured:
            self._loading = False
            self._list_box = None
            self._set_content(
                _message_page(
                    _("Twitch API is not configured"),
                    _("Add your Twitch credentials to browse live streams."),
                    icon_name="network-error-symbolic",
                )
            )
            return

        if reset:
            self._request_gen += 1
            self._loading = False
            self._cursor = None
            self._list_box = None
            self._show_more_row = None
            self._loading_row = None
            self._set_content(_loading_page(_("Loading streams…")))
        elif self._loading:
            return

        self._request_gen += 1
        gen = self._request_gen
        self._loading = True
        cursor = None if reset else self._cursor
        if not reset:
            self._remove_show_more()
            self._append_loading_row()

        run_in_background(
            lambda: self.service.get_streams_by_game(
                self.game_id,
                limit=DISCOVER_PAGE_SIZE,
                after=cursor,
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

        if reset and not streams:
            self._set_content(
                _message_page(
                    _("No live streams"),
                    _("This category has no live streams right now."),
                    icon_name="video-x-generic-symbolic",
                )
            )
            return

        self._ensure_list_page()
        for stream in streams:
            wrapper = Gtk.ListBoxRow()
            wrapper.set_child(_build_stream_card(self, stream))
            self._list_box.append(wrapper)
        self._remove_show_more()
        if cursor:
            self._append_show_more()

    def _on_streams_error(self, gen: int, reset: bool, exc: BaseException) -> None:
        if gen != self._request_gen or self._destroyed:
            return
        self._loading = False
        self._remove_loading_row()
        if reset:
            self._set_content(
                _message_page(
                    _("Could not load streams"),
                    _error_message(exc, _("Failed to load live streams.")),
                    icon_name="network-error-symbolic",
                    on_activate=lambda: self._load_page(reset=True, force=True),
                )
            )
        else:
            self.show_toast(_("Could not load more streams"), 4)
            if self._cursor:
                self._append_show_more()

    # ── List plumbing ────────────────────────────────────────

    def _ensure_list_page(self) -> None:
        if self._list_box is not None:
            return
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup()
        list_box = Gtk.ListBox()
        list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        list_box.add_css_class("streamer-list")
        group.add(list_box)
        page.add(group)
        self._list_box = list_box
        self._set_content(page)

    def _remove_show_more(self) -> None:
        if self._show_more_row is not None:
            parent = self._show_more_row.get_parent()
            if parent is not None:
                parent.remove(self._show_more_row)
            self._show_more_row = None

    def _append_show_more(self) -> None:
        if self._list_box is None:
            return
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner.add_css_class("card")
        inner.add_css_class("show-more-card")
        center = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        center.set_size_request(-1, 48)
        label = Gtk.Label(label=_("Show more…"))
        label.set_halign(Gtk.Align.CENTER)
        center.append(label)
        inner.append(center)
        click = Gtk.GestureClick.new()
        click.connect("released", lambda *_args: self._load_page(reset=False))
        inner.add_controller(click)
        wrapper = Gtk.ListBoxRow()
        wrapper.set_child(inner)
        self._show_more_row = wrapper
        self._list_box.append(wrapper)

    def _append_loading_row(self) -> None:
        if self._list_box is None:
            return
        self._remove_loading_row()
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
