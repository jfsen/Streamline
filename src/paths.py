# paths.py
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

"""Filesystem locations and runtime environment constants.

Every module that reads or writes cached data resolves its path here so
the on-disk layout is defined in exactly one place.  Path getters are
pure (they do not create directories); writers create parent directories
on demand.
"""

from __future__ import annotations

import os
from pathlib import Path

from gi.repository import GLib

APP_ID = "org.jfsen.Streamline"

#: True when running inside a Flatpak sandbox.
IS_FLATPAK = os.path.exists("/.flatpak-info")

#: Command used to invoke streamlink (bundled in the Flatpak sandbox).
STREAMLINK_CMD = ["streamlink"]


def cache_dir() -> Path:
    """Root directory for all Streamline caches and logs."""
    return Path(GLib.get_user_cache_dir()) / "Streamline"


def log_file() -> Path:
    return cache_dir() / "streamline.log"


def token_cache_path() -> Path:
    return cache_dir() / "token.json"


def users_cache_path() -> Path:
    return cache_dir() / "users.json"


def streams_cache_path() -> Path:
    return cache_dir() / "streams.json"


def avatars_dir() -> Path:
    return cache_dir() / "avatars"


def avatar_path(login: str) -> Path:
    return avatars_dir() / f"{login}.jpg"


def stream_thumbnails_dir() -> Path:
    return cache_dir() / "thumbnails"


def stream_thumbnail_path(streamer: str) -> Path:
    return stream_thumbnails_dir() / f"{streamer}.jpg"


def vods_dir() -> Path:
    return cache_dir() / "vods"


def vod_cache_path(streamer: str) -> Path:
    return vods_dir() / f"{streamer}.json"


def vod_thumbnails_dir(streamer: str) -> Path:
    return vods_dir() / "thumbnails" / streamer


def discover_dir() -> Path:
    return cache_dir() / "discover"


def game_art_path(game_id: str) -> Path:
    return discover_dir() / f"game-{game_id}.jpg"


def emote_json_dir() -> Path:
    return cache_dir() / "emotes"


def emote_image_dir() -> Path:
    return cache_dir() / "emotes" / "images"

