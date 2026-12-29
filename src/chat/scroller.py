# scroller.py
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

"""Auto-scroll state machine for the chat message view."""

from __future__ import annotations

from contextlib import contextmanager

from gi.repository import GLib, Gtk

from .config import SCROLL_MAX_RETRIES, SCROLL_RETRY_MS


class ChatScroller:
    """Tracks whether the view is pinned to the bottom and keeps it there.

    ``auto_scroll`` is True when the viewport is pinned to the bottom.
    User scroll-up turns it off (and shows the "more messages" banner);
    reaching the bottom turns it back on.  Programmatic adjustments are
    wrapped in ``_suppress_scroll_signal`` so they never toggle state.

    ``generation`` increments before each scroll-affecting operation;
    scheduled retries and cull restorations carry the generation they
    were created for and bail out when it no longer matches.
    """

    def __init__(self, scrolled: Gtk.ScrolledWindow, more_button: Gtk.Button):
        self._scrolled = scrolled
        self._more_button = more_button
        self.auto_scroll = True
        self._generation = 0
        self._suppress_scroll_signal = False
        self._cull_in_progress = False
        self._cleaned = False
        self._pending_ids: set[int] = set()

        self._adj_handler_id = scrolled.get_vadjustment().connect(
            "value-changed", self._on_value_changed
        )

    # ── State accessors ──────────────────────────────────────

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def is_culling(self) -> bool:
        return self._cull_in_progress

    def viewport(self) -> tuple[float, float] | None:
        """Return ``(value, page_size)`` or None when torn down."""
        if self._scrolled is None:
            return None
        adj = self._scrolled.get_vadjustment()
        return adj.get_value(), adj.get_page_size()

    def value(self) -> float:
        if self._scrolled is None:
            return 0.0
        return self._scrolled.get_vadjustment().get_value()

    # ── Operations ───────────────────────────────────────────

    def begin_operation(self) -> tuple[int, bool]:
        """Start a scroll-affecting operation; returns (gen, was_auto)."""
        self._generation += 1
        return self._generation, self.auto_scroll

    @contextmanager
    def culling(self):
        """Suspend scroll-state updates while messages are being culled."""
        self._suppress_scroll_signal = True
        self._cull_in_progress = True
        try:
            yield
        finally:
            self._cull_in_progress = False
            self._suppress_scroll_signal = False

    def schedule_scroll_to_bottom(self, gen: int, delay_ms: int = 0) -> None:
        """Schedule a retry-based scroll to the bottom for *gen*."""
        self._schedule_timeout(
            delay_ms, self._scroll_to_bottom, gen, 0
        )

    def restore_after_cull(self, gen: int, old_value: float, culled_height: float):
        """Compensate scroll position after removing content from the top."""
        self._schedule_idle(
            self._restore_scroll_after_cull, gen, old_value, culled_height
        )

    def jump_to_bottom(self) -> None:
        """Pin to the bottom immediately and resume auto-scroll."""
        self.auto_scroll = True
        if self._more_button is not None:
            self._more_button.set_visible(False)
        self._generation += 1
        gen = self._generation
        self._set_value_bottom()
        self._schedule_timeout(SCROLL_RETRY_MS, self._scroll_to_bottom, gen, 1)

    def reset_on_map(self) -> None:
        """Reset scroll state when the page is (re)mapped."""
        self.auto_scroll = True
        self._generation += 1
        self._suppress_scroll_signal = False
        if self._more_button is not None:
            self._more_button.set_visible(False)
        gen = self._generation
        self._schedule_idle(self._scroll_to_bottom, gen, 0)

    # ── Signal handlers ──────────────────────────────────────

    def on_scroll_event(self, controller, dx, dy) -> bool:
        """Pause auto-scroll when the user scrolls up."""
        if dy < 0 and self.auto_scroll:
            self.auto_scroll = False
            if self._more_button is not None:
                self._more_button.set_visible(True)
        return False

    def _on_value_changed(self, adjustment: Gtk.Adjustment) -> None:
        if self._suppress_scroll_signal or self.auto_scroll:
            return
        at_bottom = (
            adjustment.get_value() + adjustment.get_page_size()
            >= adjustment.get_upper() - 2.0
        )
        if at_bottom and not self._cull_in_progress:
            self.auto_scroll = True
            if self._more_button is not None:
                self._more_button.set_visible(False)

    # ── Internal ─────────────────────────────────────────────

    def _set_value_bottom(self) -> None:
        if self._scrolled is None:
            return
        self._suppress_scroll_signal = True
        try:
            adj = self._scrolled.get_vadjustment()
            adj.set_value(max(0.0, adj.get_upper() - adj.get_page_size()))
        finally:
            self._suppress_scroll_signal = False

    def _scroll_to_bottom(self, gen: int, retry: int) -> bool:
        if self._cleaned or self._scrolled is None:
            return GLib.SOURCE_REMOVE
        if gen != self._generation or retry >= SCROLL_MAX_RETRIES:
            return GLib.SOURCE_REMOVE
        self._set_value_bottom()
        self._schedule_timeout(
            SCROLL_RETRY_MS, self._scroll_to_bottom, gen, retry + 1
        )
        return GLib.SOURCE_REMOVE

    def _restore_scroll_after_cull(
        self, gen: int, old_value: float, culled_height: float
    ) -> bool:
        if self._cleaned or self._scrolled is None or gen != self._generation:
            return GLib.SOURCE_REMOVE
        self._suppress_scroll_signal = True
        try:
            adj = self._scrolled.get_vadjustment()
            adj.set_value(max(0.0, old_value - culled_height))
        finally:
            self._suppress_scroll_signal = False
        return GLib.SOURCE_REMOVE

    # ── Scheduled callback bookkeeping ───────────────────────

    def _schedule_timeout(self, ms: int, fn, *args) -> None:
        def _wrapper():
            self._pending_ids.discard(holder["id"])
            return fn(*args)

        holder: dict[str, int] = {}
        holder["id"] = GLib.timeout_add(ms, _wrapper)
        self._pending_ids.add(holder["id"])

    def _schedule_idle(self, fn, *args) -> None:
        def _wrapper():
            self._pending_ids.discard(holder["id"])
            return fn(*args)

        holder: dict[str, int] = {}
        holder["id"] = GLib.idle_add(_wrapper)
        self._pending_ids.add(holder["id"])

    # ── Teardown ─────────────────────────────────────────────

    def cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        for source_id in list(self._pending_ids):
            try:
                GLib.source_remove(source_id)
            except Exception:
                pass
        self._pending_ids.clear()
        if self._scrolled is not None and self._adj_handler_id is not None:
            try:
                self._scrolled.get_vadjustment().disconnect(self._adj_handler_id)
            except (TypeError, ValueError):
                pass
        self._adj_handler_id = None
        self._scrolled = None
        self._more_button = None
