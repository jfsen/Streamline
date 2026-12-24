# streamer_list.py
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

"""Streamer list rows and cards — creation, updates, avatars, thumbnails.

Rows are tracked in a per-streamer entry table rather than by stashing
attributes on GTK widgets.  ``update_rows`` reuses textually-identical
rows and rebuilds only the ones whose content or appearance changed, so
avatars/thumbnail stacks survive refresh cycles.
"""

from __future__ import annotations

import gettext
import logging
import threading
from dataclasses import dataclass, field
from html import unescape
from time import time

import requests
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from . import paths
from .cache import write_bytes_atomic
from .config import (
    CARD_AVATAR_SIZE,
    PILL_FADE_MS,
    PILL_SHOW_MS,
    ROW_AVATAR_SIZE,
    ROW_HIGHLIGHT_MS,
    STREAM_THUMBNAIL_STALE_SECONDS,
    THUMBNAIL_HEIGHT,
)
from .formatting import calculate_uptime
from .streamer_menu import build_menu_popover
from .widgets import (
    build_thumbnail_fallback,
    build_thumbnail_image,
    configure_thumbnail_area,
    ensure_app_css,
)

logger = logging.getLogger(__name__)

_ = gettext.gettext

_INFO_FIELDS = ("game", "title", "viewers", "started_at", "thumbnail_url")


@dataclass
class _RowEntry:
    """Bookkeeping for one streamer row in the online/offline lists."""

    streamer: str
    role: str  # "online-card", "online-row", "offline"
    widget: Gtk.Widget  # inner content (Adw.ActionRow or card Box)
    list_child: Gtk.Widget  # direct child of the ListBox (row or wrapper)
    signature: tuple
    is_online: bool
    avatar_overlay: Gtk.Overlay | None = None
    avatar_pixel_size: int = 0
    avatar_has_play_icon: bool = False
    avatar_applied: bool = False
    thumbnail_stack: Gtk.Stack | None = None


@dataclass
class _ThumbnailBatch:
    """Collects concurrent thumbnail downloads for one refresh cycle."""

    pending: int = 0
    results: list = field(default_factory=list)  # list of (stack, path)


class StreamerRowManager:
    """Manages the online and offline streamer ListBox widgets."""

    def __init__(self, window):
        self.window = window
        self.online_list = window.online_list
        self.offline_list = window.offline_list
        self._entries: dict[str, _RowEntry] = {}
        self._previous_online: set[str] = set()
        self._current_batch: _ThumbnailBatch | None = None
        self._timers: set[int] = set()
        self._pill_timeout_id: int | None = None

        self._build_headers()

    # ── Headers / CSS ────────────────────────────────────────

    def _build_headers(self) -> None:
        self._header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._header_box.add_css_class("streamer-group-header")

        self._header_label = Gtk.Label(label=_("Online"))
        self._header_label.add_css_class("streamer-group-header-label")
        self._header_label.set_halign(Gtk.Align.START)
        self._header_box.append(self._header_label)

        self._pill_box = Gtk.Box(spacing=0)
        self._pill_box.add_css_class("online-pill")
        self._pill_box.set_valign(Gtk.Align.CENTER)
        self._pill_box.set_visible(False)
        self._pill_plus = Gtk.Label()
        self._pill_plus.add_css_class("pill-plus")
        self._pill_minus = Gtk.Label()
        self._pill_minus.add_css_class("pill-minus")
        self._header_box.append(self._pill_box)
        self.window.online_group.add(self._header_box)

        self._offline_header_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        self._offline_header_box.add_css_class("streamer-group-header")
        self._offline_header_label = Gtk.Label(label=_("Offline"))
        self._offline_header_label.add_css_class("streamer-group-header-label")
        self._offline_header_label.set_halign(Gtk.Align.START)
        self._offline_header_box.append(self._offline_header_label)
        self.window.offline_group.add(self._offline_header_box)

    @staticmethod
    def _ensure_css(display) -> None:
        """Load common CSS from GResource — only once per process."""
        ensure_app_css(display)

    # ── Small helpers ────────────────────────────────────────

    def _display_name(self, streamer: str) -> str | None:
        twitch = self.window.twitch
        if twitch is None:
            return None
        return twitch.user_cache.get(streamer, {}).get("name")

    @staticmethod
    def _name_text(streamer: str, display_name: str | None) -> str:
        if display_name and any(ord(c) > 127 for c in display_name):
            return f"{display_name} ({streamer})"
        return display_name or streamer

    def _cached_avatar_path(self, streamer: str) -> str | None:
        twitch = self.window.twitch
        if twitch is None:
            return None
        url = twitch.user_cache.get(streamer, {}).get("profile_image_url", "")
        if not url:
            return None
        path = paths.avatar_path(streamer)
        return str(path) if path.exists() else None

    def _add_timeout(self, ms: int, callback, *args) -> int:
        holder: dict[str, int] = {}

        def _wrapper():
            self._timers.discard(holder["id"])
            return callback(*args)

        holder["id"] = GLib.timeout_add(ms, _wrapper)
        self._timers.add(holder["id"])
        return holder["id"]

    # ── Signatures / entry construction ──────────────────────

    def _signature(self, streamer: str, info: dict, role: str) -> tuple:
        show_avatars = bool(self.window.show_profile_pictures)
        display_name = self._display_name(streamer)
        if role == "offline":
            return (role, display_name, show_avatars)
        info_key = tuple(str(info.get(key, "")) for key in _INFO_FIELDS)
        if role == "online-card":
            return (
                role,
                display_name,
                show_avatars,
                info_key,
                self._thumbnail_is_stale(streamer),
            )
        return (role, display_name, show_avatars, info_key)

    def _role_for(self, streamer: str, info: dict) -> str:
        if not info:
            return "offline"
        return "online-card" if self.window.show_stream_thumbnails else "online-row"

    def _make_entry(self, streamer: str, info: dict, role: str) -> _RowEntry:
        self._ensure_css(self.window.get_display())
        signature = self._signature(streamer, info, role)
        if role == "online-card":
            entry = self._build_stream_card(streamer, info, role, signature)
        else:
            entry = self._build_action_row(streamer, info, role, signature)
        if role == "online-card":
            self._start_thumbnail_download(entry, info)
        return entry

    # ── Action rows ──────────────────────────────────────────

    def _build_action_row(
        self, streamer: str, info: dict, role: str, signature: tuple
    ) -> _RowEntry:
        row = Adw.ActionRow.new()
        display_name = self._display_name(streamer)
        row.set_title(GLib.markup_escape_text(self._name_text(streamer, display_name)))
        row.set_title_lines(1)

        is_online = role == "online-row"
        if is_online:
            row.add_css_class("online-row")
            viewers = info.get("viewers", "N/A")
            game = info.get("game", _("Unknown"))
            subtitle = _("{}\n{} viewers").format(game, viewers)
            row.set_subtitle(GLib.markup_escape_text(subtitle))

            raw_title = info.get("title", _("No title"))
            title = unescape(raw_title)
            started_at = info.get("started_at")
            if started_at:
                uptime = calculate_uptime(started_at)
            else:
                uptime = info.get("uptime", "N/A")
            row.set_tooltip_text(_("Title: {}\nUptime: {}").format(title, uptime))
        else:
            row.add_css_class("offline-row")

        entry = _RowEntry(
            streamer=streamer,
            role=role,
            widget=row,
            list_child=row,
            signature=signature,
            is_online=is_online,
        )
        self._add_action_row_buttons(row, entry, display_name)
        return entry

    def _add_action_row_buttons(
        self, row: Adw.ActionRow, entry: _RowEntry, display_name: str | None
    ) -> None:
        row.add_css_class("action-row")
        streamer = entry.streamer

        if self.window.show_profile_pictures:
            button, overlay, had_avatar = self._build_avatar_play_button(
                streamer,
                display_name,
                entry.is_online,
                ROW_AVATAR_SIZE,
                play_icon_on_avatar=entry.is_online,
            )
            row.add_prefix(button)
            entry.avatar_overlay = overlay
            entry.avatar_pixel_size = ROW_AVATAR_SIZE
            entry.avatar_has_play_icon = entry.is_online
            entry.avatar_applied = had_avatar
        else:
            row.add_prefix(
                self._build_plain_play_button(streamer, display_name, entry.is_online)
            )

        row.add_suffix(self._make_browser_button(streamer))
        row.add_suffix(self._make_menu_button(streamer))

    def _build_plain_play_button(
        self, streamer: str, display_name: str | None, is_online: bool
    ) -> Gtk.Button:
        button = Gtk.Button(icon_name="media-playback-start-symbolic")
        button.add_css_class("flat")
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(_("Play stream"))
        if not is_online:
            button.add_css_class("offline-stream-button")
        button.connect("clicked", lambda _b: self._play_stream(streamer, display_name))
        return button

    def _play_stream(self, streamer: str, display_name: str | None) -> None:
        self.window.player.play_content(
            f"twitch.tv/{streamer}", is_vod=False, display_name=display_name
        )

    def _build_avatar_play_button(
        self,
        streamer: str,
        display_name: str | None,
        is_online: bool,
        pixel_size: int,
        play_icon_on_avatar: bool,
        valign=Gtk.Align.CENTER,
    ) -> tuple[Gtk.Button, Gtk.Overlay, bool]:
        button = Gtk.Button()
        button.add_css_class("flat")
        button.add_css_class("avatar-play-button")
        button.set_valign(valign)
        if is_online:
            button.set_tooltip_text(_("Play stream"))
        button.set_overflow(Gtk.Overflow.HIDDEN)
        if not is_online:
            button.add_css_class("offline-stream-button")
        button.connect("clicked", lambda _b: self._play_stream(streamer, display_name))

        overlay = Gtk.Overlay()
        overlay.set_overflow(Gtk.Overflow.HIDDEN)
        overlay.add_css_class("avatar-overlay")

        avatar_path = self._cached_avatar_path(streamer)
        if avatar_path:
            pic = Gtk.Image.new_from_file(avatar_path)
            pic.set_pixel_size(pixel_size)
            overlay.set_child(pic)
            if play_icon_on_avatar:
                icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
                icon.add_css_class("avatar-play-icon")
                overlay.add_overlay(icon)
        else:
            placeholder = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
            placeholder.set_pixel_size(pixel_size // 2)
            overlay.set_child(placeholder)
        button.set_child(overlay)
        return button, overlay, avatar_path is not None

    def _make_browser_button(self, streamer: str) -> Gtk.Button:
        button = Gtk.Button(icon_name="web-browser-symbolic")
        button.add_css_class("flat")
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(_("Open in browser"))
        button.connect("clicked", lambda _b: self.window.open_stream_in_browser(streamer))
        return button

    def _make_menu_button(self, streamer: str) -> Gtk.MenuButton:
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("view-more-symbolic")
        menu_button.add_css_class("flat")
        menu_button.set_valign(Gtk.Align.CENTER)
        menu_button.set_tooltip_text(_("More"))
        menu_button.set_popover(build_menu_popover(self.window, streamer))
        return menu_button

    # ── Stream cards ─────────────────────────────────────────

    def _build_stream_card(
        self, streamer: str, info: dict, role: str, signature: tuple
    ) -> _RowEntry:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("card")

        # ── Thumbnail ───────────────────────────────────────
        thumb_url = info.get("thumbnail_url", "")
        thumb_path = paths.stream_thumbnail_path(streamer) if thumb_url else None
        if thumb_path is not None and thumb_path.exists():
            old_page = configure_thumbnail_area(
                build_thumbnail_image(thumb_path), THUMBNAIL_HEIGHT
            )
        else:
            old_page = configure_thumbnail_area(
                build_thumbnail_fallback(), THUMBNAIL_HEIGHT
            )

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(400)
        stack.set_hexpand(True)
        stack.set_size_request(-1, THUMBNAIL_HEIGHT)
        stack.add_css_class("thumbnail-stack")
        stack.add_named(old_page, "placeholder")
        stack.set_visible_child_name("placeholder")
        card.append(stack)

        # ── Text area ───────────────────────────────────────
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_box.set_margin_start(10)
        text_box.set_margin_end(10)
        text_box.set_margin_top(8)
        text_box.set_margin_bottom(8)

        display_name = self._display_name(streamer)
        viewers = info.get("viewers", "N/A")
        game = info.get("game", _("No category"))
        show_avatars = bool(self.window.show_profile_pictures)

        entry = _RowEntry(
            streamer=streamer,
            role=role,
            widget=card,
            list_child=Gtk.ListBoxRow(),
            signature=signature,
            is_online=True,
            thumbnail_stack=stack,
        )
        entry.list_child.set_child(card)

        if show_avatars:
            top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            avatar_button, overlay, had_avatar = self._build_avatar_play_button(
                streamer,
                display_name,
                True,
                CARD_AVATAR_SIZE,
                play_icon_on_avatar=True,
                valign=Gtk.Align.START,
            )
            top_row.append(avatar_button)
            top_row.append(
                self._build_card_name_block(streamer, display_name, game, viewers)
            )
            text_box.append(top_row)
            entry.avatar_overlay = overlay
            entry.avatar_pixel_size = CARD_AVATAR_SIZE
            entry.avatar_has_play_icon = True
            entry.avatar_applied = had_avatar
        else:
            text_box.append(
                self._build_card_name_block(streamer, display_name, game, viewers)
            )

        raw_title = info.get("title", _("No title"))
        title = unescape(raw_title)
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

        # ── Bottom row: uptime + action buttons ────────────
        bottom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bottom_row.set_margin_top(4)

        started_at = info.get("started_at")
        if started_at and self.window.twitch is not None:
            uptime = calculate_uptime(started_at)
        else:
            uptime = info.get("uptime", "")

        uptime_label = Gtk.Label(label=uptime, xalign=0, hexpand=True)
        uptime_label.add_css_class("dim-label")
        uptime_label.add_css_class("caption")
        bottom_row.append(uptime_label)

        if not show_avatars:
            bottom_row.append(
                self._build_plain_play_button(streamer, display_name, True)
            )
        bottom_row.append(self._make_browser_button(streamer))
        bottom_row.append(self._make_menu_button(streamer))

        text_box.append(bottom_row)
        card.append(text_box)
        return entry

    def _build_card_name_block(
        self,
        streamer: str,
        display_name: str | None,
        game: str,
        viewers,
    ) -> Gtk.Box:
        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_col.set_valign(Gtk.Align.CENTER)

        name_label = Gtk.Label(
            label=self._name_text(streamer, display_name),
            xalign=0,
            ellipsize=Pango.EllipsizeMode.END,
            lines=1,
        )
        name_label.add_css_class("heading")
        text_col.append(name_label)

        meta_label = Gtk.Label(
            label=_("{} — {} viewers").format(game, viewers),
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD,
        )
        meta_label.add_css_class("dim-label")
        meta_label.add_css_class("caption")
        text_col.append(meta_label)
        return text_col

    # ── Avatars ──────────────────────────────────────────────

    def set_avatar(self, streamer: str, path: str) -> None:
        """Swap a streamer's placeholder for its avatar image.

        Called from the background downloader via GLib.idle_add.
        """
        entry = self._entries.get(streamer)
        if (
            entry is None
            or entry.avatar_overlay is None
            or entry.avatar_applied
        ):
            return
        overlay = entry.avatar_overlay
        pic = Gtk.Image.new_from_file(path)
        pic.set_pixel_size(entry.avatar_pixel_size)
        overlay.set_child(pic)
        if entry.avatar_has_play_icon:
            icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
            icon.add_css_class("avatar-play-icon")
            overlay.add_overlay(icon)
        entry.avatar_applied = True

    # ── Stream thumbnails ────────────────────────────────────

    @staticmethod
    def _thumbnail_is_stale(streamer: str) -> bool:
        thumb = paths.stream_thumbnail_path(streamer)
        try:
            age = time() - thumb.stat().st_mtime
        except OSError:
            return True
        return age > STREAM_THUMBNAIL_STALE_SECONDS

    def _start_thumbnail_download(self, entry: _RowEntry, info: dict) -> None:
        thumb_url = info.get("thumbnail_url", "")
        if not thumb_url or entry.thumbnail_stack is None:
            return
        if not self._thumbnail_is_stale(entry.streamer):
            return
        batch = self._current_batch
        if batch is None:
            return
        batch.pending += 1
        threading.Thread(
            target=self._download_stream_thumbnail,
            args=(
                thumb_url,
                paths.stream_thumbnail_path(entry.streamer),
                entry.thumbnail_stack,
                batch,
            ),
            daemon=True,
            name="stream-thumbnail",
        ).start()

    def _download_stream_thumbnail(self, url, path, stack, batch) -> None:
        try:
            sized_url = url.replace("{width}", "640").replace("{height}", "360")
            response = requests.get(sized_url, timeout=10)
            response.raise_for_status()
            if not write_bytes_atomic(path, response.content):
                raise OSError("could not write thumbnail")
            GLib.idle_add(self._on_thumbnail_downloaded, stack, path, batch)
        except Exception:
            logger.warning("Failed to download thumbnail for %s", path.stem)
            GLib.idle_add(self._on_thumbnail_downloaded, stack, None, batch)

    def _on_thumbnail_downloaded(self, stack, path, batch: _ThumbnailBatch) -> bool:
        if batch is not self._current_batch:
            return GLib.SOURCE_REMOVE  # stale batch — ignore
        if path is not None and path.exists():
            batch.results.append((stack, path))
        batch.pending -= 1
        if batch.pending <= 0:
            self._apply_all_thumbnails(batch)
            self._current_batch = None
        return GLib.SOURCE_REMOVE

    def _apply_all_thumbnails(self, batch: _ThumbnailBatch) -> None:
        count = len(batch.results)
        if count:
            logger.debug("Applying %d new thumbnail(s)", count)
        for stack, path in batch.results:
            try:
                texture = Gdk.Texture.new_from_filename(str(path))
            except Exception:
                continue
            if texture is None:
                continue
            new_pic = configure_thumbnail_area(
                Gtk.Picture.new_for_paintable(texture), THUMBNAIL_HEIGHT
            )
            old_live = stack.get_child_by_name("live")
            if old_live is not None:
                stack.remove(old_live)
            stack.add_named(new_pic, "live")
            stack.set_visible_child_name("live")

    # ── Row CRUD ─────────────────────────────────────────────

    def add_new_streamer(self, username: str):
        """Insert a new offline streamer row in alphabetical order."""
        lower = username.lower()
        for existing in self._entries.values():
            if existing.streamer.lower() == lower:
                return existing.list_child
        entry = self._make_entry(username, {}, "offline")
        self._entries[username] = entry

        by_child = {e.list_child: e for e in self._entries.values()}
        index = 0
        child = self.offline_list.get_first_child()
        while child is not None:
            other = by_child.get(child)
            if other is not None and other.streamer.lower() > username.lower():
                break
            index += 1
            child = child.get_next_sibling()

        self.offline_list.insert(entry.list_child, index)
        return entry.list_child

    def remove_streamer_row(self, username: str) -> None:
        """Remove a streamer's row from the UI."""
        entry = self._entries.pop(username, None)
        if entry is None:
            return
        parent = entry.list_child.get_parent()
        if parent is not None:
            parent.remove(entry.list_child)

    def update_rows(self, online_streamers, offline_streamers, streamer_info) -> None:
        """Update the online and offline streamer lists.

        Rows whose content and appearance haven't changed are reused;
        only changed rows are rebuilt.
        """
        online = sorted(online_streamers, key=str.lower)
        offline = sorted(offline_streamers, key=str.lower)

        current_online = set(online)
        new_online: set[str] = set()
        new_offline: set[str] = set()
        if self._previous_online:
            new_online = current_online - self._previous_online
            new_offline = self._previous_online - current_online
        self._previous_online = current_online

        show_thumbnails = bool(self.window.show_stream_thumbnails)
        if show_thumbnails:
            self.online_list.remove_css_class("boxed-list")
        else:
            self.online_list.add_css_class("boxed-list")

        scrolled = self.online_list.get_ancestor(Gtk.ScrolledWindow)
        scroll_value = (
            scrolled.get_vadjustment().get_value() if scrolled is not None else 0.0
        )

        self._current_batch = _ThumbnailBatch()

        new_entries: dict[str, _RowEntry] = {}
        online_entries: list[_RowEntry] = []
        offline_entries: list[_RowEntry] = []

        for streamer in online:
            info = streamer_info.get(streamer, {})
            role = self._role_for(streamer, info)
            entry = self._reuse_or_create(streamer, info, role)
            new_entries[streamer] = entry
            online_entries.append(entry)

        for streamer in offline:
            entry = self._reuse_or_create(streamer, {}, "offline")
            new_entries[streamer] = entry
            offline_entries.append(entry)

        self._entries = new_entries
        self._sync_list(self.online_list, online_entries)
        self._sync_list(self.offline_list, offline_entries)

        for entry in online_entries:
            if entry.streamer in new_online:
                entry.widget.add_css_class("just-went-online")
                self._add_timeout(
                    ROW_HIGHLIGHT_MS, self._start_highlight_fade, entry.widget
                )

        if new_online or new_offline:
            self._show_pill(len(new_online), len(new_offline))

        if scroll_value > 0 and scrolled is not None:
            GLib.idle_add(self._restore_scroll, scrolled, scroll_value)

    def _reuse_or_create(self, streamer: str, info: dict, role: str) -> _RowEntry:
        existing = self._entries.get(streamer)
        signature = self._signature(streamer, info, role)
        if (
            existing is not None
            and existing.role == role
            and existing.signature == signature
        ):
            return existing
        return self._make_entry(streamer, info, role)

    @staticmethod
    def _sync_list(list_box: Gtk.ListBox, entries: list[_RowEntry]) -> None:
        while child := list_box.get_first_child():
            list_box.remove(child)
        for entry in entries:
            list_box.append(entry.list_child)

    @staticmethod
    def _restore_scroll(scrolled: Gtk.ScrolledWindow, value: float) -> bool:
        scrolled.get_vadjustment().set_value(value)
        return GLib.SOURCE_REMOVE

    # ── Highlight / pill timers ──────────────────────────────

    def _start_highlight_fade(self, row: Gtk.Widget) -> bool:
        row.add_css_class("highlight-fading")
        self._add_timeout(PILL_FADE_MS, self._clear_highlight, row)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _clear_highlight(row: Gtk.Widget) -> bool:
        row.remove_css_class("just-went-online")
        row.remove_css_class("highlight-fading")
        return GLib.SOURCE_REMOVE

    def _show_pill(self, went_online: int, went_offline: int) -> None:
        while child := self._pill_box.get_first_child():
            self._pill_box.remove(child)

        if went_online:
            self._pill_plus.set_label(f"+{went_online}")
            self._pill_plus.remove_css_class("pill-solo")
            if not went_offline:
                self._pill_plus.add_css_class("pill-solo")
            self._pill_box.append(self._pill_plus)

        if went_offline:
            self._pill_minus.set_label(f"−{went_offline}")
            self._pill_minus.remove_css_class("pill-solo")
            if not went_online:
                self._pill_minus.add_css_class("pill-solo")
            self._pill_box.append(self._pill_minus)

        self._pill_box.remove_css_class("fading")
        self._pill_box.set_visible(True)

        if self._pill_timeout_id is not None:
            try:
                GLib.source_remove(self._pill_timeout_id)
            except Exception:
                pass
        self._pill_timeout_id = GLib.timeout_add(
            PILL_SHOW_MS, self._start_pill_fade
        )

    def _start_pill_fade(self) -> bool:
        self._pill_box.add_css_class("fading")
        self._pill_timeout_id = GLib.timeout_add(PILL_FADE_MS, self._hide_pill)
        return GLib.SOURCE_REMOVE

    def _hide_pill(self) -> bool:
        self._pill_box.set_visible(False)
        self._pill_box.remove_css_class("fading")
        self._pill_timeout_id = None
        return GLib.SOURCE_REMOVE

    def shutdown(self) -> None:
        """Cancel outstanding timers when the window closes."""
        for timer_id in list(self._timers):
            try:
                GLib.source_remove(timer_id)
            except Exception:
                pass
        self._timers.clear()
        if self._pill_timeout_id is not None:
            try:
                GLib.source_remove(self._pill_timeout_id)
            except Exception:
                pass
            self._pill_timeout_id = None
