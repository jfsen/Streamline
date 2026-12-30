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
    """Root directory for Streamline caches.

    Flatpak already scopes ``XDG_CACHE_HOME`` to the app, so use it
    directly there; otherwise follow the app-ID directory convention.
    """
    base = Path(GLib.get_user_cache_dir())
    return base if IS_FLATPAK else base / APP_ID


def state_dir() -> Path:
    """Directory for persistent Streamline state such as logs."""
    if IS_FLATPAK:
        # Flatpak does not guarantee a sandbox-scoped XDG_STATE_HOME.
        return Path(GLib.get_user_data_dir()) / "state"
    return Path(GLib.get_user_state_dir()) / APP_ID


def log_file() -> Path:
    return state_dir() / "streamline.log"


def token_cache_path() -> Path:
    return cache_dir() / "token.json"


def users_cache_path() -> Path:
    return cache_dir() / "users.json"


def streams_cache_path() -> Path:
    return cache_dir() / "streams.json"


def images_dir() -> Path:
    """Shared URL-keyed image cache."""
    return cache_dir() / "images"


def vods_dir() -> Path:
    return cache_dir() / "vods"


def vod_cache_path(streamer: str) -> Path:
    return vods_dir() / f"{streamer}.json"


def clips_dir() -> Path:
    return cache_dir() / "clips"


def clip_cache_path(streamer: str, time_range: str = "all") -> Path:
    suffix = "" if time_range == "all" else f"-{time_range}"
    return clips_dir() / f"{streamer}{suffix}.json"


def discover_dir() -> Path:
    return cache_dir() / "discover"


def emote_json_dir() -> Path:
    return cache_dir() / "emotes"


def emote_image_dir() -> Path:
    return cache_dir() / "emotes" / "images"

