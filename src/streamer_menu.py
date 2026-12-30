# streamer_menu.py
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

"""Per-streamer context menu (chat, VODs, clips, unfollow)."""

from __future__ import annotations

import gettext

from gi.repository import GLib, Gtk

from .notifications import should_notify, toggle_notification

_ = gettext.gettext


def build_menu_popover(window, streamer: str) -> Gtk.Popover:
    """Build the popover shown by a streamer row's menu button."""
    popover = Gtk.Popover()
    popover.add_css_class("streamer-more-popover")
    popover.set_has_arrow(False)

    listbox = Gtk.ListBox()
    listbox.set_selection_mode(Gtk.SelectionMode.NONE)

    def _activate(action):
        def _handler(*_args):
            popover.popdown()
            action()

        return _handler

    # ── Chat row (label + detach/overlay icons) ──
    chat_row = Gtk.ListBoxRow()
    chat_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)

    chat_label = Gtk.Label(label=_("Chat"), xalign=0)
    chat_label.set_margin_start(12)
    chat_label.set_margin_end(12)
    chat_label.set_hexpand(True)
    chat_box.append(chat_label)

    detach_btn = Gtk.Button.new_from_icon_name("window-new-symbolic")
    detach_btn.add_css_class("flat")
    detach_btn.add_css_class("detach-button")
    detach_btn.set_valign(Gtk.Align.CENTER)
    detach_btn.set_tooltip_text(_("Open in detached window"))
    detach_btn.connect(
        "clicked", _activate(lambda: window.show_chat_popup(streamer))
    )
    chat_box.append(detach_btn)

    overlay_btn = Gtk.Button.new_from_icon_name(
        "org.jfsen.Streamline-overlay-chat-symbolic"
    )
    overlay_btn.add_css_class("flat")
    overlay_btn.add_css_class("detach-button")
    overlay_btn.set_valign(Gtk.Align.CENTER)
    overlay_btn.set_tooltip_text(_("Open as transparent overlay"))
    overlay_btn.connect(
        "clicked", _activate(lambda: window.show_chat_overlay(streamer))
    )
    chat_box.append(overlay_btn)

    chat_row.set_child(chat_box)
    chat_click = Gtk.GestureClick.new()
    chat_click.connect("released", _activate(lambda: window.show_chat_page(streamer)))
    chat_row.add_controller(chat_click)
    listbox.append(chat_row)

    # ── Show VODs / Notifications / Unfollow ──
    listbox.append(
        make_plain_menu_row(
            _("Show VODs"), _activate(lambda: window.show_vods_page(streamer))
        )
    )
    listbox.append(
        make_plain_menu_row(
            _("Show Clips"), _activate(lambda: window.show_clips_page(streamer))
        )
    )

    notify_row = Gtk.ListBoxRow()
    notify_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    notify_label = Gtk.Label(label=_("Notifications"), xalign=0)
    notify_label.set_margin_start(12)
    notify_label.set_margin_end(12)
    notify_label.set_margin_top(4)
    notify_label.set_margin_bottom(4)
    notify_label.set_hexpand(True)
    notify_box.append(notify_label)
    notify_icon = Gtk.Image.new_from_icon_name(
        "preferences-system-notifications-symbolic"
    )
    notify_icon.set_margin_end(12)
    notify_box.append(notify_icon)
    notify_row.set_child(notify_box)
    notify_click = Gtk.GestureClick.new()
    notify_click.connect(
        "released",
        _activate(lambda: toggle_notification(window.settings, streamer)),
    )
    notify_row.add_controller(notify_click)
    listbox.append(notify_row)

    pin_row = Gtk.ListBoxRow()
    pin_label = Gtk.Label(label=_("Pin to Top"), xalign=0)
    pin_label.set_margin_start(12)
    pin_label.set_margin_end(12)
    pin_label.set_margin_top(4)
    pin_label.set_margin_bottom(4)
    pin_row.set_child(pin_label)
    pin_click = Gtk.GestureClick.new()
    pin_click.connect(
        "released",
        _activate(lambda: GLib.idle_add(window.toggle_pin, streamer)),
    )
    pin_row.add_controller(pin_click)
    listbox.append(pin_row)

    listbox.append(
        make_plain_menu_row(
            _("Unfollow"), _activate(lambda: window.unfollow_streamer(streamer))
        )
    )

    popover.set_child(listbox)

    def _sync_rows(popover):
        if not popover.get_visible():
            return
        chat_open = window.has_chat(streamer)
        chat_label.set_sensitive(not chat_open)
        detach_btn.set_sensitive(not chat_open)
        overlay_btn.set_sensitive(not chat_open)
        enabled = should_notify(window.settings, streamer)
        notify_icon.set_from_icon_name(
            "preferences-system-notifications-symbolic"
            if enabled
            else "notifications-disabled-symbolic"
        )
        if enabled:
            notify_icon.remove_css_class("dim-label")
        else:
            notify_icon.add_css_class("dim-label")
        pin_label.set_label(
            _("Unpin from Top") if window.is_pinned(streamer) else _("Pin to Top")
        )

    popover.connect("notify::visible", lambda p, *_: _sync_rows(p))
    return popover


def make_plain_menu_row(label_text: str, handler) -> Gtk.ListBoxRow:
    label = Gtk.Label(label=label_text, xalign=0)
    label.set_margin_start(12)
    label.set_margin_end(12)
    label.set_margin_top(4)
    label.set_margin_bottom(4)
    row = Gtk.ListBoxRow()
    row.set_child(label)
    click = Gtk.GestureClick.new()
    click.connect("released", handler)
    row.add_controller(click)
    return row
