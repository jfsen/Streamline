# widget_utils.py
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

""" Widget-lifecycle helpers for chat message teardown.

GTK widgets hold native resources (text buffers, textures) that are not
always released promptly when removed from the tree.  These helpers walk
a detached subtree once, detach signal handlers, clear text buffers and
mark emote widgets dead so stale idle callbacks become no-ops.
"""

from __future__ import annotations

import gc

from gi.repository import GLib, Gtk

from .emote_cache import EmotePicture


def teardown_subtree(root: Gtk.Widget, page) -> None:
    """Single-pass teardown of *root* and all descendants."""
    # Unregister animated emote widgets and disconnect animation handlers.
    page.unregister_animation(root)
    if isinstance(root, EmotePicture):
        root.anim_url = None
    for attr in ("anim_map_id", "anim_unmap_id", "anim_destroy_id"):
        handler_id = getattr(root, attr, None)
        if handler_id is not None:
            try:
                if root.handler_is_connected(handler_id):
                    root.disconnect(handler_id)
            except (TypeError, ValueError):
                pass
            try:
                setattr(root, attr, None)
            except AttributeError:
                pass

    if isinstance(root, Gtk.TextView):
        buf = root.get_buffer()
        if buf is not None:
            buf.set_text("")

    child = root.get_first_child()
    while child is not None:
        teardown_subtree(child, page)
        child = child.get_next_sibling()


def unrealize_widget(widget: Gtk.Widget) -> bool:
    """Unrealize a detached widget on an idle callback.

    Safe to call on already-destroyed widgets.  Marks emote widgets as
    unrealized so pending texture callbacks do not touch them.
    """
    try:
        widget.unrealize()
    except Exception:
        pass
    if isinstance(widget, EmotePicture):
        widget.unrealized = True
    return GLib.SOURCE_REMOVE


def gc_collect_idle() -> bool:
    """Run gc.collect() at idle priority so it doesn't block the UI."""
    gc.collect()
    return GLib.SOURCE_REMOVE
