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
    DISCOVER_FETCH_LIMIT,
    DISCOVER_PAGE_SIZE,
    DISCOVER_SEARCH_CACHE_ENTRIES,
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
        self, limit: int = DISCOVER_FETCH_LIMIT, *, force: bool = False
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
                        logger.debug(
                            "Using cached top categories (%s of %s)",
                            min(limit, len(games)),
                            len(games),
                        )
                        return [dict(game) for game in games[:limit]]
            games = [
                dict(game) for game in self.twitch.get_top_games(limit=limit)
            ]
            logger.debug("Fetched %s top categories", len(games))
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
        logger.debug(
            "Using cached search results for %r (%s channels)",
            query.strip(),
            len(channels),
        )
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
        logger.debug(
            "Fetched %s search results for %r (next page: %s)",
            len(channels),
            query.strip(),
            bool(cursor),
        )
        self._search.set(
            key, ([dict(channel) for channel in channels], cursor)
        )
        return [dict(channel) for channel in channels], cursor

    # ── Category streams ─────────────────────────────────────

    @staticmethod
    def _normalize_languages(languages) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    str(language).strip().lower()
                    for language in (languages or ())
                    if str(language).strip()
                }
            )
        )

    def _category_cache(
        self, game_id: str, languages: tuple[str, ...] = ()
    ) -> JsonTtlCache:
        name = _safe_name(game_id)
        if languages:
            suffix = "_".join(_safe_name(lang) for lang in languages)
            name = f"{name}-{suffix}"
        with self._lock:
            cache = self._category_caches.get(name)
            if cache is None:
                cache = JsonTtlCache(
                    self._dir / "categories" / f"{name}.json",
                    DISCOVER_CATEGORY_STREAMS_TTL_SECONDS,
                )
                self._category_caches[name] = cache
            return cache

    def category_cache_age(
        self, game_id: str, languages=()
    ) -> float | None:
        """Return seconds since this category entry was last written."""
        langs = self._normalize_languages(languages)
        return self._category_cache(game_id, langs).age()

    @staticmethod
    def _category_payload(
        cached, limit: int, *, reset: bool = False
    ) -> dict:
        if reset or not isinstance(cached, dict):
            return {"limit": limit, "pages": {}}
        if cached.get("limit") != limit:
            return {"limit": limit, "pages": {}}
        pages = cached.get("pages")
        if isinstance(pages, dict):
            normalized_pages = {}
            for key, page in pages.items():
                if not isinstance(page, dict):
                    continue
                streams = page.get("streams")
                if not isinstance(streams, list):
                    streams = []
                normalized_pages[str(key)] = {
                    "streams": [dict(stream) for stream in streams],
                    "cursor": page.get("cursor"),
                }
            return {"limit": limit, "pages": normalized_pages}
        # Legacy single-page cache format.
        payload = {"limit": limit, "pages": {}}
        streams = cached.get("streams")
        if isinstance(streams, list):
            payload["pages"][""] = {
                "streams": [dict(stream) for stream in streams],
                "cursor": cached.get("cursor"),
            }
        return payload

    def cached_streams_by_game(
        self,
        game_id: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
        languages=(),
    ) -> tuple[list[dict], str | None] | None:
        langs = self._normalize_languages(languages)
        cached = self._category_cache(game_id, langs).get()
        if not isinstance(cached, dict) or cached.get("limit") != limit:
            return None
        pages = cached.get("pages")
        if isinstance(pages, dict):
            page = pages.get(after or "")
            if not isinstance(page, dict):
                return None
            streams = page.get("streams")
            cursor = page.get("cursor")
        else:
            # Legacy single-page cache format.
            if after is not None:
                return None
            streams = cached.get("streams")
            cursor = cached.get("cursor")
        if not isinstance(streams, list):
            return None
        logger.debug(
            "Using cached streams for category %s (after=%s, languages=%s)",
            game_id,
            bool(after),
            ",".join(langs) or "any",
        )
        return [dict(stream) for stream in streams], cursor

    def get_streams_by_game(
        self,
        game_id: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
        languages=(),
        *,
        force: bool = False,
    ) -> tuple[list[dict], str | None]:
        if self.twitch is None:
            raise RuntimeError("Twitch API is not configured")
        langs = self._normalize_languages(languages)
        if not force:
            cached = self.cached_streams_by_game(
                game_id, limit, after=after, languages=langs
            )
            if cached is not None:
                return cached
        streams, cursor = self.twitch.get_streams_by_game(
            game_id,
            limit=limit,
            after=after,
            languages=langs,
        )
        streams = [dict(stream) for stream in streams]
        logger.debug(
            "Fetched %s streams for category %s (after=%s, languages=%s)",
            len(streams),
            game_id,
            bool(after),
            ",".join(langs) or "any",
        )
        cache = self._category_cache(game_id, langs)
        with self._lock:
            payload = self._category_payload(
                cache.get(), limit, reset=force and after is None
            )
            payload["pages"][after or ""] = {
                "streams": [dict(stream) for stream in streams],
                "cursor": cursor,
            }
            cache.set(payload)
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
        if removed:
            logger.debug("Pruned %s stale Discover cache file(s)", removed)
        return removed
