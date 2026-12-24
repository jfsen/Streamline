# roomstate.py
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

"""Room-state popover (emote-only, slow mode, followers-only, …)."""

from __future__ import annotations

import gettext

from gi.repository import GLib, Gtk

from .config import CHAT_STYLE

_ = gettext.gettext

_MODES = [
    ("emote-only", _("Emote-only")),
    ("followers-only", _("Followers-only")),
    ("slow", _("Slow mode")),
    ("subs-only", _("Subscribers-only")),
    ("r9k", _("Unique chat")),
]


class RoomStateView:
    """Owns the room-state state dict and its popover."""

    def __init__(self, dark_getter):
        self._dark_getter = dark_getter
        self._state: dict[str, int] = {}
        self._popover: Gtk.Popover | None = None

    def update(self, state: dict) -> None:
        """Merge incoming ROOMSTATE values and refresh an open popover."""
        self._state.update(state)
        if self._popover is not None:
            self._popover.set_child(self._build_content())

    def toggle(self, button: Gtk.Widget) -> None:
        """Show the popover anchored to *button*, or hide it if open."""
        if self._popover is not None and self._popover.is_visible():
            self._popover.popdown()
            return
        popover = Gtk.Popover()
        popover.set_has_arrow(False)
        popover.set_parent(button)
        popover.set_position(Gtk.PositionType.BOTTOM)
        popover.connect("closed", self._on_closed)
        popover.set_child(self._build_content())
        popover.popup()
        self._popover = popover

    def close(self) -> None:
        popover = self._popover
        self._popover = None
        if popover is not None:
            try:
                popover.popdown()
            except Exception:
                pass
            try:
                popover.unparent()
            except Exception:
                pass

    def _on_closed(self, popover) -> None:
        if self._popover is popover:
            self._popover = None
        try:
            popover.unparent()
        except Exception:
            pass

    def _build_content(self) -> Gtk.Widget:
        dark = bool(self._dark_getter())
        theme = CHAT_STYLE["dark"] if dark else CHAT_STYLE["light"]

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.set_margin_start(8)
        box.set_margin_end(8)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_size_request(220, -1)

        for key, label_text in _MODES:
            val = self._state.get(key, 0)
            box.append(self._make_row(key, label_text, val, dark, theme))
        return box

    @staticmethod
    def _make_row(
        key: str, label_text: str, val: int, dark: bool, theme: dict
    ) -> Gtk.Widget:
        if key == "followers-only":
            on = val >= 0
            if val > 0:
                detail = _("{n} min").format(n=val)
            elif val == 0:
                detail = _("On")
            else:
                detail = _("Off")
        elif key == "slow":
            on = val > 0
            detail = _("{n} s").format(n=val) if on else _("Off")
        else:
            on = val == 1
            detail = _("On") if on else _("Off")

        fg = theme["text_color"]
        dim = "#888" if dark else "#666"
        indicator_color = "#3cb043" if on else dim

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_margin_top(4)
        row.set_margin_bottom(4)

        indicator = Gtk.Label()
        indicator.set_markup(
            f'<span foreground="{indicator_color}" size="large">●</span>'
        )
        row.append(indicator)

        name_label = Gtk.Label(label=label_text)
        name_label.set_halign(Gtk.Align.START)
        name_label.set_hexpand(True)
        name_label.set_xalign(0)
        row.append(name_label)

        detail_label = Gtk.Label()
        detail_label.set_halign(Gtk.Align.END)
        detail_label.set_markup(
            f'<span foreground="{fg if on else dim}">'
            f"{GLib.markup_escape_text(detail)}"
            f"</span>"
        )
        row.append(detail_label)
        return row
