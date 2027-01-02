# clip_page.py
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

"""Clips browser page — cached loading, thumbnail cards, playback."""

import gettext
import logging
from datetime import UTC, datetime, timedelta

import requests
from gi.repository import Adw, GLib, Gtk, Pango

from . import paths
from .cache import CACHE_SCHEMA_VERSION, JsonFile
from .card_grid import ResponsiveCardGrid, build_show_more_footer
from .config import (
    CLIP_CACHE_TTL_SECONDS,
    CLIP_PAGE_SIZE,
    CLIP_REFRESH_COOLDOWN_SECONDS,
    CLIP_TIME_FILTERS,
    ROW_LIST_MARGIN,
    ROW_LIST_MAX_WIDTH,
    THUMBNAIL_DISPLAY_HEIGHT,
)
from .formatting import format_date
from .tasks import run_in_background
from .thumbnails import build_async_thumbnail
from .widgets import open_uri_in_browser

_ = gettext.gettext
logger = logging.getLogger(__name__)

_TIME_RANGE_LABELS = {
    "all": _("All time"),
    "24h": _("Last 24 hours"),
    "7d": _("Last 7 days"),
    "30d": _("Last 30 days"),
    "90d": _("Last 90 days"),
}



@Gtk.Template(resource_path="/org/jfsen/Streamline/clip_page.ui")
class ClipPage(Adw.NavigationPage):
    """Displays a streamer's clips with thumbnails and inline actions."""

    __gtype_name__ = "ClipPage"

    # Template children
    content_box = Gtk.Template.Child()
    list_clamp = Gtk.Template.Child()
    list_box = Gtk.Template.Child()
    toast_overlay = Gtk.Template.Child()
    refresh_button = Gtk.Template.Child()
    filter_button = Gtk.Template.Child()

    def __init__(self, parent, streamer, display_name, twitch, player):
        super().__init__(title=_("{}'s Clips").format(display_name))

        self.parent = parent
        self.streamer = streamer
        self._display_name = display_name
        self.twitch = twitch
        self.player = player

        self._settings = getattr(parent, "settings", None)
        self._settings_handler_id = None
        self._cleaned = False
        self._all_clips = []
        self._visible_clips = []
        self._shown_count = 0
        self._show_more_row = None
        self._time_range = "all"
        self._load_gen = 0
        self._show_thumbnails = True

        self.list_clamp.set_maximum_size(ROW_LIST_MAX_WIDTH)
        self.list_clamp.set_margin_start(ROW_LIST_MARGIN)
        self.list_clamp.set_margin_end(ROW_LIST_MARGIN)
        self.list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.list_box.add_css_class("streamer-list")
        self._grid = ResponsiveCardGrid()

        self._filter_popover = Gtk.Popover()
        self._filter_popover.set_has_arrow(False)
        self._filter_popover.add_css_class("clip-filter-popover")
        self._filter_popover.connect(
            "notify::visible", self._on_filter_popover_visible
        )
        self.filter_button.set_popover(self._filter_popover)

        self.refresh_button.connect("clicked", self._on_refresh_clicked)

        if self._settings is not None:
            self._show_thumbnails = self._settings.get_boolean(
                "show-vod-thumbnails"
            )
            self._settings_handler_id = self._settings.connect(
                "changed::show-vod-thumbnails",
                self._on_thumbnail_setting_changed,
            )

        self._load_clips()

    # ── Lifecycle ────────────────────────────────────────────

    def cleanup(self) -> None:
        """Stop pending work and release list contents."""
        if self._cleaned:
            return
        self._cleaned = True
        if self._settings is not None and self._settings_handler_id is not None:
            try:
                if self._settings.handler_is_connected(self._settings_handler_id):
                    self._settings.disconnect(self._settings_handler_id)
            except (TypeError, ValueError):
                pass
        self._settings_handler_id = None
        self._settings = None
        self._load_gen += 1
        self._all_clips = []
        self._visible_clips = []
        self._shown_count = 0
        self._clear_list()

    def _on_thumbnail_setting_changed(self, settings, key) -> None:
        if self._cleaned:
            return
        self._show_thumbnails = settings.get_boolean(key)
        if self._all_clips:
            self._render_current()

    def show_toast(self, message, timeout=2):
        """Show a toast notification in the clips page."""
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self.toast_overlay.add_toast(toast)

    # ── Cache ────────────────────────────────────────────────

    def get_cache_path(self):
        return paths.clip_cache_path(self.streamer, self._time_range)

    def load_cached_clips(self):
        """Load clips from cache if available and not expired."""
        data = JsonFile(self.get_cache_path()).read()
        if not isinstance(data, dict):
            return None
        schema = data.get("schema")
        if schema is not None and schema != CACHE_SCHEMA_VERSION:
            return None
        try:
            cache_time = datetime.fromisoformat(data["timestamp"])
            if cache_time.tzinfo is None:
                cache_time = cache_time.replace(tzinfo=UTC)
            if (
                (datetime.now(UTC) - cache_time).total_seconds()
                > CLIP_CACHE_TTL_SECONDS
            ):
                return None
            clips = data["clips"]
            return clips if isinstance(clips, list) else None
        except (KeyError, TypeError, ValueError):
            return None

    def save_clips_cache(self, clips, time_range=None) -> None:
        JsonFile(
            paths.clip_cache_path(self.streamer, time_range or self._time_range)
        ).write(
            {
                "schema": CACHE_SCHEMA_VERSION,
                "timestamp": datetime.now(UTC).isoformat(),
                "clips": clips,
            }
        )

    def _invalidate_clips_cache(self) -> None:
        JsonFile(self.get_cache_path()).delete()

    # ── Loading ──────────────────────────────────────────────

    def _use_grid(self, enabled: bool) -> None:
        self.list_clamp.set_visible(not enabled)
        if enabled:
            if self._grid.get_parent() is None:
                self.content_box.append(self._grid)
        elif self._grid.get_parent() is not None:
            self.content_box.remove(self._grid)

    def _clear_list(self) -> None:
        self._remove_show_more()
        while row := self.list_box.get_first_child():
            self.list_box.remove(row)
        self._grid.clear()

    def _remove_show_more(self) -> None:
        if self._show_more_row is not None:
            parent = self._show_more_row.get_parent()
            if parent is not None:
                parent.remove(self._show_more_row)
            self._show_more_row = None

    def _show_spinner(self) -> None:
        self._clear_list()
        self._use_grid(False)
        self.list_box.add_css_class("boxed-list")
        row = Adw.ActionRow(title=_("Loading clips…"))
        spinner = Gtk.Spinner(spinning=True)
        row.add_prefix(spinner)
        self.list_box.append(row)

    def _show_error_row(self, title, subtitle) -> None:
        self._clear_list()
        self._use_grid(False)
        self.list_box.add_css_class("boxed-list")
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        row.set_activatable(True)
        row.add_prefix(Gtk.Image.new_from_icon_name("network-error-symbolic"))
        row.connect("activated", lambda _r: self._load_clips())
        self.list_box.append(row)

    @staticmethod
    def _time_bounds(time_range):
        days = dict(CLIP_TIME_FILTERS).get(time_range)
        if days is None:
            return None, None
        now = datetime.now(UTC)
        start = now - timedelta(days=days)
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        return start.strftime(fmt), now.strftime(fmt)

    def _load_clips(self) -> None:
        """Load clips — cache check is instant, network is async."""
        self._load_gen += 1
        gen = self._load_gen
        cached_clips = self.load_cached_clips()
        if cached_clips is not None:
            logger.debug(
                "Using %s cached clips for %s (%s)",
                len(cached_clips),
                self.streamer,
                self._time_range,
            )
            self.display_clips(cached_clips)
            return

        if self.twitch is None:
            self._show_error_row(
                _("Error Loading Clips"),
                _("Twitch API is not configured."),
            )
            return

        logger.debug(
            "Cache miss for %s (%s), fetching clips from API",
            self.streamer,
            self._time_range,
        )
        self._show_spinner()
        started_at, ended_at = self._time_bounds(self._time_range)
        time_range = self._time_range
        run_in_background(
            lambda: self._fetch_clips(gen, time_range, started_at, ended_at),
            on_done=self._on_clips_fetched,
            on_error=lambda exc: self._on_clips_error(gen, exc),
            name="clips-fetch",
        )

    def _fetch_clips(self, gen, time_range, started_at, ended_at):
        clips = self.twitch.get_user_clips(
            self.streamer,
            started_at=started_at,
            ended_at=ended_at,
        )
        self.save_clips_cache(clips, time_range)
        return gen, clips

    def _on_clips_fetched(self, result) -> None:
        gen, clips = result
        if self._cleaned or gen != self._load_gen:
            return
        self.display_clips(clips)

    def _on_clips_error(self, gen, exc: BaseException) -> None:
        if self._cleaned or gen != self._load_gen:
            return
        self._invalidate_clips_cache()
        if isinstance(exc, requests.ConnectionError):
            logger.warning("Clip fetch failed for %s: network error", self.streamer)
            self._show_error_row(
                _("Error Loading Clips"),
                _("No internet connection. Check your network and try again."),
            )
        else:
            logger.warning("Clip fetch failed for %s: %s", self.streamer, exc)
            self._show_error_row(
                _("Error Loading Clips"),
                GLib.markup_escape_text(str(exc)),
            )

    def _on_refresh_clicked(self, _button) -> None:
        """Refresh clips from network, with a short cooldown."""
        cache_path = self.get_cache_path()
        mtime = JsonFile(cache_path).mtime()
        if mtime is not None:
            remaining = CLIP_REFRESH_COOLDOWN_SECONDS - (
                datetime.now(UTC).timestamp() - mtime
            )
            if remaining > 0:
                self.show_toast(
                    _("Please wait {}s before refreshing").format(int(remaining))
                )
                return
        self._invalidate_clips_cache()
        self._load_clips()

    # ── Rendering ────────────────────────────────────────────

    def _clip_meta(self, clip) -> str:
        parts = []
        created_at = clip.get("created_at", "")
        if created_at:
            parts.append(format_date(created_at))
        view_count = clip.get("view_count", 0)
        parts.append(_("{} views").format(view_count))
        return " • ".join(parts)

    def _make_clip_buttons(self, clip):
        play_button = Gtk.Button(icon_name="media-playback-start-symbolic")
        play_button.add_css_class("flat")
        play_button.set_valign(Gtk.Align.CENTER)
        play_button.set_tooltip_text(_("Play clip"))
        play_button.connect("clicked", lambda _b, c=clip: self.play_clip(c))

        browser_button = Gtk.Button(icon_name="web-browser-symbolic")
        browser_button.add_css_class("flat")
        browser_button.set_valign(Gtk.Align.CENTER)
        browser_button.set_tooltip_text(_("Open clip in browser"))
        browser_button.connect(
            "clicked", lambda _b, c=clip: self.open_in_browser(c)
        )
        return play_button, browser_button

    def _build_clip_card(self, clip) -> Gtk.Box:
        """Build a card-style row with thumbnail, title, metadata, and buttons."""
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        row.add_css_class("card")
        row.append(
            build_async_thumbnail(
                clip.get("thumbnail_url", ""),
                height=THUMBNAIL_DISPLAY_HEIGHT,
                expand=True,
            )
        )

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_box.set_margin_start(10)
        text_box.set_margin_end(10)
        text_box.set_margin_top(8)
        text_box.set_margin_bottom(8)

        title = clip.get("title") or _("Untitled clip")
        title_label = Gtk.Label(
            label=title,
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD,
            max_width_chars=28,
            ellipsize=Pango.EllipsizeMode.END,
            lines=2,
        )
        title_label.add_css_class("heading")
        title_label.set_tooltip_text(title)
        text_box.append(title_label)

        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        meta_row.set_margin_top(2)
        meta_label = Gtk.Label(
            label=self._clip_meta(clip),
            xalign=0,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.END,
        )
        meta_label.add_css_class("dim-label")
        meta_label.add_css_class("caption")
        meta_row.append(meta_label)

        for button in self._make_clip_buttons(clip):
            meta_row.append(button)

        text_box.append(meta_row)
        row.append(text_box)
        return row

    def _build_clip_row(self, clip) -> Gtk.Widget:
        title = clip.get("title") or _("Untitled clip")
        row = Adw.ActionRow(
            title=GLib.markup_escape_text(title),
            subtitle=self._clip_meta(clip),
        )
        row.set_title_lines(1)
        row.set_tooltip_text(title)
        for button in self._make_clip_buttons(clip):
            row.add_suffix(button)
        return row


    def display_clips(self, clips) -> None:
        """Store clips and render the first page."""
        self._all_clips = list(clips)
        self._render_current()

    def _render_current(self) -> None:
        self._visible_clips = list(self._all_clips)
        self._shown_count = 0
        self._render_initial(self._visible_clips)

    def _render_initial(self, clips) -> None:
        self._clear_list()

        if not clips:
            self._use_grid(False)
            self.list_box.add_css_class("boxed-list")
            row = Adw.ActionRow(
                title=_("No clips found"),
                subtitle=_("This channel has no clips available"),
            )
            row.add_prefix(Gtk.Image.new_from_icon_name("video-x-generic-symbolic"))
            self.list_box.append(row)
            return

        if self._show_thumbnails:
            self._use_grid(True)
            count = min(CLIP_PAGE_SIZE, len(clips))
            for clip in clips[:count]:
                self._grid.append_card(self._build_clip_card(clip))
            self._shown_count = count
            if count < len(clips):
                self._append_show_more()
            return

        self._use_grid(False)
        self.list_box.add_css_class("boxed-list")
        for clip in clips:
            self.list_box.append(self._build_clip_row(clip))
        self._shown_count = len(clips)

    def _on_show_more(self, *_args) -> None:
        """Append the next batch of clips without rebuilding."""
        self._remove_show_more()
        start = self._shown_count
        end = min(start + CLIP_PAGE_SIZE, len(self._visible_clips))
        for clip in self._visible_clips[start:end]:
            self._grid.append_card(self._build_clip_card(clip))
        self._shown_count = end

        if end < len(self._visible_clips):
            self._append_show_more()

    def _append_show_more(self) -> None:
        self._remove_show_more()
        footer = build_show_more_footer(_("Show more…"), self._on_show_more)
        self._show_more_row = footer
        self.content_box.append(footer)

    # ── Sort / time filter ───────────────────────────────────

    def _on_filter_popover_visible(self, popover, _pspec) -> None:
        if popover.get_visible():
            self._rebuild_filter_popover()

    def _make_choice_row(self, label_text, active, callback) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        label = Gtk.Label(label=label_text, xalign=0, hexpand=True)
        box.append(label)
        check = Gtk.Image.new_from_icon_name("object-select-symbolic")
        check.set_visible(active)
        check.add_css_class("language-check")
        box.append(check)
        row.set_child(box)
        click = Gtk.GestureClick.new()
        click.connect("released", lambda *_args: callback())
        row.add_controller(click)
        return row

    def _add_filter_section(self, content, title, options, current, setter):
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("caption")
        heading.add_css_class("dim-label")
        heading.set_margin_start(12)
        heading.set_margin_end(12)
        heading.set_margin_bottom(2)
        content.append(heading)

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("clip-filter-list")
        for key, label in options:
            listbox.append(
                self._make_choice_row(
                    label, key == current, lambda k=key: setter(k)
                )
            )
        content.append(listbox)

    def _rebuild_filter_popover(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(6)
        content.set_margin_bottom(6)
        self._add_filter_section(
            content,
            _("Time range"),
            [
                (key, _TIME_RANGE_LABELS[key])
                for key, _days in CLIP_TIME_FILTERS
            ],
            self._time_range,
            self._select_time_range,
        )
        self._filter_popover.set_child(content)

    def _select_time_range(self, time_range) -> None:
        self._filter_popover.popdown()
        if time_range == self._time_range:
            return
        self._time_range = time_range
        self._load_clips()

    # ── Actions ──────────────────────────────────────────────

    def play_clip(self, clip) -> None:
        """Play clip using streamlink."""
        title = " — ".join(
            part for part in (self._display_name, clip.get("title")) if part
        )
        self.player.play_content(
            clip["url"], is_vod=True, is_clip=True, title=title or None
        )

    def open_in_browser(self, clip) -> None:
        open_uri_in_browser(
            self.get_root(), clip["url"], description="clip"
        )
