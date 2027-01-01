# animator.py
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

"""Single-timer animation engine for animated chat emotes on one page."""

from __future__ import annotations

import logging

from gi.repository import GLib, Gtk

from .config import ANIM_TICK_MS
from .emote_cache import AnimatedFrames, EmotePicture

logger = logging.getLogger(__name__)


class EmoteAnimator:
    """Drives all animated emotes on a chat page with one shared timer.

    Frames are shared per emote URL across every widget displaying it;
    off-screen or unmapped widgets are skipped so hidden messages cost
    nothing.
    """

    def __init__(self, scroller):
        self._scroller = scroller
        self._registry: dict[str, dict] = {}
        self._tick_id: int | None = None

    # ── Timer ────────────────────────────────────────────────

    def start(self) -> None:
        if self._tick_id is None:
            self._tick_id = GLib.timeout_add(ANIM_TICK_MS, self._tick)

    def stop(self) -> None:
        if self._tick_id is not None:
            GLib.source_remove(self._tick_id)
            self._tick_id = None
        self._registry.clear()

    # ── Registration ─────────────────────────────────────────

    def register(self, url: str, widget: EmotePicture, frames: AnimatedFrames) -> None:
        """Register *widget* to animate using *frames* for *url*."""
        if not frames:
            return

        widget.anim_url = url
        widget.anim_paused = False

        if url not in self._registry:
            self._registry[url] = {
                "frames": frames,
                "widgets": {widget},
                "frame_idx": 0,
                "elapsed": 0,
            }
            texture, _ = frames.get_frame(0)
            widget.set_paintable(texture)
        else:
            info = self._registry[url]
            info["widgets"].add(widget)
            texture, _ = frames.get_frame(info["frame_idx"])
            widget.set_paintable(texture)

        for attr in ("anim_map_id", "anim_unmap_id", "anim_destroy_id"):
            handler_id = getattr(widget, attr, None)
            if handler_id is not None and widget.handler_is_connected(handler_id):
                widget.disconnect(handler_id)
        widget.anim_map_id = widget.connect("map", self._on_widget_map)
        widget.anim_unmap_id = widget.connect("unmap", self._on_widget_unmap)
        widget.anim_destroy_id = widget.connect("destroy", self._on_widget_destroy)

    def unregister(self, widget: Gtk.Widget) -> None:
        """Remove *widget* from the animation registry (safe for any widget)."""
        url = getattr(widget, "anim_url", None)
        if url is None:
            return
        info = self._registry.get(url)
        if info is not None:
            info["widgets"].discard(widget)
            if not info["widgets"]:
                del self._registry[url]
        try:
            setattr(widget, "anim_url", None)
        except AttributeError:
            pass

    # ── Widget signal handlers ───────────────────────────────

    def _on_widget_map(self, widget: EmotePicture) -> None:
        """Sync the widget to the shared frame when it becomes visible."""
        if getattr(widget, "unrealized", False):
            return
        if not getattr(widget, "anim_paused", False):
            return
        widget.anim_paused = False
        url = getattr(widget, "anim_url", None)
        if url is None:
            return
        info = self._registry.get(url)
        if info is not None:
            texture, _ = info["frames"].get_frame(info["frame_idx"])
            widget.set_paintable(texture)

    @staticmethod
    def _on_widget_unmap(widget: EmotePicture) -> None:
        """Mark the widget paused so the tick skips it while hidden."""
        widget.anim_paused = True

    def _on_widget_destroy(self, widget: EmotePicture) -> None:
        self.unregister(widget)

    # ── Tick ─────────────────────────────────────────────────

    def _tick(self) -> bool:
        if self._scroller is None or self._scroller.is_culling:
            return GLib.SOURCE_CONTINUE
        viewport = self._scroller.viewport()
        if viewport is None:
            return GLib.SOURCE_CONTINUE
        value, page_size = viewport

        dead: list[str] = []
        for url, info in self._registry.items():
            info["elapsed"] += ANIM_TICK_MS
            frames = info["frames"]
            idx = info["frame_idx"]
            _, delay = frames.get_frame(idx)

            if info["elapsed"] < delay:
                continue

            # Catch up if the tick fell behind multiple frames.
            while info["elapsed"] >= delay:
                info["elapsed"] -= delay
                info["frame_idx"] = (info["frame_idx"] + 1) % len(frames)
                idx = info["frame_idx"]
                _, delay = frames.get_frame(idx)

            texture, _ = frames.get_frame(idx)
            alive = False
            dead_widgets: list[Gtk.Widget] = []
            for widget in info["widgets"]:
                if getattr(widget, "anim_paused", False):
                    alive = True
                    continue
                if getattr(widget, "unrealized", False):
                    dead_widgets.append(widget)
                    continue
                card = getattr(widget, "card", None)
                if card is not None:
                    alloc = card.get_allocation()
                    if not (
                        alloc.y + alloc.height > value and alloc.y < value + page_size
                    ):
                        alive = True
                        continue
                try:
                    widget.set_paintable(texture)
                    alive = True
                except Exception:
                    dead_widgets.append(widget)
            for widget in dead_widgets:
                info["widgets"].discard(widget)
            if not alive:
                dead.append(url)

        for url in dead:
            del self._registry[url]

        return GLib.SOURCE_CONTINUE
