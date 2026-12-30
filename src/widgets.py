# widgets.py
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

"""Shared widget builders used across application pages."""

from __future__ import annotations

import logging

from gi.repository import GLib, Gtk

from .config import THUMBNAIL_DISPLAY_HEIGHT, THUMBNAIL_FALLBACK_ICON_SIZE
from .image_cache import image_cache

THUMBNAIL_ICON = "camera-video-symbolic"
logger = logging.getLogger(__name__)


def build_group_header(title: str) -> tuple[Gtk.Box, Gtk.Label]:
    """Build the uppercase section header used by streamer lists."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    box.add_css_class("streamer-group-header")
    label = Gtk.Label(label=title)
    label.add_css_class("streamer-group-header-label")
    label.set_halign(Gtk.Align.START)
    box.append(label)
    return box, label


def build_thumbnail_fallback(
    icon_name: str = THUMBNAIL_ICON,
    icon_size: int = THUMBNAIL_FALLBACK_ICON_SIZE,
) -> Gtk.Widget:
    """Placeholder shown while a thumbnail is missing or loading."""
    box = Gtk.Box()
    box.add_css_class("thumbnail-placeholder")
    box.set_hexpand(True)
    box.set_vexpand(True)
    icon = Gtk.Image.new_from_icon_name(icon_name)
    icon.set_pixel_size(icon_size)
    icon.set_opacity(0.25)
    icon.set_halign(Gtk.Align.CENTER)
    icon.set_valign(Gtk.Align.CENTER)
    icon.set_hexpand(True)
    icon.set_vexpand(True)
    box.append(icon)
    return box


def make_plain_menu_row(label_text: str, handler) -> Gtk.ListBoxRow:
    """Build a simple clickable label row for popover menus."""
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


def open_uri_in_browser(parent, uri: str, description: str = "link") -> None:
    """Launch *uri* in the default browser via Gtk.UriLauncher."""
    launcher = Gtk.UriLauncher.new(uri=uri)

    def _on_launched(launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error as exc:
            logger.warning("Failed to open %s in browser: %s", description, exc)

    launcher.launch(parent=parent, callback=_on_launched)


def replace_box_child(container: Gtk.Box, child: Gtk.Widget) -> None:
    """Replace all children of *container* with *child*."""
    while existing := container.get_first_child():
        container.remove(existing)
    container.append(child)


def build_thumbnail_image(path) -> Gtk.Picture:
    """A cover-fitted picture for a cached thumbnail file."""
    picture = Gtk.Picture.new_for_paintable(image_cache.load_texture(path))
    picture.set_content_fit(Gtk.ContentFit.COVER)
    picture.set_hexpand(True)
    picture.set_vexpand(True)
    return picture


def configure_thumbnail_area(
    widget: Gtk.Widget, height: int = THUMBNAIL_DISPLAY_HEIGHT
) -> Gtk.Widget:
    """Apply the shared sizing and thumbnail CSS class to *widget*."""
    widget.set_hexpand(True)
    widget.set_size_request(-1, height)
    widget.add_css_class("thumbnail")
    return widget
