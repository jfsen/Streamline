# card_grid.py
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

"""Responsive card grid and shared card-footer widgets."""

from __future__ import annotations

import gi

gi.require_version("Gsk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Graphene, Gsk, Gtk

from .config import (
    CARD_GRID_MARGIN,
    CARD_GRID_MAX_COLUMNS,
    CARD_GRID_MAX_WIDTH,
    CARD_GRID_MIN_WIDTH,
    CARD_GRID_SPACING,
)


class ResponsiveCardGrid(Gtk.Widget):
    """Lay cards out in as many equal-width columns as fit.

    The column count depends only on the allocated width and the configured
    minimum card width, never on card text lengths, so appending cards cannot
    change the layout of existing ones.  Measuring only requires space for a
    single card, which keeps the surrounding window able to shrink.
    """

    __gtype_name__ = "StreamlineResponsiveCardGrid"

    def __init__(
        self,
        *,
        min_width: int = CARD_GRID_MIN_WIDTH,
        max_columns: int = CARD_GRID_MAX_COLUMNS,
        spacing: int = CARD_GRID_SPACING,
        max_width: int = CARD_GRID_MAX_WIDTH,
    ):
        super().__init__()
        self._min_width = max(1, min_width)
        self._max_columns = max(1, max_columns)
        self._spacing = max(0, spacing)
        self._max_width = max(self._min_width, max_width)
        self._cards: list[Gtk.Widget] = []

        self.set_valign(Gtk.Align.START)
        self.set_halign(Gtk.Align.FILL)
        self.set_hexpand(True)
        self.set_margin_start(CARD_GRID_MARGIN)
        self.set_margin_end(CARD_GRID_MARGIN)
        self.set_margin_top(4)
        self.set_margin_bottom(12)
        self.add_css_class("card-grid")

    # ── Geometry ────────────────────────────────────────────

    def _column_count(self, width: int, min_width: int) -> int:
        if width <= 0:
            return 1
        fit = (width + self._spacing) // (min_width + self._spacing)
        return max(1, min(self._max_columns, fit))

    def _column_layout(
        self, width: int, columns: int
    ) -> tuple[list[int], list[int]]:
        """Return ``(widths, x_offsets)`` for *columns* inside *width*."""
        available = max(0, width - self._spacing * (columns - 1))
        base, remainder = divmod(available, columns)
        widths: list[int] = []
        offsets: list[int] = []
        x = 0
        for column in range(columns):
            column_width = base + (1 if column < remainder else 0)
            widths.append(column_width)
            offsets.append(x)
            x += column_width + self._spacing
        return widths, offsets

    def _row_heights(
        self, cards: list[Gtk.Widget], widths: list[int], columns: int
    ) -> list[int]:
        heights = [0] * ((len(cards) + columns - 1) // columns)
        for index, card in enumerate(cards):
            row = index // columns
            column_width = widths[index % columns]
            _minimum, natural, _min_base, _nat_base = card.measure(
                Gtk.Orientation.VERTICAL, column_width
            )
            heights[row] = max(heights[row], natural)
        return heights

    def _card_extents(self) -> tuple[int, int]:
        """Maximum minimum and natural widths across all cards."""
        if not self._cards:
            return 0, 0
        max_min = 0
        max_nat = 0
        for card in self._cards:
            minimum, natural, _min_base, _nat_base = card.measure(
                Gtk.Orientation.HORIZONTAL, -1
            )
            max_min = max(max_min, minimum)
            max_nat = max(max_nat, natural)
        return max_min, max_nat

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if not self._cards:
            return 0, 0, -1, -1

        minimum_width, natural_width = self._card_extents()
        card_min = max(self._min_width, minimum_width)

        if orientation == Gtk.Orientation.HORIZONTAL:
            natural = min(max(card_min, natural_width), self._max_width)
            return card_min, natural, -1, -1

        if for_size > 0:
            width = for_size
        else:
            width = max(card_min, natural_width)
        width = max(min(width, self._max_width), card_min)
        columns = self._column_count(width, card_min)
        widths, _offsets = self._column_layout(width, columns)
        heights = self._row_heights(self._cards, widths, columns)
        total = sum(heights) + self._spacing * max(0, len(heights) - 1)
        return total, total, -1, -1

    def do_size_allocate(self, width, height, baseline):
        if not self._cards:
            return
        minimum_width, _natural_width = self._card_extents()
        card_min = max(self._min_width, minimum_width)
        effective_width = max(min(width, self._max_width), card_min)
        left = max(0, (width - effective_width) // 2)
        columns = self._column_count(effective_width, card_min)
        widths, offsets = self._column_layout(effective_width, columns)
        heights = self._row_heights(self._cards, widths, columns)
        y = 0
        for row, row_height in enumerate(heights):
            for column in range(columns):
                index = row * columns + column
                if index >= len(self._cards):
                    break
                card = self._cards[index]
                point = Graphene.Point().init(left + offsets[column], y)
                transform = Gsk.Transform.new().translate(point)
                card.allocate(widths[column], row_height, -1, transform)
            y += row_height + self._spacing

    # ── Painting / children ─────────────────────────────────

    def do_snapshot(self, snapshot):
        for card in self._cards:
            self.snapshot_child(card, snapshot)

    def do_dispose(self):
        for card in self._cards:
            if card.get_parent() is self:
                card.unparent()
        self._cards.clear()
        super().do_dispose()

    # ── Public API ──────────────────────────────────────────

    def append_card(self, card: Gtk.Widget) -> None:
        """Append *card* with the grid's minimum width constraint."""
        card.set_hexpand(True)
        card.set_halign(Gtk.Align.FILL)
        card.set_valign(Gtk.Align.FILL)
        card.set_size_request(self._min_width, -1)
        parent = card.get_parent()
        if parent is not None:
            if isinstance(parent, Gtk.ListBoxRow):
                parent.set_child(None)
            else:
                card.unparent()
        self._cards.append(card)
        card.set_parent(self)
        self.queue_resize()

    def clear(self) -> None:
        """Remove all cards from the grid."""
        for card in self._cards:
            if card.get_parent() is self:
                card.unparent()
        self._cards.clear()
        self.queue_resize()


def build_show_more_card(label: str, on_activate) -> Gtk.Box:
    """Build a clickable show-more card."""
    inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    inner.add_css_class("card")
    inner.add_css_class("show-more-card")
    inner.set_hexpand(True)

    center = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    center.set_size_request(-1, 48)
    text = Gtk.Label(label=label)
    text.set_halign(Gtk.Align.CENTER)
    center.append(text)
    inner.append(center)

    click = Gtk.GestureClick.new()
    click.connect("released", lambda *_args: on_activate())
    inner.add_controller(click)
    return inner


class _CappedWidthBox(Gtk.Widget):
    """Present one child at the same capped width as the card grid."""

    __gtype_name__ = "StreamlineCappedWidthBox"

    def __init__(self, child: Gtk.Widget):
        super().__init__()
        self._child = child
        self.set_hexpand(True)
        self.set_halign(Gtk.Align.FILL)
        self.set_valign(Gtk.Align.START)
        self.set_margin_start(CARD_GRID_MARGIN)
        self.set_margin_end(CARD_GRID_MARGIN)
        self.set_margin_top(4)
        self.set_margin_bottom(12)
        child.set_parent(self)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            minimum, natural, _min_base, _nat_base = self._child.measure(
                orientation, -1
            )
            return minimum, min(natural, CARD_GRID_MAX_WIDTH), -1, -1
        width = for_size if for_size > 0 else CARD_GRID_MAX_WIDTH
        width = min(width, CARD_GRID_MAX_WIDTH)
        minimum, natural, _min_base, _nat_base = self._child.measure(
            Gtk.Orientation.VERTICAL, width
        )
        return minimum, natural, -1, -1

    def do_size_allocate(self, width, height, baseline):
        effective_width = min(width, CARD_GRID_MAX_WIDTH)
        left = max(0, (width - effective_width) // 2)
        point = Graphene.Point().init(left, 0)
        transform = Gsk.Transform.new().translate(point)
        self._child.allocate(effective_width, height, -1, transform)

    def do_snapshot(self, snapshot):
        self.snapshot_child(self._child, snapshot)

    def do_dispose(self):
        if self._child.get_parent() is self:
            self._child.unparent()
        super().do_dispose()


def build_show_more_footer(label: str, on_activate) -> Gtk.Widget:
    """Build a show-more card aligned with the grid below a capped grid."""
    return _CappedWidthBox(build_show_more_card(label, on_activate))
