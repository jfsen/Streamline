# notifications.py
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

"""Per-streamer live-notification preference helpers."""

from __future__ import annotations

from gi.repository import GLib


def should_notify(settings, login: str) -> bool:
    """Return whether *login* should currently trigger a live notification."""
    lower = login.lower()
    if settings.get_boolean("live-notifications"):
        muted = {s.lower() for s in settings.get_strv("muted-streamers")}
        return lower not in muted
    notify = {s.lower() for s in settings.get_strv("notify-streamers")}
    return lower in notify


def filter_notifiable(settings, logins: list[str]) -> list[str]:
    """Filter *logins* to those whose notifications are currently enabled."""
    if not settings.get_boolean("auto-refresh"):
        return []
    if settings.get_boolean("live-notifications"):
        muted = {s.lower() for s in settings.get_strv("muted-streamers")}
        return [s for s in logins if s.lower() not in muted]
    notify = {s.lower() for s in settings.get_strv("notify-streamers")}
    return [s for s in logins if s.lower() in notify]


def toggle_notification(settings, login: str) -> bool:
    """Toggle the effective notification state for *login*.

    Returns the new effective state.  Overrides for the current global
    setting are stored separately, so changing the global setting never
    reinterprets an existing override.
    """
    lower = login.lower()
    global_on = settings.get_boolean("live-notifications")
    target = not should_notify(settings, login)

    muted = [
        s for s in settings.get_strv("muted-streamers") if s.lower() != lower
    ]
    notify = [
        s for s in settings.get_strv("notify-streamers") if s.lower() != lower
    ]

    if target:
        if not global_on:
            notify.append(lower)
    else:
        if global_on:
            muted.append(lower)

    settings.set_value(
        "muted-streamers", GLib.Variant("as", sorted(set(muted)))
    )
    settings.set_value(
        "notify-streamers", GLib.Variant("as", sorted(set(notify)))
    )
    return target
