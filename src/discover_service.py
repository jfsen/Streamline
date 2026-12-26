# discover_service.py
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

"""Discover data repository: API calls plus memory/disk TTL caches."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from time import time

from . import paths
from .cache import JsonTtlCache, MemoryTtlCache, clear_directory
from .config import (
    DISCOVER_CACHE_MAX_AGE_SECONDS,
    DISCOVER_CATEGORY_STREAMS_TTL_SECONDS,
    DISCOVER_PAGE_SIZE,
    DISCOVER_SEARCH_CACHE_ENTRIES,
    DISCOVER_TOP_CATEGORIES_LIMIT,
    DISCOVER_SEARCH_TTL_SECONDS,
    DISCOVER_TOP_GAMES_TTL_SECONDS,
)

logger = logging.getLogger(__name__)


def _safe_name(value: str) -> str:
    cleaned = "".join(c for c in value if c.isalnum() or c in "-_")
    return cleaned or "unknown"


class DiscoverService:
    """Owns Discover API access and all Discover caches."""

    def __init__(self, twitch=None, cache_dir: Path | None = None):
        self.twitch = twitch
        self._lock = threading.RLock()
        self._dir = Path(cache_dir) if cache_dir is not None else paths.discover_dir()
        self._top_games = JsonTtlCache(
            self._dir / "top_games.json", DISCOVER_TOP_GAMES_TTL_SECONDS
        )
        self._search = MemoryTtlCache(
            DISCOVER_SEARCH_TTL_SECONDS,
            max_entries=DISCOVER_SEARCH_CACHE_ENTRIES,
        )
        self._category_caches: dict[str, JsonTtlCache] = {}

    @property
    def configured(self) -> bool:
        return self.twitch is not None

    # ── Top categories ───────────────────────────────────────

    def get_top_games(
        self, limit: int = DISCOVER_TOP_CATEGORIES_LIMIT, *, force: bool = False
    ) -> list[dict]:
        if self.twitch is None:
            raise RuntimeError("Twitch API is not configured")
        with self._lock:
            if not force:
                cached = self._top_games.get()
                if isinstance(cached, dict):
                    games = cached.get("games")
                    cached_limit = cached.get("limit", 0)
                    if (
                        isinstance(games, list)
                        and isinstance(cached_limit, int)
                        and cached_limit >= limit
                    ):
                        return [dict(game) for game in games[:limit]]
            games = [
                dict(game) for game in self.twitch.get_top_games(limit=limit)
            ]
            self._top_games.set({"limit": limit, "games": games})
            return [dict(game) for game in games]

    # ── Channel search ───────────────────────────────────────

    @staticmethod
    def _search_key(query: str, limit: int, after: str | None, live_only: bool):
        return (query.strip().lower(), int(limit), after, bool(live_only))

    def cached_search(
        self,
        query: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
        live_only: bool = False,
    ) -> tuple[list[dict], str | None] | None:
        key = self._search_key(query, limit, after, live_only)
        cached = self._search.get(key)
        if cached is None:
            return None
        channels, cursor = cached
        return [dict(channel) for channel in channels], cursor

    def search_channels(
        self,
        query: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
        live_only: bool = False,
        *,
        force: bool = False,
    ) -> tuple[list[dict], str | None]:
        if self.twitch is None:
            raise RuntimeError("Twitch API is not configured")
        key = self._search_key(query, limit, after, live_only)
        if not force:
            cached = self.cached_search(query, limit, after, live_only)
            if cached is not None:
                return cached
        channels, cursor = self.twitch.search_channels(
            query, limit=limit, after=after, live_only=live_only
        )
        channels = [dict(channel) for channel in channels]
        self._search.set(
            key, ([dict(channel) for channel in channels], cursor)
        )
        return [dict(channel) for channel in channels], cursor

    # ── Category streams ─────────────────────────────────────

    def _category_cache(self, game_id: str) -> JsonTtlCache:
        name = _safe_name(game_id)
        with self._lock:
            cache = self._category_caches.get(name)
            if cache is None:
                cache = JsonTtlCache(
                    self._dir / "categories" / f"{name}.json",
                    DISCOVER_CATEGORY_STREAMS_TTL_SECONDS,
                )
                self._category_caches[name] = cache
            return cache

    def cached_streams_by_game(
        self,
        game_id: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
    ) -> tuple[list[dict], str | None] | None:
        if after is not None:
            return None
        cached = self._category_cache(game_id).get()
        if not isinstance(cached, dict):
            return None
        streams = cached.get("streams")
        if cached.get("limit") != limit or not isinstance(streams, list):
            return None
        cursor = cached.get("cursor")
        return [dict(stream) for stream in streams], cursor

    def get_streams_by_game(
        self,
        game_id: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
        *,
        force: bool = False,
    ) -> tuple[list[dict], str | None]:
        if self.twitch is None:
            raise RuntimeError("Twitch API is not configured")
        if after is None and not force:
            cached = self.cached_streams_by_game(game_id, limit)
            if cached is not None:
                return cached
        streams, cursor = self.twitch.get_streams_by_game(
            game_id, limit=limit, after=after
        )
        streams = [dict(stream) for stream in streams]
        if after is None:
            self._category_cache(game_id).set(
                {
                    "limit": limit,
                    "streams": [dict(stream) for stream in streams],
                    "cursor": cursor,
                }
            )
        return [dict(stream) for stream in streams], cursor

    # ── Maintenance ──────────────────────────────────────────

    def clear(self) -> None:
        self.clear_memory()
        clear_directory(self._dir)

    def clear_memory(self) -> None:
        self._search.clear()
        with self._lock:
            self._category_caches.clear()

    def prune(
        self, max_age_seconds: float = DISCOVER_CACHE_MAX_AGE_SECONDS
    ) -> int:
        """Delete stale Discover JSON cache files."""
        if not self._dir.exists():
            return 0
        now = time()
        removed = 0
        for entry in self._dir.rglob("*.json"):
            try:
                if now - entry.stat().st_mtime > max_age_seconds:
                    entry.unlink()
                    removed += 1
            except OSError:
                continue
        return removed
