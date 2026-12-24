# streamers.py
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

"""Followed-streamer operations.

GSettings (key ``streamers``) is the single source of truth for the
follow list.  This module owns parsing input, validating names against
the Twitch API, and committing follow/unfollow changes (including keeping
the streams cache in sync).

``validate()`` performs network I/O and is safe to call from a worker
thread.  ``commit_follow()`` / ``unfollow()`` touch GSettings and are
expected to run on the main thread in the GUI.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from gi.repository import GLib

from .twitch_cache import update_streams_cache

logger = logging.getLogger(__name__)


@dataclass
class FollowOutcome:
    """Result of a follow request."""

    added: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    api_failed: bool = False


def parse_usernames(text: str) -> list[str]:
    """Split comma/newline separated input into unique lowercased logins."""
    names: list[str] = []
    seen: set[str] = set()
    for part in text.replace("\n", ",").split(","):
        name = part.strip().lower()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


class StreamerService:
    """Follow/unfollow operations backed by GSettings."""

    def __init__(self, settings, api=None):
        self.settings = settings
        self.api = api

    # ── Read ──────────────────────────────────────────────────

    def streamers(self) -> list[str]:
        """Return the current followed streamers (authoritative copy)."""
        return list(self.settings.get_strv("streamers"))

    def partition(self, names: list[str]) -> tuple[list[str], list[str]]:
        """Split *names* into (not-yet-followed, already-followed)."""
        existing = {s.lower(): s for s in self.streamers()}
        new: list[str] = []
        already: list[str] = []
        seen: set[str] = set()
        for raw in names:
            name = raw.strip().lower()
            if not name or name in seen:
                continue
            seen.add(name)
            if name in existing:
                already.append(existing[name])
            else:
                new.append(name)
        return new, already

    # ── Validation (blocking, worker-thread safe) ─────────────

    def validate(self, names: list[str]) -> tuple[list[str], list[str], bool]:
        """Validate *names* with the Twitch API.

        Returns ``(valid, invalid, api_failed)``.  When no API is
        configured (no credentials), names are accepted without
        validation, matching the historical GUI behaviour.
        """
        if not names:
            return [], [], False
        if self.api is None:
            return list(names), [], False
        try:
            self.api.get_users(names)
        except Exception as exc:  # network or API failure
            logger.warning("Could not validate streamer names: %s", exc)
            return [], list(names), True
        cache = self.api.user_cache
        valid = [n for n in names if n in cache]
        invalid = [n for n in names if n not in cache]
        return valid, invalid, False

    # ── Commit (main thread) ──────────────────────────────────

    def commit_follow(self, names: list[str]) -> list[str]:
        """Add *names* to the follow list; return the ones actually added."""
        current = self.streamers()
        existing = {s.lower() for s in current}
        added: list[str] = []
        for raw in names:
            name = raw.strip().lower()
            if not name or name in existing:
                continue
            current.append(name)
            added.append(name)
            existing.add(name)
        if added:
            self.settings.set_value("streamers", GLib.Variant("as", current))
            for name in added:
                update_streams_cache(name, add=True)
        return added

    def unfollow(self, names: list[str]) -> tuple[list[str], list[str]]:
        """Remove *names* from the follow list.

        Returns ``(removed, not_followed)``.
        """
        wanted = {n.strip().lower() for n in names if n.strip()}
        current = self.streamers()
        removed = [s for s in current if s.lower() in wanted]
        followed_lower = {s.lower() for s in current}
        not_followed = sorted(
            {
                n.strip().lower()
                for n in names
                if n.strip() and n.strip().lower() not in followed_lower
            }
        )
        if removed:
            remaining = [s for s in current if s.lower() not in wanted]
            self.settings.set_value("streamers", GLib.Variant("as", remaining))
            for name in removed:
                update_streams_cache(name, add=False)
        return removed, not_followed

    def follow(self, names: list[str]) -> FollowOutcome:
        """Synchronously validate and follow *names*.

        Used by the CLI.  GUI code should call ``partition``/``validate``
        in a worker and ``commit_follow`` on the main thread instead.
        """
        new, already = self.partition(names)
        valid, invalid, api_failed = self.validate(new)
        if api_failed:
            return FollowOutcome(already=already, invalid=invalid, api_failed=True)
        added = self.commit_follow(valid)
        return FollowOutcome(added=added, already=already, invalid=invalid)
