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

"""Asynchronously loaded, disk-cached thumbnail widgets."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from time import time

import gi
import requests

gi.require_version("Adw", "1")
gi.require_version("Gsk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gsk, Graphene, Gtk

from .cache import write_bytes_atomic
from .config import THUMBNAIL_HEIGHT, THUMBNAIL_ICON_SIZE
from .widgets import (
    THUMBNAIL_ICON,
    build_thumbnail_fallback,
    build_thumbnail_image,
    replace_box_child,
)

logger = logging.getLogger(__name__)


def _sized_url(url: str, width: int, height: int) -> str:
    w, h = str(width), str(height)
    return (
        url.replace("%{width}", w)
        .replace("%{height}", h)
        .replace("{width}", w)
        .replace("{height}", h)
    )


def _download(url: str, path: Path, width: int, height: int) -> bool:
    try:
        response = requests.get(_sized_url(url, width, height), timeout=10)
        response.raise_for_status()
        return write_bytes_atomic(path, response.content)
    except Exception as exc:
        logger.debug("Thumbnail download failed for %s: %s", path, exc)
        return False


def _crop_to_aspect(path: Path, aspect_width: int, aspect_height: int):
    """Crop *path* to the target aspect ratio at its native resolution."""
    pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
    source_width, source_height = pixbuf.get_width(), pixbuf.get_height()
    if source_width <= 0 or source_height <= 0:
        raise ValueError("empty image")

    target_ratio = aspect_width / aspect_height
    source_ratio = source_width / source_height
    if source_ratio > target_ratio:
        crop_width = max(1, min(source_width, round(source_height * target_ratio)))
        x = (source_width - crop_width) // 2
        pixbuf = pixbuf.new_subpixbuf(x, 0, crop_width, source_height)
    elif source_ratio < target_ratio:
        crop_height = max(1, min(source_height, round(source_width / target_ratio)))
        y = (source_height - crop_height) // 2
        pixbuf = pixbuf.new_subpixbuf(0, y, source_width, crop_height)
    return pixbuf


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
    pixbuf = _crop_to_aspect(path, width, height)
    return _RoundedTexture(
        Gdk.Texture.new_for_pixbuf(pixbuf), width, height, radius
    )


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
    path: Path,
    width: int,
    height: int,
    radius: int,
    fallback_icon: str,
    icon_size: int,
) -> bool:
    try:
        child = _make_child(
            path, width, height, radius, fallback_icon, icon_size
        )
        replace_box_child(container, child)
    except Exception:
        logger.debug("Could not apply thumbnail %s", path, exc_info=True)
    return GLib.SOURCE_REMOVE


def _fetch_async(
    url: str,
    path: Path,
    container: Gtk.Box,
    fetch_width: int,
    fetch_height: int,
    width: int,
    height: int,
    radius: int,
    fallback_icon: str,
    icon_size: int,
) -> None:
    def _worker():
        if _download(url, path, fetch_width, fetch_height):
            GLib.idle_add(
                _apply,
                container,
                path,
                width,
                height,
                radius,
                fallback_icon,
                icon_size,
            )

    threading.Thread(target=_worker, daemon=True, name="thumbnail").start()


def _is_fresh(path: Path, max_age: float | None) -> bool:
    if max_age is None:
        return True
    try:
        return time() - path.stat().st_mtime <= max_age
    except OSError:
        return False


def build_async_thumbnail(
    url: str,
    path: Path | None,
    *,
    width: int = -1,
    height: int = THUMBNAIL_HEIGHT,
    fallback_icon: str = THUMBNAIL_ICON,
    icon_size: int = THUMBNAIL_ICON_SIZE,
    expand: bool = True,
    css_class: str = "thumbnail",
    max_age: float | None = None,
    fetch_width: int = 640,
    fetch_height: int = 360,
    radius: int = 6,
) -> Gtk.Widget:
    """Return a widget showing *path*, downloading from *url* when needed.

    Cached files older than *max_age* seconds are shown immediately while
    a fresh copy downloads in the background.
    """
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

    cached = Path(path) if path is not None and Path(path).exists() else None
    replace_box_child(
        container,
        _make_child(
            cached, width, height, radius, fallback_icon, icon_size
        ),
    )
    fresh = cached is not None and _is_fresh(cached, max_age)
    if not fresh and url and path is not None:
        _fetch_async(
            url,
            Path(path),
            container,
            fetch_width,
            fetch_height,
            width,
            height,
            radius,
            fallback_icon,
            icon_size,
        )
    return container


def _avatar_texture(path: Path) -> Gdk.Texture:
    pixbuf = _crop_to_aspect(path, 1, 1)
    return Gdk.Texture.new_for_pixbuf(pixbuf)


def _apply_avatar(avatar: Adw.Avatar, path: Path) -> bool:
    try:
        if Path(path).exists():
            avatar.set_custom_image(_avatar_texture(Path(path)))
    except Exception:
        logger.debug("Could not apply avatar %s", path, exc_info=True)
    return GLib.SOURCE_REMOVE


def _fetch_avatar_async(url: str, path: Path, avatar: Adw.Avatar) -> None:
    def _worker():
        if _download(url, path, 96, 96):
            GLib.idle_add(_apply_avatar, avatar, path)

    threading.Thread(target=_worker, daemon=True, name="avatar").start()


def build_async_avatar(
    url: str, path: Path | None, *, size: int = 48, name: str = ""
) -> Adw.Avatar:
    """Return an ``Adw.Avatar`` loaded asynchronously from cache/network."""
    avatar = Adw.Avatar.new(size, name, bool(name))
    avatar.set_valign(Gtk.Align.CENTER)
    avatar.set_halign(Gtk.Align.CENTER)
    avatar.set_hexpand(False)
    cached = Path(path) if path is not None and Path(path).exists() else None
    if cached is not None:
        _apply_avatar(avatar, cached)
    elif url and path is not None:
        _fetch_avatar_async(url, Path(path), avatar)
    return avatar
