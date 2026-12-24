# vod_page.py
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

"""VOD browser page — cached loading, thumbnail previews, playback."""

import gettext
import hashlib
import logging
import threading
from datetime import datetime, timezone

import requests
from gi.repository import Adw, GLib, Gtk, Pango

from . import paths
from .cache import JsonFile, write_bytes_atomic
from .config import THUMBNAIL_HEIGHT, VOD_CACHE_TTL, VOD_REFRESH_COOLDOWN
from .formatting import format_date, format_duration
from .tasks import run_in_background
from .widgets import (
    build_thumbnail_fallback,
    build_thumbnail_image,
    configure_thumbnail_area,
    replace_box_child,
)

_ = gettext.gettext
logger = logging.getLogger(__name__)


@Gtk.Template(resource_path="/org/jfsen/Streamline/vod_page.ui")
class VODPage(Adw.NavigationPage):
    """Displays a streamer's recent VODs with thumbnails and inline playback."""

    __gtype_name__ = "VODPage"

    VODS_PER_PAGE = 10

    # Template children
    list_box = Gtk.Template.Child()
    toast_overlay = Gtk.Template.Child()
    refresh_button = Gtk.Template.Child()

    def __init__(self, parent, streamer, display_name, twitch, player):
        super().__init__(title=_("{}'s VODs").format(display_name))

        self.parent = parent
        self.streamer = streamer
        self.twitch = twitch
        self.player = player

        self._settings = getattr(parent, "settings", None)
        self._settings_handler_id = None
        self._cleaned = False
        self._all_vods = []
        self._shown_count = 0
        self._show_more_row = None

        self.list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.list_box.add_css_class("boxed-list")
        self.list_box.add_css_class("streamer-list")

        self.connect("hidden", self._on_hidden)
        self.refresh_button.connect("clicked", self._on_refresh_clicked)

        self._show_thumbnails = True
        if self._settings is not None:
            self._show_thumbnails = self._settings.get_boolean("show-vod-thumbnails")
            self._settings_handler_id = self._settings.connect(
                "changed::show-vod-thumbnails", self._on_thumbnail_setting_changed
            )

        self._load_vods()

    # ── Lifecycle ────────────────────────────────────────────

    def _on_hidden(self, _page) -> None:
        """Stop pending work and release settings handlers."""
        self._cleaned = True
        if self._settings is not None and self._settings_handler_id is not None:
            try:
                if self._settings.handler_is_connected(self._settings_handler_id):
                    self._settings.disconnect(self._settings_handler_id)
            except (TypeError, ValueError):
                pass
        self._settings_handler_id = None
        self._settings = None
        self._clear_list()

    def show_toast(self, message, timeout=2):
        """Show a toast notification in the VOD page."""
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self.toast_overlay.add_toast(toast)

    # ── Cache ────────────────────────────────────────────────

    def get_cache_path(self):
        return paths.vod_cache_path(self.streamer)

    def load_cached_vods(self):
        """Load VODs from cache if available and not expired."""
        data = JsonFile(self.get_cache_path()).read()
        if not isinstance(data, dict):
            return None
        try:
            cache_time = datetime.fromisoformat(data["timestamp"])
            if cache_time.tzinfo is None:
                cache_time = cache_time.replace(tzinfo=timezone.utc)
            if (
                datetime.now(timezone.utc) - cache_time
            ).total_seconds() > VOD_CACHE_TTL:
                return None
            vods = data["vods"]
            return vods if isinstance(vods, list) else None
        except (KeyError, TypeError, ValueError):
            return None

    def save_vods_cache(self, vods) -> None:
        JsonFile(self.get_cache_path()).write(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "vods": vods,
            }
        )

    def _invalidate_vods_cache(self) -> None:
        JsonFile(self.get_cache_path()).delete()

    # ── Loading ──────────────────────────────────────────────

    def _clear_list(self) -> None:
        while row := self.list_box.get_first_child():
            self.list_box.remove(row)

    def _show_spinner(self) -> None:
        self._clear_list()
        row = Adw.ActionRow(title=_("Loading VODs…"))
        spinner = Gtk.Spinner(spinning=True)
        row.add_prefix(spinner)
        self.list_box.append(row)

    def _show_error_row(self, title, subtitle) -> None:
        self._clear_list()
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        row.set_activatable(True)
        row.add_prefix(Gtk.Image.new_from_icon_name("network-error-symbolic"))
        row.connect("activated", lambda _r: self._load_vods())
        self.list_box.append(row)

    def _load_vods(self) -> None:
        """Load and display VODs — cache check is instant, network is async."""
        cached_vods = self.load_cached_vods()
        if cached_vods is not None:
            logger.debug("Using %s cached VODs for %s", len(cached_vods), self.streamer)
            self.display_vods(cached_vods)
            return

        if self.twitch is None:
            self._show_error_row(
                _("Error Loading VODs"),
                _("Twitch API is not configured."),
            )
            return

        logger.debug("Cache miss for %s, fetching from API", self.streamer)
        self._show_spinner()
        run_in_background(
            self._fetch_vods,
            on_done=self._on_vods_fetched,
            on_error=self._on_vods_error,
            name="vods-fetch",
        )

    def _fetch_vods(self):
        vods = self.twitch.get_user_vods(self.streamer)
        self.save_vods_cache(vods)
        return vods

    def _on_vods_fetched(self, vods) -> None:
        if self._cleaned:
            return
        self.display_vods(vods, purge=True)

    def _on_vods_error(self, exc: BaseException) -> None:
        if self._cleaned:
            return
        self._invalidate_vods_cache()
        if isinstance(exc, requests.ConnectionError):
            logger.warning("VOD fetch failed for %s: network error", self.streamer)
            self._show_error_row(
                _("Error Loading VODs"),
                _("No internet connection. Check your network and try again."),
            )
        else:
            logger.warning("VOD fetch failed for %s: %s", self.streamer, exc)
            self._show_error_row(
                _("Error Loading VODs"),
                GLib.markup_escape_text(str(exc)),
            )

    def _on_refresh_clicked(self, _button) -> None:
        """Refresh VODs from network, with a short cooldown."""
        cache_path = self.get_cache_path()
        mtime = JsonFile(cache_path).mtime()
        if mtime is not None:
            remaining = VOD_REFRESH_COOLDOWN - (
                datetime.now(timezone.utc).timestamp() - mtime
            )
            if remaining > 0:
                self.show_toast(
                    _("Please wait {}s before refreshing").format(int(remaining))
                )
                return
        self._invalidate_vods_cache()
        self._load_vods()

    def _on_thumbnail_setting_changed(self, settings, key) -> None:
        if self._cleaned:
            return
        self._show_thumbnails = settings.get_boolean(key)
        cached = self.load_cached_vods()
        if cached is not None:
            self.display_vods(cached)

    # ── Thumbnails ───────────────────────────────────────────

    @staticmethod
    def _thumbnail_path(streamer, url):
        if not url:
            return None
        name = hashlib.sha256(url.encode()).hexdigest()[:16] + ".jpg"
        return paths.vod_thumbnails_dir(streamer) / name

    def _purge_thumbnails(self, streamer, vods) -> None:
        """Delete cached thumbnails that are no longer in the VOD list."""
        keep = set()
        for vod in vods:
            path = self._thumbnail_path(streamer, vod.get("thumbnail_url", ""))
            if path is not None:
                keep.add(path.name)
        cache_dir = paths.vod_thumbnails_dir(streamer)
        if not cache_dir.exists():
            return
        try:
            for file in cache_dir.iterdir():
                if file.name not in keep:
                    file.unlink()
                    logger.debug("Purged stale thumbnail: %s", file.name)
        except OSError:
            pass

    def _build_thumbnail_area(self, vod):
        """Build the thumbnail container and start a download if needed."""
        container = configure_thumbnail_area(Gtk.Box(), THUMBNAIL_HEIGHT)
        container.set_overflow(Gtk.Overflow.HIDDEN)

        thumb_url = vod.get("thumbnail_url", "")
        thumb_path = self._thumbnail_path(self.streamer, thumb_url)
        if thumb_path is not None and thumb_path.exists():
            replace_box_child(container, build_thumbnail_image(thumb_path))
        else:
            replace_box_child(container, build_thumbnail_fallback())
            if thumb_url and thumb_path is not None:
                threading.Thread(
                    target=self._download_thumbnail,
                    args=(thumb_url, thumb_path, container),
                    daemon=True,
                    name="vod-thumbnail",
                ).start()
        return container

    def _download_thumbnail(self, url, path, container) -> None:
        try:
            sized_url = url.replace("%{width}", "640").replace("%{height}", "360")
            response = requests.get(sized_url, timeout=10)
            response.raise_for_status()
            if write_bytes_atomic(path, response.content):
                GLib.idle_add(self._apply_thumbnail, container, path)
        except requests.HTTPError as exc:
            # 403 is expected for still-processing VODs — suppress the noise.
            if exc.response is None or exc.response.status_code != 403:
                logger.warning("Thumbnail download failed: %s", exc)
        except Exception as exc:
            logger.warning("Thumbnail download failed: %s", exc)

    def _apply_thumbnail(self, container, path) -> bool:
        if self._cleaned or not path.exists():
            return GLib.SOURCE_REMOVE
        replace_box_child(container, build_thumbnail_image(path))
        return GLib.SOURCE_REMOVE

    # ── Rendering ────────────────────────────────────────────

    def _vod_meta(self, vod) -> str:
        created_at = format_date(vod["created_at"])
        duration = format_duration(vod["duration"])
        return f"{created_at} • {duration}"

    def _make_vod_buttons(self, vod):
        play_button = Gtk.Button(icon_name="media-playback-start-symbolic")
        play_button.add_css_class("flat")
        play_button.set_valign(Gtk.Align.CENTER)
        play_button.set_tooltip_text(_("Play VOD"))
        play_button.connect("clicked", lambda _b, v=vod: self.play_vod(v))

        browser_button = Gtk.Button(icon_name="web-browser-symbolic")
        browser_button.add_css_class("flat")
        browser_button.set_valign(Gtk.Align.CENTER)
        browser_button.set_tooltip_text(_("Open VOD in browser"))
        browser_button.connect("clicked", lambda _b, v=vod: self.open_in_browser(v))
        return play_button, browser_button

    def _build_vod_card(self, vod) -> Gtk.Box:
        """Build a card-style row with thumbnail, title, metadata, and buttons."""
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        row.add_css_class("card")
        row.append(self._build_thumbnail_area(vod))

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_box.set_margin_start(10)
        text_box.set_margin_end(10)
        text_box.set_margin_top(8)
        text_box.set_margin_bottom(8)

        title_label = Gtk.Label(
            label=vod["title"],
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD,
            max_width_chars=50,
            ellipsize=Pango.EllipsizeMode.END,
            lines=2,
        )
        title_label.add_css_class("heading")
        title_label.set_tooltip_text(vod["title"])
        text_box.append(title_label)

        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        meta_row.set_margin_top(2)
        meta_label = Gtk.Label(label=self._vod_meta(vod), xalign=0, hexpand=True)
        meta_label.add_css_class("dim-label")
        meta_label.add_css_class("caption")
        meta_row.append(meta_label)

        for button in self._make_vod_buttons(vod):
            meta_row.append(button)

        text_box.append(meta_row)
        row.append(text_box)
        return row

    def _build_vod_row(self, vod) -> Gtk.Widget:
        """Build a single VOD row (card when thumbnails are on)."""
        if self._show_thumbnails:
            return self._build_vod_card(vod)

        row = Adw.ActionRow(
            title=GLib.markup_escape_text(vod["title"]),
            subtitle=self._vod_meta(vod),
        )
        row.set_title_lines(1)
        row.set_tooltip_text(vod["title"])
        play_button, browser_button = self._make_vod_buttons(vod)
        row.add_suffix(play_button)
        row.add_suffix(browser_button)
        return row

    def display_vods(self, vods, purge=False) -> None:
        """Store VODs and render the first page."""
        self._all_vods = vods
        self._shown_count = 0
        self._show_more_row = None
        if purge:
            self._purge_thumbnails(self.streamer, vods)
        self._render_initial(vods)

    def _render_initial(self, vods) -> None:
        self.list_box.set_visible(False)
        self._clear_list()

        if self._show_thumbnails:
            self.list_box.remove_css_class("boxed-list")
        else:
            self.list_box.add_css_class("boxed-list")

        if not vods:
            self.list_box.add_css_class("boxed-list")
            row = Adw.ActionRow(
                title=_("No VODs found"),
                subtitle=_("This channel has no recent VODs available"),
            )
            row.add_prefix(Gtk.Image.new_from_icon_name("video-x-generic-symbolic"))
            self.list_box.append(row)
            self.list_box.set_visible(True)
            return

        count = min(self.VODS_PER_PAGE, len(vods))
        for vod in vods[:count]:
            self.list_box.append(self._build_vod_row(vod))
        self._shown_count = count

        if not self._show_thumbnails:
            # No thumbnail downloads to stagger — render everything at once.
            for vod in vods[count:]:
                self.list_box.append(self._build_vod_row(vod))
            self._shown_count = len(vods)
        elif count < len(vods):
            self._append_show_more()

        self.list_box.set_visible(True)

    def _on_show_more(self, *_args) -> None:
        """Append the next batch of VODs without rebuilding."""
        if self._show_more_row is not None:
            parent = self._show_more_row.get_parent()
            if parent is not None:
                parent.remove(self._show_more_row)
            self._show_more_row = None

        start = self._shown_count
        end = min(start + self.VODS_PER_PAGE, len(self._all_vods))
        for vod in self._all_vods[start:end]:
            self.list_box.append(self._build_vod_row(vod))
        self._shown_count = end

        if end < len(self._all_vods):
            self._append_show_more()

    def _build_show_more_row(self) -> Gtk.Widget:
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
        click.connect("released", lambda *_args: self._on_show_more())
        inner.add_controller(click)
        return inner

    def _append_show_more(self) -> None:
        wrapper = Gtk.ListBoxRow()
        wrapper.set_child(self._build_show_more_row())
        self._show_more_row = wrapper
        self.list_box.append(wrapper)

    # ── Actions ──────────────────────────────────────────────

    def play_vod(self, vod) -> None:
        """Play VOD using streamlink."""
        self.show_toast(_("Connecting..."), 1)
        self.player.play_content(vod["url"], is_vod=True)

    def open_in_browser(self, vod) -> None:
        root = self.get_root()
        launcher = Gtk.UriLauncher.new(uri=vod["url"])
        launcher.launch(parent=root, callback=self._on_uri_launched)

    def _on_uri_launched(self, launcher, result) -> None:
        try:
            launcher.launch_finish(result)
        except GLib.Error as e:
            logger.warning("Failed to open VOD in browser: %s", e)
