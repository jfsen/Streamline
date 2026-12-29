# config.py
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

"""Centralised application-level tunables for Streamline.

Durations are seconds unless the name ends in ``_MS`` (milliseconds).
Pixel sizes are logical pixels.  Chat-specific tunables live in
``src/chat/config.py``.
"""

import os

# ── Window ──────────────────────────────────────────────────
# Main window geometry in logical pixels.

MIN_WIDTH = 320
MIN_HEIGHT = 400
DEFAULT_WIDTH = 360
DEFAULT_HEIGHT = 700

# ── Themes ──────────────────────────────────────────────────
# Builtin themes use Adwaita palettes; custom ones use .css files
# bundled in the GResource.  To add a new custom theme:
#   1. Create its .css file in src/css/
#   2. Add it to src/streamline.gresource.xml
#   3. Append its base name (without .css) to _CUSTOM_THEME_FILES
# The preferences combo row is built from THEME_KEYS in code, so no
# UI file changes are needed.

_CUSTOM_THEME_FILES = ["anthracite", "justin", "oxide"]
THEME_KEYS = ["system", "light", "dark"] + _CUSTOM_THEME_FILES

# ── Player and playback ─────────────────────────────────────
# Media player backends, stream quality presets and probe timeout.

PLAYER_KEYS = ["mpv", "vlc", "custom"]
QUALITY_KEYS = ["High", "Medium", "Low", "Custom"]
QUALITY_PRESETS = {
    "High": "1080p60,1080p,720p60,720p,best",
    "Medium": "720p,720p60,480p,best",
    "Low": "480p,360p,worst",
}
PLAYER_DISCOVERY_TIMEOUT_SECONDS = 5  # flatpak-spawn host lookup timeout

# ── Twitch API ──────────────────────────────────────────────
# Credentials are resolved at import time, in this order:
#   1. STREAMLINE_TWITCH_CLIENT_ID / STREAMLINE_TWITCH_CLIENT_SECRET
#      environment variables
#   2. src/credentials.py (local, gitignored — copy from
#      credentials.example.py)
#   3. empty defaults below
# If nothing is set the API is skipped and cached data is still shown.

TWITCH_CLIENT_ID = ""
TWITCH_CLIENT_SECRET = ""

if not TWITCH_CLIENT_ID:
    TWITCH_CLIENT_ID = os.environ.get("STREAMLINE_TWITCH_CLIENT_ID", "")
if not TWITCH_CLIENT_SECRET:
    TWITCH_CLIENT_SECRET = os.environ.get("STREAMLINE_TWITCH_CLIENT_SECRET", "")

if not TWITCH_CLIENT_ID or not TWITCH_CLIENT_SECRET:
    try:
        from .credentials import (  # type: ignore[import-untyped]
            TWITCH_CLIENT_ID as _fid,
        )
        from .credentials import (
            TWITCH_CLIENT_SECRET as _fsec,
        )

        if not TWITCH_CLIENT_ID:
            TWITCH_CLIENT_ID = _fid
        if not TWITCH_CLIENT_SECRET:
            TWITCH_CLIENT_SECRET = _fsec
    except ImportError:
        pass

TWITCH_TOKEN_TIMEOUT_SECONDS = 10
TWITCH_STREAMS_TIMEOUT_SECONDS = 30
TWITCH_USERS_TIMEOUT_SECONDS = 10
TWITCH_VODS_TIMEOUT_SECONDS = 15
TWITCH_TOKEN_EXPIRY_FALLBACK_SECONDS = 3600
TWITCH_USERS_BATCH_SIZE = 100  # Helix maximum per /users request

# ── Caching and refresh ─────────────────────────────────────
# Allowed auto-refresh intervals, retry delay and cache lifetimes.

AUTO_REFRESH_INTERVAL_CHOICES_SECONDS = [180, 300, 600, 900]
AUTO_REFRESH_RETRY_DELAY_MS = 15000
STREAMS_CACHE_COOLDOWN_SECONDS = 60

# Shared image cache.
IMAGE_DOWNLOAD_TIMEOUT_SECONDS = 10
IMAGE_CACHE_MAX_WORKERS = 4
IMAGE_CACHE_TEXTURE_ENTRIES = 128
IMAGE_CACHE_MAX_BYTES = 64 * 1024 * 1024
IMAGE_CACHE_MAX_AGE_SECONDS = 30 * 24 * 3600

# ── Images and thumbnails ───────────────────────────────────
# Fetch sizes are source request sizes; display sizes are logical pixels.

AVATAR_FETCH_SIZE = 96  # square source request
STREAM_THUMBNAIL_FETCH_WIDTH = 640
STREAM_THUMBNAIL_FETCH_HEIGHT = 360
THUMBNAIL_DISPLAY_HEIGHT = 120
THUMBNAIL_FALLBACK_ICON_SIZE = 48
STREAM_THUMBNAIL_STALE_SECONDS = 300  # refresh cached live previews after 5 min
STREAM_THUMBNAIL_CROSSFADE_MS = 400

# ── VODs ───────────────────────────────────────────────────

VOD_FETCH_LIMIT = 100  # Helix maximum per VOD request
VOD_PAGE_SIZE = 10  # rows shown per batch
VOD_CACHE_TTL_SECONDS = 3600  # 1 hour
VOD_REFRESH_COOLDOWN_SECONDS = 60

# ── Discover ───────────────────────────────────────────────

DISCOVER_FETCH_LIMIT = 100  # Helix maximum per API page request
DISCOVER_PAGE_SIZE = 20  # results revealed per "Show more" step
DISCOVER_SEARCH_MAX_WIDTH = 520  # search box max width in px
DISCOVER_SEARCH_CACHE_ENTRIES = 32  # distinct search pages kept in memory
DISCOVER_TOP_GAMES_TTL_SECONDS = 1200  # top categories change slowly
DISCOVER_CATEGORY_STREAMS_TTL_SECONDS = 300  # first page reuse
DISCOVER_CATEGORY_REFRESH_COOLDOWN_SECONDS = 180  # manual refresh limit
DISCOVER_SEARCH_TTL_SECONDS = 300  # recent search pages reuse
DISCOVER_CACHE_MAX_AGE_SECONDS = 7 * 24 * 3600
DISCOVER_AVATAR_SIZE = 48  # search-result avatar diameter
CATEGORY_ART_WIDTH = 54
CATEGORY_ART_HEIGHT = 72
CATEGORY_ART_FETCH_WIDTH = 108
CATEGORY_ART_FETCH_HEIGHT = 144
CATEGORY_ART_FALLBACK_ICON_SIZE = 24

# ── Streamer rows ───────────────────────────────────────────
# Row UI timing (milliseconds) and avatar sizes (pixels).

ROW_HIGHLIGHT_MS = 10000  # just-went-online static highlight duration
PILL_SHOW_MS = 10000  # online-change pill static display duration
PILL_FADE_MS = 2000  # fade-out animation duration (shared by highlight and pill)
ROW_AVATAR_SIZE = 48  # avatar play button in standard rows
CARD_AVATAR_SIZE = 44  # avatar play button in stream cards
