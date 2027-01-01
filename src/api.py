# api.py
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

"""Twitch Helix API client.

Owns the OAuth token lifecycle and user/stream/VOD HTTP calls.  Disk
caching lives in ``twitch_cache.py``; all cache writes are atomic via
``cache.py``.  Network fetches are serialized so overlapping refreshes
share cache state instead of racing.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

import requests
from gi.repository import GLib

from .config import (
    AVATAR_FETCH_SIZE,
    CLIP_FETCH_LIMIT,
    DISCOVER_FETCH_LIMIT,
    DISCOVER_PAGE_SIZE,
    TWITCH_CLIPS_TIMEOUT_SECONDS,
    TWITCH_STREAMS_TIMEOUT_SECONDS,
    TWITCH_TOKEN_EXPIRY_FALLBACK_SECONDS,
    TWITCH_TOKEN_TIMEOUT_SECONDS,
    TWITCH_USERS_BATCH_SIZE,
    TWITCH_USERS_TIMEOUT_SECONDS,
    TWITCH_VODS_TIMEOUT_SECONDS,
    VOD_FETCH_LIMIT,
)
from .image_cache import image_cache, is_placeholder_url
from .twitch_cache import StreamsCache, TokenCache, UserCache

# ── Twitch API endpoints ───────────────────────────────────

TWITCH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
TWITCH_API_BASE = "https://api.twitch.tv/helix"

logger = logging.getLogger(__name__)


class TwitchAPI:
    """Twitch Helix API client backed by disk-persisted caches."""

    def __init__(self, client_id, client_secret):
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = None
        self.token_expires_at = None
        logger.debug("Initializing API (client_id: %s...)", (client_id or "")[:5])

        # Token state is protected by _token_lock; network fetches are
        # serialized by _fetch_lock so cache updates never race.
        self._token_lock = threading.RLock()
        self._fetch_lock = threading.RLock()

        self._token_loaded = False
        self._token_cache = TokenCache()
        self._users = UserCache()
        self._streams = StreamsCache()

    # ── Token lifecycle ──────────────────────────────────────

    def _get_access_token(self):
        url = TWITCH_TOKEN_URL
        logger.debug("Requesting access token from %s", url)
        params = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "client_credentials",
        }
        try:
            response = requests.post(
                url, params=params, timeout=TWITCH_TOKEN_TIMEOUT_SECONDS
            )
            response.raise_for_status()
            data = response.json()
            with self._token_lock:
                self.access_token = data["access_token"]
                expires_in = data.get(
                    "expires_in", TWITCH_TOKEN_EXPIRY_FALLBACK_SECONDS
                )
                self.token_expires_at = datetime.now(UTC) + timedelta(
                    seconds=expires_in
                )
                self._save_token_cache()
            logger.info("Access token obtained successfully")
            return self.access_token
        except requests.exceptions.RequestException as e:
            logger.error("Failed to get access token: %s", str(e))
            raise

    def _ensure_access_token(self):
        """Ensure we have a valid access token before making API calls."""
        with self._token_lock:
            self._load_token_cache()
            if (
                self.access_token is None
                or self.token_expires_at is None
                or datetime.now(UTC) >= self.token_expires_at
            ):
                self._get_access_token()

    def _invalidate_token(self):
        """Invalidate the cached token so the next request fetches a fresh one."""
        with self._token_lock:
            self.access_token = None
            self.token_expires_at = None
            self._token_loaded = False
            self._token_cache.clear()
            logger.debug("Invalidated cached token")

    def _request_with_auth(
        self, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        """Make an authenticated request, retrying once on a 401 response."""
        self._ensure_access_token()
        headers = dict(kwargs.pop("headers", {}) or {})
        headers["Client-ID"] = self.client_id
        headers["Authorization"] = f"Bearer {self.access_token}"

        for attempt in range(2):
            try:
                response = requests.request(method, url, headers=headers, **kwargs)
                logger.debug(
                    "Twitch rate limit (%s %s): %s/%s remaining",
                    method,
                    url,
                    response.headers.get("Ratelimit-Remaining", "?"),
                    response.headers.get("Ratelimit-Limit", "?"),
                )
                response.raise_for_status()
                return response
            except requests.exceptions.HTTPError as e:
                if (
                    e.response is not None
                    and e.response.status_code == 401
                    and attempt == 0
                ):
                    logger.info("Token rejected (401), refreshing and retrying...")
                    self._invalidate_token()
                    self._ensure_access_token()
                    headers["Authorization"] = f"Bearer {self.access_token}"
                    continue
                raise
        # Unreachable: the final attempt always returns or raises above.
        raise requests.exceptions.RetryError(
            f"exhausted retries for {method} {url}"
        )

    def _load_token_cache(self):
        if self._token_loaded:
            return
        self._token_loaded = True
        loaded = self._token_cache.load()
        if loaded is not None:
            self.access_token, self.token_expires_at = loaded

    def _save_token_cache(self):
        with self._token_lock:
            if self.access_token is None or self.token_expires_at is None:
                return
            if not self._token_cache.save(
                self.access_token, self.token_expires_at
            ):
                logger.warning("Failed to save token cache")

    # ── User cache access ────────────────────────────────────

    @property
    def user_cache(self) -> dict[str, dict]:
        """Snapshot of cached user IDs, names and avatar URLs."""
        return self._users.cache

    # ── Avatars ──────────────────────────────────────────────

    def remember_user(self, login: str, info: dict) -> None:
        """Cache metadata for one user, e.g. when they are followed."""
        login = (login or "").strip().lower()
        if not login or not info:
            return
        data = {
            key: info[key]
            for key in ("id", "name", "profile_image_url")
            if info.get(key)
        }
        if data:
            self._users.merge({login: data})

    def download_avatars_background(self, logins, on_done):
        """Download avatars via the shared image cache.

        Calls ``on_done(login, path)`` on the main thread for each
        successful download (or already-cached avatar).
        """
        cache = self.user_cache
        for login in logins:
            url = cache.get(login, {}).get("profile_image_url", "")
            if not url:
                continue
            path = image_cache.path_for(
                url, AVATAR_FETCH_SIZE, AVATAR_FETCH_SIZE
            )
            if path.exists():
                GLib.idle_add(on_done, login, str(path))
                continue

            def _done(result, login=login):
                if result is not None:
                    on_done(login, str(result))

            image_cache.request(
                url, AVATAR_FETCH_SIZE, AVATAR_FETCH_SIZE, _done
            )

    # ── Streams cache access ─────────────────────────────────

    def get_cached_streams(self) -> tuple[dict | None, int]:
        """Return ``(payload, cooldown_remaining)`` from the streams cache."""
        return self._streams.get()

    def invalidate_streams_cache(self) -> None:
        """Delete the streams cache so the next refresh bypasses the cooldown."""
        self._streams.invalidate()

    def remember_live_stream(self, username: str, info: dict) -> None:
        """Persist a known live stream status in the streams cache."""
        self._streams.mark_online(username, info)

    def clear_caches(self) -> None:
        """Clear in-memory and disk-backed API caches."""
        with self._token_lock:
            self.access_token = None
            self.token_expires_at = None
            self._token_loaded = False
            self._token_cache.clear()
        self._users.clear()
        self._streams.invalidate()

    # ── API calls ────────────────────────────────────────────

    def get_streams(self, usernames):
        """Get stream information for multiple users.

        Returns ``(online_logins, offline_logins, streamer_info)``.
        Raises ``requests.RequestException`` on network/API failure.
        """
        with self._fetch_lock:
            usernames = list(usernames)
            if not usernames:
                return [], [], {}
            cached_data, seconds_until_refresh = self._streams.get()
            if cached_data is not None and seconds_until_refresh > 0:
                logger.debug(
                    "Using cached stream data (refresh in %ss)",
                    seconds_until_refresh,
                )
                return StreamsCache.filter_payload(cached_data, usernames)

            start_time = monotonic()
            logger.info("Fetching streams for %s users", len(usernames))

            # Populate profile picture URLs before building rows.
            self.get_users(usernames)

            online_streamers: list[str] = []
            offline_streamers: list[str] = []
            streamer_info: dict[str, dict] = {}
            user_updates: dict[str, dict] = {}
            online_set: set[str] = set()

            try:
                for i in range(0, len(usernames), TWITCH_USERS_BATCH_SIZE):
                    batch = usernames[
                        i : i + TWITCH_USERS_BATCH_SIZE
                    ]
                    if not batch:
                        continue
                    response = self._request_with_auth(
                        "GET",
                        f"{TWITCH_API_BASE}/streams",
                        params=[("user_login", login) for login in batch],
                        timeout=TWITCH_STREAMS_TIMEOUT_SECONDS,
                    )
                    data = response.json()
                    for stream in data.get("data", []):
                        login = stream["user_login"]
                        online_streamers.append(login)
                        online_set.add(login)
                        user_updates[login] = {
                            "id": stream["user_id"],
                            "name": stream["user_name"],
                        }
                        streamer_info[login] = {
                            "game": stream["game_name"],
                            "title": stream["title"],
                            "viewers": stream["viewer_count"],
                            "started_at": stream["started_at"],
                            "thumbnail_url": stream.get("thumbnail_url", ""),
                        }
                    offline_streamers.extend(
                        login for login in batch if login not in online_set
                    )
            except requests.exceptions.RequestException as e:
                logger.error("API request failed: %s", str(e))
                raise

            if user_updates:
                self._users.merge(user_updates)

            logger.info(
                "Completed in %.2fs - %s online, %s offline",
                monotonic() - start_time,
                len(online_streamers),
                len(offline_streamers),
            )

            self._streams.save(
                {
                    "online": streamer_info,
                    "offline": offline_streamers,
                },
                snapshot_usernames=usernames,
            )
            return online_streamers, offline_streamers, streamer_info

    # ── Discovery ────────────────────────────────────────────

    @staticmethod
    def _cursor_from(data: dict) -> str | None:
        pagination = data.get("pagination")
        if not isinstance(pagination, dict):
            return None
        cursor = pagination.get("cursor")
        return cursor or None

    def search_channels(
        self,
        query: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
        live_only: bool = False,
    ) -> tuple[list[dict], str | None]:
        """Search Twitch channels; returns ``(channels, next_cursor)``.

        Results are kept in the Discover cache only; user metadata is
        persisted when a channel is actually followed.
        """
        with self._fetch_lock:
            params = [("query", query), ("first", limit)]
            if live_only:
                params.append(("live_only", "true"))
            if after:
                params.append(("after", after))
            try:
                response = self._request_with_auth(
                    "GET",
                    f"{TWITCH_API_BASE}/search/channels",
                    params=params,
                    timeout=TWITCH_USERS_TIMEOUT_SECONDS,
                )
                data = response.json()
            except requests.exceptions.RequestException as e:
                logger.error("Channel search failed: %s", str(e))
                raise

            channels = []
            for channel in data.get("data", []):
                login = channel.get("broadcaster_login")
                if not login:
                    continue
                channels.append(
                    {
                        "id": channel.get("id", ""),
                        "login": login,
                        "name": channel.get("display_name") or login,
                        "game": channel.get("game_name") or "",
                        "title": channel.get("title") or "",
                        "live": bool(channel.get("is_live")),
                        "started_at": channel.get("started_at"),
                        "profile_image_url": channel.get("thumbnail_url") or "",
                        "language": channel.get("broadcaster_language") or "",
                    }
                )
            return channels, self._cursor_from(data)

    def get_top_games(
        self, limit: int = DISCOVER_FETCH_LIMIT
    ) -> list[dict]:
        """Return the current top Twitch categories."""
        with self._fetch_lock:
            try:
                response = self._request_with_auth(
                    "GET",
                    f"{TWITCH_API_BASE}/games/top",
                    params={"first": limit},
                    timeout=TWITCH_USERS_TIMEOUT_SECONDS,
                )
                data = response.json()
            except requests.exceptions.RequestException as e:
                logger.error("Failed to fetch top games: %s", str(e))
                raise
            games = []
            for game in data.get("data", []):
                game_id = game.get("id")
                if not game_id:
                    continue
                games.append(
                    {
                        "id": game_id,
                        "name": game.get("name") or game_id,
                        "box_art_url": game.get("box_art_url") or "",
                    }
                )
            return games

    def get_streams_by_game(
        self,
        game_id: str,
        limit: int = DISCOVER_PAGE_SIZE,
        after: str | None = None,
        languages=(),
    ) -> tuple[list[dict], str | None]:
        """Fetch live streams for a category; returns ``(streams, cursor)``."""
        with self._fetch_lock:
            params = [("game_id", game_id), ("first", limit)]
            if after:
                params.append(("after", after))
            for language in languages:
                params.append(("language", language))
            try:
                response = self._request_with_auth(
                    "GET",
                    f"{TWITCH_API_BASE}/streams",
                    params=params,
                    timeout=TWITCH_STREAMS_TIMEOUT_SECONDS,
                )
                data = response.json()
            except requests.exceptions.RequestException as e:
                logger.error("Failed to fetch streams for game %s: %s", game_id, e)
                raise

            streams = []
            for stream in data.get("data", []):
                login = stream.get("user_login")
                if not login:
                    continue
                streams.append(
                    {
                        "login": login,
                        "name": stream.get("user_name") or login,
                        "game": stream.get("game_name") or "",
                        "title": stream.get("title") or "",
                        "viewers": stream.get("viewer_count", 0),
                        "started_at": stream.get("started_at"),
                        "thumbnail_url": stream.get("thumbnail_url") or "",
                        "language": stream.get("language") or "",
                        "live": True,
                    }
                )
            return streams, self._cursor_from(data)

    def get_users(self, logins):
        """Fetch user IDs, display names and avatar URLs for *logins*.

        Only requests logins not already cached.  Invalid/nonexistent
        usernames are silently omitted by the API (they stay absent from
        ``user_cache``).  Raises ``requests.RequestException`` on network
        failure.
        """
        with self._fetch_lock:
            cache = self.user_cache
            uncached = [
                login
                for login in logins
                if "profile_image_url" not in cache.get(login, {})
            ]
            if not uncached:
                return

            updates: dict[str, dict] = {}
            try:
                for i in range(0, len(uncached), TWITCH_USERS_BATCH_SIZE):
                    batch = uncached[
                        i : i + TWITCH_USERS_BATCH_SIZE
                    ]
                    response = self._request_with_auth(
                        "GET",
                        f"{TWITCH_API_BASE}/users",
                        params=[("login", login) for login in batch],
                        timeout=TWITCH_USERS_TIMEOUT_SECONDS,
                    )
                    users = response.json().get("data", [])
                    updates.update(
                        {
                            user["login"]: {
                                "id": user["id"],
                                "name": user["display_name"],
                                "profile_image_url": user.get(
                                    "profile_image_url", ""
                                ),
                            }
                            for user in users
                        }
                    )
                    logger.debug(
                        "Fetched user info for %s/%s logins in batch",
                        len(users),
                        len(batch),
                    )
            except requests.exceptions.RequestException as e:
                logger.error("Failed to fetch users batch: %s", str(e))
                raise
            finally:
                if updates:
                    self._users.merge(updates)

    def get_user_vods(self, username, limit=VOD_FETCH_LIMIT):
        """Get recent public VODs for *username*."""
        with self._fetch_lock:
            start_time = monotonic()
            logger.debug("Fetching VODs for %s", username)

            self.get_users([username])
            user_id = self.user_cache.get(username, {}).get("id")
            if not user_id:
                logger.warning("Unknown user: %s", username)
                return []

            try:
                response = self._request_with_auth(
                    "GET",
                    f"{TWITCH_API_BASE}/videos",
                    params={
                        "user_id": user_id,
                        "first": limit,
                        "type": "archive",
                    },
                    timeout=TWITCH_VODS_TIMEOUT_SECONDS,
                )
                vods = response.json().get("data", [])
            except requests.exceptions.RequestException as e:
                logger.error("Failed to fetch VODs: %s", str(e))
                raise

            formatted_vods = []
            filtered = 0
            for vod in vods:
                if vod.get("viewable") != "public":
                    filtered += 1
                    continue
                thumbnail_url = vod.get("thumbnail_url", "")
                if is_placeholder_url(thumbnail_url):
                    thumbnail_url = ""
                formatted_vods.append(
                    {
                        "id": vod["id"],
                        "title": vod["title"],
                        "url": vod["url"],
                        "duration": vod["duration"],
                        "created_at": vod["created_at"],
                        "view_count": vod["view_count"],
                        "thumbnail_url": thumbnail_url,
                    }
                )

            if filtered:
                logger.info(
                    "Filtered %s non-public VODs, %s public for %s in %.2fs",
                    filtered,
                    len(formatted_vods),
                    username,
                    monotonic() - start_time,
                )
            else:
                logger.info(
                    "Found %s VODs for %s in %.2fs",
                    len(formatted_vods),
                    username,
                    monotonic() - start_time,
                )
            return formatted_vods

    def get_user_clips(
        self,
        username,
        limit=CLIP_FETCH_LIMIT,
        started_at=None,
        ended_at=None,
    ):
        """Get public clips for *username*, optionally within a time range."""
        with self._fetch_lock:
            start_time = monotonic()
            logger.debug("Fetching clips for %s", username)

            self.get_users([username])
            user_id = self.user_cache.get(username, {}).get("id")
            if not user_id:
                logger.warning("Unknown user: %s", username)
                return []

            params = {"broadcaster_id": user_id, "first": limit}
            if started_at:
                params["started_at"] = started_at
            if ended_at:
                params["ended_at"] = ended_at

            try:
                response = self._request_with_auth(
                    "GET",
                    f"{TWITCH_API_BASE}/clips",
                    params=params,
                    timeout=TWITCH_CLIPS_TIMEOUT_SECONDS,
                )
                clips = response.json().get("data", [])
            except requests.exceptions.RequestException as e:
                logger.error("Failed to fetch clips: %s", str(e))
                raise

            formatted_clips = [
                {
                    "id": clip["id"],
                    "title": clip.get("title", ""),
                    "url": clip.get("url", ""),
                    "duration": clip.get("duration", 0),
                    "created_at": clip.get("created_at", ""),
                    "view_count": clip.get("view_count", 0),
                    "thumbnail_url": clip.get("thumbnail_url", ""),
                    "creator_name": clip.get("creator_name", ""),
                }
                for clip in clips
                if clip.get("id")
            ]
            formatted_clips.sort(
                key=lambda clip: (
                    clip["view_count"],
                    clip["created_at"],
                ),
                reverse=True,
            )
            logger.info(
                "Found %s clips for %s in %.2fs",
                len(formatted_clips),
                username,
                monotonic() - start_time,
            )
            return formatted_clips
