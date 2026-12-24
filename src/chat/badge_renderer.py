# badge_renderer.py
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

"""Bundled SVG chat badges, rasterised once and cached as Gdk.Textures."""

from __future__ import annotations

import atexit
import logging
import shutil
import tempfile
from pathlib import Path

from gi.repository import Gdk, Gio

logger = logging.getLogger(__name__)

BADGE_DIR = Path(__file__).parent / "badges"

# Load all bundled SVGs once at import time.
BADGE_SVGS: dict[str, str] = {}
for _file in BADGE_DIR.glob("*.svg"):
    BADGE_SVGS[_file.stem] = _file.read_text(encoding="utf-8")

_badge_tempdir_path: str | None = None
_badge_texture_cache: dict[str, Gdk.Texture] = {}


def _tempdir() -> str:
    global _badge_tempdir_path
    if _badge_tempdir_path is None:
        _badge_tempdir_path = tempfile.mkdtemp(prefix="streamline-badges-")
        atexit.register(shutil.rmtree, _badge_tempdir_path, ignore_errors=True)
    return _badge_tempdir_path


def _make_tempfile(badge_id: str, svg_data: str) -> Gio.File | None:
    path = Path(_tempdir()) / f"{badge_id}.svg"
    if not path.exists():
        try:
            path.write_text(svg_data, encoding="utf-8")
        except OSError:
            logger.debug("Failed to write badge tempfile: %s", badge_id)
            return None
    return Gio.File.new_for_path(str(path))


def get_badge_texture(badge_id: str, svg_data: str) -> Gdk.Texture | None:
    """Return a cached (or newly created) Gdk.Texture for *badge_id*."""
    cached = _badge_texture_cache.get(badge_id)
    if cached is not None:
        return cached
    gfile = _make_tempfile(badge_id, svg_data)
    if gfile is None:
        return None
    try:
        texture = Gdk.Texture.new_from_file(gfile)
    except Exception as exc:  # e.g. GLib.Error for malformed SVG
        logger.debug("Failed to load badge %s: %s", badge_id, exc)
        return None
    _badge_texture_cache[badge_id] = texture
    return texture
