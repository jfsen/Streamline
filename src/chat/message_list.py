# message_list.py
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

"""Message batching, card appending, culling and scroll compensation."""

from __future__ import annotations

import logging
from collections import deque

from gi.repository import GLib, Gtk

from .config import BUILD_CHUNK, CULL_CHUNK, FLUSH_MS, SCROLL_BOTTOM_DELAY_MS
from .widget_utils import gc_collect_idle, teardown_subtree, unrealize_widget

logger = logging.getLogger(__name__)


class MessageList:
    """Owns the message box contents and the batched append/cull pipeline.

    Messages arrive on the main thread via ``add_message`` and are
    buffered for ``FLUSH_MS`` before cards are built.  When the list
    exceeds ``max_messages``, the oldest cards are torn down in chunks.
    Appending is spread across idle iterations so large bursts don't
    stall the UI thread.
    """

    def __init__(
        self,
        page,
        msg_box: Gtk.Box,
        card_builder,
        scroller,
        max_messages: int,
    ):
        self._page = page
        self._msg_box = msg_box
        self._builder = card_builder
        self._scroller = scroller
        self._max_messages = max_messages

        self._cards: deque[Gtk.Widget] = deque()
        self._batch: list[dict] = []
        self._flush_id: int | None = None
        self._item_count = 0
        self._next_is_alt = False
        self._cull_ops = 0
        self._cleaned = False

    @property
    def cards(self) -> deque[Gtk.Widget]:
        return self._cards

    # ── Input ────────────────────────────────────────────────

    def add_message(self, msg_data: dict) -> None:
        if self._cleaned:
            return
        self._item_count += 1
        self._batch.append(msg_data)
        if self._flush_id is None:
            self._flush_id = GLib.timeout_add(FLUSH_MS, self._flush)

    # ── Flush pipeline ───────────────────────────────────────

    def _flush(self) -> bool:
        if self._cleaned or not self._batch:
            self._flush_id = None
            return GLib.SOURCE_REMOVE

        batch = self._batch
        self._batch = []
        self._flush_id = None
        gen, was_auto = self._scroller.begin_operation()

        self._cull_excess(gen, was_auto)

        if len(batch) > BUILD_CHUNK:
            for msg_data in batch[:BUILD_CHUNK]:
                self._append_one_card(msg_data)
            GLib.idle_add(self._continue_flush, batch[BUILD_CHUNK:], gen, was_auto)
        else:
            for msg_data in batch:
                self._append_one_card(msg_data)
            if was_auto:
                self._scroller.schedule_scroll_to_bottom(gen, SCROLL_BOTTOM_DELAY_MS)
        return GLib.SOURCE_REMOVE

    def _continue_flush(self, batch: list[dict], gen: int, was_auto: bool) -> bool:
        if self._cleaned or gen != self._scroller.generation:
            return GLib.SOURCE_REMOVE
        if len(batch) > BUILD_CHUNK:
            for msg_data in batch[:BUILD_CHUNK]:
                self._append_one_card(msg_data)
            GLib.idle_add(self._continue_flush, batch[BUILD_CHUNK:], gen, was_auto)
        else:
            for msg_data in batch:
                self._append_one_card(msg_data)
            if was_auto:
                self._scroller.schedule_scroll_to_bottom(gen, SCROLL_BOTTOM_DELAY_MS)
        return GLib.SOURCE_REMOVE

    def _cull_excess(self, gen: int, was_auto: bool) -> None:
        if self._item_count <= self._max_messages:
            return

        pre_value = self._scroller.value()
        culled_total_height = 0.0
        with self._scroller.culling():
            while self._item_count > self._max_messages:
                culled = 0
                while culled < CULL_CHUNK:
                    first = self._msg_box.get_first_child()
                    if first is None:
                        break
                    if not was_auto:
                        culled_total_height += first.get_allocated_height()
                    teardown_subtree(first, self._page)
                    self._msg_box.remove(first)
                    if self._cards and self._cards[0] is first:
                        self._cards.popleft()
                    elif first in self._cards:
                        self._cards.remove(first)
                    GLib.idle_add(unrealize_widget, first)
                    self._item_count -= 1
                    culled += 1
                if culled == 0:
                    break

        self._cull_ops += 1
        if self._cull_ops % 5 == 0:
            GLib.idle_add(gc_collect_idle)
        if not was_auto and culled_total_height > 0:
            self._scroller.restore_after_cull(gen, pre_value, culled_total_height)

    def _append_one_card(self, msg_data: dict) -> None:
        card = self._builder.build_card(msg_data)

        options = self._page.options
        if options.alternating_bg and self._next_is_alt:
            card.remove_css_class("msg-card")
            card.add_css_class("msg-card-alt")
        self._next_is_alt = not self._next_is_alt

        # Tint overrides: broadcaster > partner > VIP > mod > first-msg.
        if msg_data.get("broadcaster") and options.highlight_broadcaster:
            card.add_css_class("msg-card-broadcaster")
        elif msg_data.get("partner") and options.highlight_partner:
            card.add_css_class("msg-card-partner")
        elif msg_data.get("vip") and options.highlight_vip:
            card.add_css_class("msg-card-vip")
        elif msg_data.get("mod") and options.highlight_mod:
            card.add_css_class("msg-card-mod")
        elif msg_data.get("first_msg") and options.highlight_first_msg:
            card.add_css_class("msg-card-first")

        self._msg_box.append(card)
        self._cards.append(card)

    # ── Teardown ─────────────────────────────────────────────

    def stop(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        if self._flush_id is not None:
            GLib.source_remove(self._flush_id)
            self._flush_id = None
        self._batch = []
        self._cards.clear()
        self._item_count = 0
