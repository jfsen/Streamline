# third_party_emotes.py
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

"""BTTV, 7TV and FFZ emote provider — fetches global and channel emotes."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

import requests

from .. import paths
from ..cache import JsonFile
from .config import (
    EMOTE_API_TIMEOUT,
    EMOTE_CACHE_TTL,
    _BTTV_CHANNEL,
    _BTTV_GLOBAL,
    _FFZ_CHANNEL,
    _FFZ_GLOBAL,
    _SEVENTV_CHANNEL,
    _SEVENTV_GLOBAL,
)

logger = logging.getLogger(__name__)


# ── Cache ───────────────────────────────────────────────────


def _cache_path(source: str, identifier: str, prefer_static: bool = False):
    suffix = "-static" if prefer_static else ""
    return paths.emote_json_dir() / f"{source}-{identifier}{suffix}.json"


def _load_cache(source: str, identifier: str, prefer_static: bool = False):
    data = JsonFile(_cache_path(source, identifier, prefer_static)).read()
    if not isinstance(data, dict):
        return None
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(data["ts"])
        scope = "global" if identifier == "global" else "channel"
        if age.total_seconds() > EMOTE_CACHE_TTL[source][scope]:
            return None
        emotes = data["emotes"]
        if not isinstance(emotes, dict):
            return None
        # Invalidate old-format caches (plain URL strings).
        if emotes and isinstance(next(iter(emotes.values())), str):
            logger.debug("Invalidating old-format cache: %s/%s", source, identifier)
            return None
        return emotes
    except (KeyError, TypeError, ValueError) as exc:
        logger.debug("Corrupt emote cache %s/%s: %s", source, identifier, exc)
        return None


def _save_cache(
    source: str, identifier: str, emotes: dict, prefer_static: bool = False
) -> None:
    JsonFile(_cache_path(source, identifier, prefer_static)).write(
        {
            "ts": datetime.now(timezone.utc).isoformat(),
            "emotes": emotes,
        }
    )


# ── Fetching ────────────────────────────────────────────────


def _fetch_json(url: str, is_global: bool = False):
    try:
        response = requests.get(url, timeout=EMOTE_API_TIMEOUT)
        response.raise_for_status()
        return response.json()
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status == 404 and not is_global:
            # Channel-specific 404: streamer simply doesn't use this service.
            logger.debug("Streamer does not use this emote service: %s", url)
        else:
            logger.warning("HTTP error fetching %s: %s", url, exc)
        return None
    except requests.RequestException as exc:
        logger.warning("Failed to fetch %s: %s", url, exc)
        return None


def _fetch_emotes(
    source, identifier, url, parse_fn, prefer_static, is_global
):
    """Load an emote set from cache or fetch + cache it.

    Returns ``(emotes, fetched_from_network)``.
    """
    cached = _load_cache(source, identifier, prefer_static)
    if cached is not None:
        return cached, False
    data = _fetch_json(url, is_global=is_global)
    if data is None:
        return {}, True  # API error — don't overwrite any existing cache
    try:
        emotes = parse_fn(data, prefer_static)
    except (KeyError, TypeError, AttributeError) as exc:
        logger.warning("Unexpected %s emote payload: %s", source, exc)
        return {}, True
    _save_cache(source, identifier, emotes, prefer_static)
    return emotes, True


# ── Provider parsers ────────────────────────────────────────


def _bttv_emotes(emotes: list, prefer_static: bool) -> dict:
    result = {}
    for emote in emotes:
        code = emote.get("code")
        emote_id = emote.get("id")
        if code and emote_id:
            url = f"https://cdn.betterttv.net/emote/{emote_id}/1x"
            if prefer_static:
                url += ".png"
            result[code] = {"url": url, "source": "BTTV"}
    return result


def _parse_bttv_global(data, prefer_static):
    return _bttv_emotes(data if isinstance(data, list) else [], prefer_static)


def _parse_bttv_channel(data, prefer_static):
    emotes = data.get("sharedEmotes", []) + data.get("channelEmotes", [])
    return _bttv_emotes(emotes, prefer_static)


def _pick_7tv_file(files: list, prefer_static: bool):
    """Pick a file name from 7TV's files array."""
    if not files:
        return None
    if prefer_static:
        for f in files:
            if f.get("static_name"):
                return f["static_name"]
        for f in files:
            if not f.get("frame_count"):
                return f["name"]
    return files[0]["name"]


def _seventv_emotes(emotes: list, prefer_static: bool) -> dict:
    result = {}
    for emote in emotes:
        name = emote.get("name")
        emote_id = emote.get("id")
        if not (name and emote_id):
            continue
        host = (emote.get("data") or {}).get("host") or {}
        files = host.get("files") or []
        filename = _pick_7tv_file(files, prefer_static) or f"{emote_id}/1x.webp"
        base = host.get("url") or "//cdn.7tv.app/emote"
        result[name] = {"url": f"https:{base}/{filename}", "source": "7TV"}
    return result


def _parse_7tv_global(data, prefer_static):
    return _seventv_emotes(data.get("emotes", []), prefer_static)


def _parse_7tv_channel(data, prefer_static):
    emote_set = data.get("emote_set") or {}
    return _seventv_emotes(emote_set.get("emotes", []), prefer_static)


def _ffz_emotes(emoticons: list) -> dict:
    result = {}
    for emote in emoticons:
        name = emote.get("name")
        emote_id = emote.get("id")
        if (
            name
            and emote_id
            and not emote.get("hidden")
            and not emote.get("modifier")
        ):
            result[name] = {
                "url": f"https://cdn.frankerfacez.com/emoticon/{emote_id}/1",
                "source": "FFZ",
            }
    return result


def _parse_ffz_global(data, _prefer_static):
    result = {}
    sets = data.get("sets", {})
    for set_id in data.get("default_sets", []):
        emoticons = (sets.get(str(set_id)) or {}).get("emoticons", [])
        result.update(_ffz_emotes(emoticons))
    return result


def _parse_ffz_channel(data, _prefer_static):
    room_set = (data.get("room") or {}).get("set")
    if not room_set:
        return {}
    sets = data.get("sets", {})
    emoticons = (sets.get(str(room_set)) or {}).get("emoticons", [])
    return _ffz_emotes(emoticons)


# ── Trie ────────────────────────────────────────────────────


def build_trie(emotes: dict[str, dict]) -> dict:
    """Build a character trie from emote names for fast text scanning."""
    trie: dict = {}
    for name, data in emotes.items():
        node = trie
        for ch in name:
            node = node.setdefault(ch, {})
        node[""] = data  # sentinel holds {url, source}
    return trie


# ── Public API ──────────────────────────────────────────────


class ThirdPartyEmotes:
    """Fetches and caches BTTV/7TV/FFZ emotes for a channel."""

    def __init__(self, user_id, prefer_static=False):
        self._user_id = user_id
        self._prefer_static = prefer_static
        self._emotes: dict[str, dict] = {}
        self._trie: dict = {}

    def load(self) -> None:
        """Fetch all emote sets in parallel, then merge in priority order.

        Priority (lowest→highest): FFZ < 7TV < BTTV, global < channel.
        Results are merged after all fetches finish so the outcome is
        deterministic regardless of which request completes first.
        """
        ps = self._prefer_static
        jobs = [
            lambda: _fetch_emotes(
                "ffz", "global", _FFZ_GLOBAL, _parse_ffz_global, ps, True
            ),
            lambda: _fetch_emotes(
                "7tv", "global", _SEVENTV_GLOBAL, _parse_7tv_global, ps, True
            ),
            lambda: _fetch_emotes(
                "bttv", "global", _BTTV_GLOBAL, _parse_bttv_global, ps, True
            ),
        ]
        if self._user_id:
            user_id = self._user_id
            jobs.extend(
                [
                    lambda: _fetch_emotes(
                        "ffz",
                        user_id,
                        _FFZ_CHANNEL.format(user_id=user_id),
                        _parse_ffz_channel,
                        ps,
                        False,
                    ),
                    lambda: _fetch_emotes(
                        "7tv",
                        user_id,
                        _SEVENTV_CHANNEL.format(user_id=user_id),
                        _parse_7tv_channel,
                        ps,
                        False,
                    ),
                    lambda: _fetch_emotes(
                        "bttv",
                        user_id,
                        _BTTV_CHANNEL.format(user_id=user_id),
                        _parse_bttv_channel,
                        ps,
                        False,
                    ),
                ]
            )

        results: list[tuple[dict, bool]] = [({}, False) for _ in jobs]

        def _run(index: int, job) -> None:
            try:
                results[index] = job()
            except Exception as exc:  # defensive: a provider must not break chat
                logger.warning("Emote provider %s failed: %s", index, exc)

        threads = []
        for index, job in enumerate(jobs):
            thread = threading.Thread(
                target=_run, args=(index, job), daemon=True, name="emote-fetch"
            )
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join()

        merged: dict[str, dict] = {}
        fetched = 0
        for result, was_fetched in results:
            merged.update(result)
            fetched += int(was_fetched)
        self._emotes = merged
        self._trie = build_trie(merged)
        logger.debug(
            "Loaded %s third-party emotes for %s (%s/%s sets fetched)",
            len(merged),
            self._user_id or "global-only",
            fetched,
            len(jobs),
        )

    def find_emotes(self, text: str) -> list[dict]:
        """Scan *text* for known emote names using the trie."""
        trie = self._trie
        if not trie:
            return []
        result = []
        i = 0
        n = len(text)
        while i < n:
            node = trie
            best_data = None
            best_end = i
            j = i
            while j < n and text[j] in node:
                node = node[text[j]]
                j += 1
                if "" in node:
                    best_data = node[""]
                    best_end = j
            if best_data:
                before = i == 0 or text[i - 1].isspace()
                after = best_end == n or text[best_end].isspace()
                if before and after:
                    result.append(
                        {
                            "source": best_data["source"],
                            "name": text[i:best_end],
                            "url": best_data["url"],
                            "positions": [(i, best_end - 1)],
                        }
                    )
                    i = best_end
                    continue
            i += 1
        return result
