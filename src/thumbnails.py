# thumbnails.py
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

"""Asynchronously loaded thumbnail and avatar widgets."""

from __future__ import annotations

import logging
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gsk, Graphene, Gtk

from .config import (
    AVATAR_FETCH_SIZE,
    STREAM_THUMBNAIL_FETCH_HEIGHT,
    STREAM_THUMBNAIL_FETCH_WIDTH,
    THUMBNAIL_DISPLAY_HEIGHT,
    THUMBNAIL_FALLBACK_ICON_SIZE,
)
from .image_cache import image_cache, is_placeholder_url
from .widgets import (
    THUMBNAIL_ICON,
    build_thumbnail_fallback,
    build_thumbnail_image,
    replace_box_child,
)

logger = logging.getLogger(__name__)


class _RoundedTexture(Gtk.Widget):
    """Widget that draws a texture scaled to its exact measured size."""

    __gtype_name__ = "StreamlineRoundedTexture"

    def __init__(
        self, texture: Gdk.Texture, width: int, height: int, radius: float
    ):
        super().__init__()
        self._texture = texture
        self._width = width
        self._height = height
        self._radius = radius
        self.set_hexpand(True)
        self.set_vexpand(True)

    def do_measure(self, orientation, for_size):
        size = (
            self._width
            if orientation == Gtk.Orientation.HORIZONTAL
            else self._height
        )
        return size, size, -1, -1

    def do_snapshot(self, snapshot):
        width = self.get_width() or self._width
        height = self.get_height() or self._height
        if width <= 0 or height <= 0:
            return
        rect = Graphene.Rect().init(0, 0, width, height)
        if self._radius > 0:
            rounded = Gsk.RoundedRect()
            rounded.init_from_rect(
                rect, min(self._radius, width / 2, height / 2)
            )
            snapshot.push_rounded_clip(rounded)
        else:
            snapshot.push_clip(rect)

        # Preserve the target aspect ratio even if the allocation is wider
        # or narrower than expected, cropping instead of stretching.
        target_ratio = self._width / self._height
        allocation_ratio = width / height
        if allocation_ratio > target_ratio:
            draw_height = height
            draw_width = height * target_ratio
        else:
            draw_width = width
            draw_height = width / target_ratio
        bounds = Graphene.Rect().init(
            (width - draw_width) / 2,
            (height - draw_height) / 2,
            draw_width,
            draw_height,
        )
        snapshot.append_scaled_texture(
            self._texture, Gsk.ScalingFilter.TRILINEAR, bounds
        )
        snapshot.pop()


def _fixed_image(
    path: Path, width: int, height: int, radius: int
) -> Gtk.Widget:
    """Load *path* cropped to cover an exact *width* x *height* box."""
    texture = image_cache.load_cropped_texture(path, width, height)
    return _RoundedTexture(texture, width, height, radius)


def _make_child(
    path: Path | None,
    width: int,
    height: int,
    radius: int,
    fallback_icon: str,
    icon_size: int,
) -> Gtk.Widget:
    if path is not None and Path(path).exists():
        try:
            if width > 0 and height > 0:
                return _fixed_image(Path(path), width, height, radius)
            return build_thumbnail_image(path)
        except Exception as exc:
            logger.debug("Could not load thumbnail %s: %s", path, exc)
    return build_thumbnail_fallback(fallback_icon, icon_size)


def _apply(
    container: Gtk.Box,
    path: Path | None,
    width: int,
    height: int,
    radius: int,
    fallback_icon: str,
    icon_size: int,
) -> bool:
    if path is not None:
        try:
            child = _make_child(
                path, width, height, radius, fallback_icon, icon_size
            )
            replace_box_child(container, child)
        except Exception:
            logger.debug("Could not apply thumbnail %s", path, exc_info=True)
    return GLib.SOURCE_REMOVE


def build_async_thumbnail(
    url: str,
    *,
    width: int = -1,
    height: int = THUMBNAIL_DISPLAY_HEIGHT,
    fallback_icon: str = THUMBNAIL_ICON,
    icon_size: int = THUMBNAIL_FALLBACK_ICON_SIZE,
    expand: bool = True,
    css_class: str = "thumbnail",
    max_age: float | None = None,
    fetch_width: int = STREAM_THUMBNAIL_FETCH_WIDTH,
    fetch_height: int = STREAM_THUMBNAIL_FETCH_HEIGHT,
    radius: int = 6,
) -> Gtk.Widget:
    """Return a widget showing *url* from cache, downloading if needed.

    Cached files older than *max_age* seconds are shown immediately while
    a fresh copy downloads in the background.
    """
    if is_placeholder_url(url):
        url = ""

    container = Gtk.Box()
    if css_class:
        for cls in css_class.split():
            container.add_css_class(cls)
    container.set_overflow(Gtk.Overflow.HIDDEN)
    container.set_size_request(width, height)
    container.set_valign(Gtk.Align.CENTER)
    if width > 0:
        container.set_halign(Gtk.Align.START)
        container.set_hexpand(False)
    elif expand:
        container.set_hexpand(True)

    path = (
        image_cache.path_for(url, fetch_width, fetch_height) if url else None
    )
    cached = path if path is not None and path.exists() else None
    replace_box_child(
        container,
        _make_child(
            cached, width, height, radius, fallback_icon, icon_size
        ),
    )
    fresh = cached is not None and image_cache.is_fresh(cached, max_age)
    if not fresh and url:
        image_cache.request(
            url,
            fetch_width,
            fetch_height,
            lambda result, c=container: _apply(
                c, result, width, height, radius, fallback_icon, icon_size
            ),
        )
    return container


def _apply_avatar(avatar: Adw.Avatar, path: Path | None) -> None:
    if path is None:
        return
    try:
        if Path(path).exists():
            avatar.set_custom_image(
                image_cache.load_cropped_texture(Path(path), 1, 1)
            )
    except Exception:
        logger.debug("Could not apply avatar %s", path, exc_info=True)


def build_async_avatar(
    url: str, *, size: int = 48, name: str = ""
) -> Adw.Avatar:
    """Return an ``Adw.Avatar`` loaded asynchronously from cache/network."""
    avatar = Adw.Avatar.new(size, name, bool(name))
    avatar.set_valign(Gtk.Align.CENTER)
    avatar.set_halign(Gtk.Align.CENTER)
    avatar.set_hexpand(False)
    if not url:
        return avatar
    path = image_cache.path_for(url, AVATAR_FETCH_SIZE, AVATAR_FETCH_SIZE)
    if path.exists():
        _apply_avatar(avatar, path)
    else:
        image_cache.request(
            url,
            AVATAR_FETCH_SIZE,
            AVATAR_FETCH_SIZE,
            lambda p, a=avatar: _apply_avatar(a, p),
        )
    return avatar
