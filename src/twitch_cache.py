# twitch_cache.py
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

"""Disk caches for Twitch data: OAuth token, user metadata and streams.

All files are written atomically via ``cache.JsonFile``.  ``UserCache``
is copy-on-write so GUI-thread readers always see a consistent snapshot.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

from . import paths
from .cache import CACHE_SCHEMA_VERSION, JsonFile
from .config import STREAMS_CACHE_COOLDOWN_SECONDS

logger = logging.getLogger(__name__)


class TokenCache:
    """Cached OAuth app access token with expiry."""

    def __init__(self, path=None):
        self._file = JsonFile(path if path is not None else paths.token_cache_path())

    def load(self) -> tuple[str, datetime] | None:
        """Return ``(access_token, expires_at)`` if cached and valid."""
        data = self._file.read()
        if not isinstance(data, dict):
            return None
        schema = data.get("schema")
        if schema is not None and schema != CACHE_SCHEMA_VERSION:
            return None
        try:
            expires_at = datetime.fromisoformat(data["expires_at"])
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) < expires_at:
                logger.debug("Loaded valid token from cache")
                return data["access_token"], expires_at
        except (KeyError, TypeError, ValueError) as exc:
            logger.debug("Corrupt token cache: %s", exc)
        return None

    def save(self, access_token: str, expires_at: datetime) -> bool:
        return self._file.write(
            {
                "schema": CACHE_SCHEMA_VERSION,
                "access_token": access_token,
                "expires_at": expires_at.isoformat(),
            }
        )

    def clear(self) -> None:
        self._file.delete()


class UserCache:
    """Copy-on-write cache of user IDs, display names and avatar URLs."""

    def __init__(self, path=None):
        self._file = JsonFile(path if path is not None else paths.users_cache_path())
        self._cache: dict[str, dict] = {}
        self._loaded = False
        self._lock = threading.RLock()

    @property
    def cache(self) -> dict[str, dict]:
        if not self._loaded:
            with self._lock:
                if not self._loaded:
                    self._cache = self._load()
                    self._loaded = True
        return self._cache

    def _load(self) -> dict[str, dict]:
        data = self._file.read()
        if not isinstance(data, dict):
            return {}
        schema = data.get("schema")
        if schema is not None and schema != CACHE_SCHEMA_VERSION:
            return {}
        if isinstance(data.get("users"), dict):
            users = data["users"]
            return {
                login: info
                for login, info in users.items()
                if isinstance(info, dict)
            }
        # Migrate old {"ids": {...}, "names": {...}} format.
        if "ids" in data and "names" in data:
            logger.info("Migrating old user cache format")
            migrated = {}
            for login, user_id in data["ids"].items():
                migrated[login] = {
                    "id": user_id,
                    "name": data["names"].get(login, login),
                }
            return migrated
        return {
            login: info
            for login, info in data.items()
            if isinstance(info, dict)
        }

    def merge(self, updates: dict[str, dict]) -> None:
        """Merge *updates* into the cache (copy-on-write) and persist."""
        if not updates:
            return
        with self._lock:
            current = dict(self.cache)
            for login, info in updates.items():
                merged = dict(current.get(login, {}))
                merged.update(info)
                current[login] = merged
            self._cache = current
            self._loaded = True
            if not self._file.write(
                {"schema": CACHE_SCHEMA_VERSION, "users": current}
            ):
                logger.warning("Failed to save user cache")

    def clear(self) -> None:
        with self._lock:
            self._cache = {}
            self._loaded = True
            self._file.delete()


class StreamsCache:
    """Cached last stream refresh plus follow/unfollow maintenance."""

    def __init__(self, path=None):
        self._file = JsonFile(
            path if path is not None else paths.streams_cache_path()
        )

    def get(self) -> tuple[dict | None, int]:
        """Return ``(payload, cooldown_remaining)``.

        ``payload`` is returned when available regardless of expiry.
        ``cooldown_remaining`` <= 0 means a refresh is allowed now.
        """
        data = self._file.read()
        if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
            return None, 0
        schema = data.get("schema")
        if schema is not None and schema != CACHE_SCHEMA_VERSION:
            return None, 0
        try:
            cache_time = datetime.fromisoformat(data["timestamp"])
            if cache_time.tzinfo is None:
                cache_time = cache_time.replace(tzinfo=timezone.utc)
            payload = data["data"]
            if not isinstance(payload.get("online"), dict) or not isinstance(
                payload.get("offline"), list
            ):
                return None, 0
            seconds = STREAMS_CACHE_COOLDOWN_SECONDS - (
                datetime.now(timezone.utc) - cache_time
            ).total_seconds()
            return payload, int(seconds)
        except (KeyError, TypeError, ValueError) as exc:
            logger.debug("Corrupt streams cache: %s", exc)
            return None, 0

    def save(
        self, payload: dict, snapshot_usernames: list[str] | None = None
    ) -> None:
        """Save stream data with a fresh timestamp.

        When *snapshot_usernames* is given, entries for streamers added to
        the cache while the fetch was in flight (absent from the snapshot)
        are preserved.
        """
        timestamp = datetime.now(timezone.utc).isoformat()

        def _build(existing):
            online = dict(payload["online"])
            offline = list(payload["offline"])
            if snapshot_usernames is not None and isinstance(existing, dict):
                old_data = existing.get("data")
                if isinstance(old_data, dict):
                    snapshot = {u.lower() for u in snapshot_usernames}
                    old_online = old_data.get("online")
                    if isinstance(old_online, dict):
                        for login, info in old_online.items():
                            if login.lower() not in snapshot and login not in online:
                                online[login] = info
                    old_offline = old_data.get("offline")
                    if isinstance(old_offline, list):
                        for login in old_offline:
                            if (
                                isinstance(login, str)
                                and login.lower() not in snapshot
                                and login not in online
                                and login not in offline
                            ):
                                offline.append(login)
            return {
                "schema": CACHE_SCHEMA_VERSION,
                "timestamp": timestamp,
                "data": {"online": online, "offline": offline},
            }

        if snapshot_usernames is None:
            ok = self._file.write(
                {
                    "schema": CACHE_SCHEMA_VERSION,
                    "timestamp": timestamp,
                    "data": payload,
                }
            )
        else:
            ok = self._file.update(_build) is not None
        if not ok:
            logger.warning("Failed to save streams cache")

    def invalidate(self) -> None:
        self._file.delete()

    def mark_online(self, username: str, info: dict) -> None:
        """Record *username* as live in the cached payload, if it exists."""

        def _mutate(data):
            if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
                return None
            payload = data["data"]
            offline = payload.get("offline")
            online = payload.get("online")
            if not isinstance(offline, list) or not isinstance(online, dict):
                return None
            lower = username.lower()
            payload["offline"] = [
                s for s in offline if not (isinstance(s, str) and s.lower() == lower)
            ]
            for existing in list(online):
                if existing.lower() == lower and existing != username:
                    del online[existing]
            online[username] = dict(info)
            data["schema"] = CACHE_SCHEMA_VERSION
            return data

        self._file.update(_mutate)

    def update_member(self, username: str, add: bool = True) -> None:
        """Add/remove *username* in the cached lists without touching the timestamp."""

        def _mutate(data):
            if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
                return None
            payload = data["data"]
            offline = payload.get("offline")
            online = payload.get("online")
            if not isinstance(offline, list) or not isinstance(online, dict):
                return None
            if add:
                if username not in offline and username not in online:
                    offline.append(username)
                    offline.sort(key=str.lower)
                    data["schema"] = CACHE_SCHEMA_VERSION
                    return data
                return None
            changed = False
            if username in online:
                del online[username]
                changed = True
            if username in offline:
                payload["offline"] = [s for s in offline if s != username]
                changed = True
            if changed:
                data["schema"] = CACHE_SCHEMA_VERSION
            return data if changed else None

        self._file.update(_mutate)

    @staticmethod
    def filter_payload(
        payload: dict, usernames: list[str]
    ) -> tuple[list[str], list[str], dict]:
        """Restrict a cached payload to the current follow list."""
        wanted = {u.lower() for u in usernames}
        online = {
            login: info
            for login, info in payload["online"].items()
            if login.lower() in wanted
        }
        known = {login.lower() for login in online}
        offline = []
        for login in payload["offline"]:
            low = login.lower()
            if low in wanted and low not in known:
                offline.append(login)
                known.add(low)
        for login in usernames:
            if login.lower() not in known:
                offline.append(login)
                known.add(login.lower())
        return list(online.keys()), offline, online


def update_streams_cache(username: str, add: bool = True) -> None:
    """Add or remove *username* in the cached stream lists."""
    StreamsCache().update_member(username, add)
