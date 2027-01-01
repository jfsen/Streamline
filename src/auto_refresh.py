# auto_refresh.py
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

"""Periodic background refresh with desktop notifications."""

import gettext
import io
import logging

import requests
from gi.repository import Gio, GLib
from PIL import Image, ImageDraw

from . import paths
from .config import AUTO_REFRESH_RETRY_DELAY_MS, AVATAR_FETCH_SIZE
from .image_cache import image_cache
from .notifications import filter_notifiable
from .tasks import run_in_background

_ = gettext.gettext
logger = logging.getLogger(__name__)


class AutoRefresher:
    """Periodically refreshes stream data and notifies when streamers go live.

    Attaches to a ``StreamlineWindow`` and reacts to GSettings changes
    for the ``auto-refresh`` and ``auto-refresh-interval`` keys.
    """

    def __init__(self, window):
        self._window = window
        self._timer_id = None
        self._retry_id = None
        self._retry_pending = False
        self._fetch_in_progress = False

        settings = window.settings
        self._settings_handler_ids = [
            settings.connect("changed::auto-refresh", self._on_setting_changed),
            settings.connect(
                "changed::auto-refresh-interval", self._on_setting_changed
            ),
        ]

    # ── Public ────────────────────────────────────────────────

    def start(self):
        """(Re)start the timer based on current settings.

        No-op when auto-refresh is disabled or the Twitch API is
        unavailable.
        """
        self._stop_timer()
        w = self._window
        if w is None or not w.twitch:
            return
        if not w.settings.get_boolean("auto-refresh"):
            return
        interval = w.settings.get_int("auto-refresh-interval")
        self._timer_id = GLib.timeout_add(interval * 1000, self._tick)
        logger.info("Auto-refresh enabled — every %d minutes", interval // 60)

    def stop(self):
        """Stop the timer, disconnect settings handlers and drop the window."""
        self._stop_timer()
        self._stop_retry()
        w = self._window
        if w is not None:
            for handler_id in self._settings_handler_ids:
                try:
                    if w.settings.handler_is_connected(handler_id):
                        w.settings.disconnect(handler_id)
                except (TypeError, ValueError):
                    pass
        self._settings_handler_ids = []
        self._window = None

    # ── GSettings callback ────────────────────────────────────

    def _on_setting_changed(self, _settings, _key):
        self.start()

    # ── Timer ─────────────────────────────────────────────────

    def _stop_timer(self):
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None

    def _tick(self):
        """Timer callback: refresh in background, respecting the cooldown."""
        w = self._window
        if w is None or not w.twitch:
            self._timer_id = None
            return GLib.SOURCE_REMOVE
        if not w.all_streamers:
            return GLib.SOURCE_CONTINUE
        _, seconds_until_refresh = w.twitch.get_cached_streams()
        if seconds_until_refresh > 0:
            return GLib.SOURCE_CONTINUE
        self._start_fetch()
        return GLib.SOURCE_CONTINUE

    def _start_fetch(self):
        if self._fetch_in_progress:
            return
        w = self._window
        if w is None or not w.twitch:
            return
        self._fetch_in_progress = True
        streamers = w.all_streamers
        run_in_background(
            lambda: w.twitch.get_streams(streamers),
            on_done=self._on_complete,
            on_error=self._on_error,
            name="auto-refresh",
        )

    def _on_error(self, exc: BaseException):
        self._fetch_in_progress = False
        if self._window is None:
            return
        if isinstance(exc, requests.RequestException):
            logger.warning("Auto-refresh failed (network): %s", exc)
            if not self._retry_pending:
                self._retry_pending = True
                self._retry_id = GLib.timeout_add(
                    AUTO_REFRESH_RETRY_DELAY_MS, self._retry_refresh
                )
        else:
            logger.warning("Auto-refresh failed: %s", exc)

    def _stop_retry(self):
        if self._retry_id is not None:
            try:
                GLib.source_remove(self._retry_id)
            except Exception:
                pass
            self._retry_id = None

    def _retry_refresh(self):
        """One-shot retry after a network failure (e.g. resume from suspend)."""
        self._retry_id = None
        logger.debug("Retrying auto-refresh after network error")
        self._start_fetch()
        return GLib.SOURCE_REMOVE

    def _on_complete(self, result):
        """Update UI silently and notify for newly-online streamers."""
        self._fetch_in_progress = False
        self._retry_pending = False
        w = self._window
        if w is None:
            return
        online, offline, info = result
        # Only notify when a previous successful fetch gives us a baseline;
        # otherwise the first successful refresh would announce everyone.
        if w.has_stream_data:
            known = {s.lower() for s in w.last_online}
            new_online = [s for s in online if s.lower() not in known]
        else:
            new_online = []
        new_online = filter_notifiable(w.settings, new_online)
        w.update_action_rows(online, info)
        w.has_stream_data = True
        w.start_avatar_downloads(online, offline)
        if new_online:
            self._notify(new_online, info)

    # ── Notifications ─────────────────────────────────────────

    @staticmethod
    def _circular_avatar_bytes(path):
        """Load a JPEG avatar, apply a circular alpha mask, return PNG bytes."""
        img = Image.open(path).convert("RGBA")
        size = img.width

        mask = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(mask)
        draw.ellipse((0, 0, size, size), fill=255)

        result = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        result.paste(img, (0, 0), mask)

        buf = io.BytesIO()
        result.save(buf, "PNG")
        return buf.getvalue()

    def _notify(self, streamers, info):
        """Send a desktop notification for newly-online streamers."""
        w = self._window
        if w is None or w.twitch is None:
            return
        cache = w.twitch.user_cache
        if len(streamers) == 1:
            login = streamers[0]
            display_name = cache.get(login, {}).get("name", login)
            game = info.get(login, {}).get("game", "")
            title = _("{} is now live").format(display_name)
            body = _("Playing {}").format(game) if game else ""
        else:
            names = [cache.get(s, {}).get("name", s) for s in streamers]
            title = _("{} streamers are now live").format(len(streamers))
            body = ", ".join(names)

        notification = Gio.Notification.new(title)
        if body:
            notification.set_body(body)

        # Include the streamer's avatar via BytesIcon so the XDG portal can
        # render it inside Flatpak.  Clipped in memory; cache untouched.
        if len(streamers) == 1:
            login = streamers[0]
            avatar_url = cache.get(login, {}).get("profile_image_url", "")
            avatar_path = (
                image_cache.path_for(
                    avatar_url, AVATAR_FETCH_SIZE, AVATAR_FETCH_SIZE
                )
                if avatar_url
                else None
            )
            if avatar_path is not None and avatar_path.exists():
                try:
                    png_bytes = self._circular_avatar_bytes(avatar_path)
                    icon = Gio.BytesIcon.new(GLib.Bytes.new(png_bytes))
                    notification.set_icon(icon)
                except Exception:
                    pass  # race: file deleted / unreadable
        else:
            notification.set_icon(Gio.ThemedIcon.new(paths.APP_ID))

        application = w.get_application()
        if application is not None:
            application.send_notification(None, notification)
