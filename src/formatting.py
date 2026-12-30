# formatting.py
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

"""Presentation helpers for dates, durations and uptime.

These are pure functions with no dependency on the API client or on GTK
(apart from gettext), so they can be unit-tested directly.
"""

import gettext
import re
from datetime import datetime, timezone

_ = gettext.gettext

_MONTH_ABBREVIATIONS = (
    _("Jan"),
    _("Feb"),
    _("Mar"),
    _("Apr"),
    _("May"),
    _("Jun"),
    _("Jul"),
    _("Aug"),
    _("Sep"),
    _("Oct"),
    _("Nov"),
    _("Dec"),
)


def _month_day(date: datetime) -> str:
    return f"{_MONTH_ABBREVIATIONS[date.month - 1]} {date.day:02d}"


def format_date(date_str: str) -> str:
    """Format an ISO date string to a human-friendly relative time."""
    date = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    delta = now - date

    if delta.total_seconds() < 0:
        return _month_day(date)

    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return _("Just now")
    if minutes < 60:
        return _("{}m ago").format(minutes)

    hours = minutes // 60
    if hours < 24:
        return _("{}h ago").format(hours)

    days = hours // 24
    if days < 7:
        return _("{}d ago").format(days)
    if days < 30:
        weeks = days // 7
        return _("{}w ago").format(weeks)

    return _month_day(date)


def format_duration(duration_str: str) -> str:
    """Convert a Twitch duration string ('1h23m45s') to '1h 23m'."""
    h = re.search(r"(\d+)h", duration_str)
    m = re.search(r"(\d+)m", duration_str)
    parts = []
    if h:
        parts.append(_("{}h").format(h.group(1)))
    if m:
        parts.append(_("{}m").format(m.group(1)))
    if not parts:
        s = re.search(r"(\d+)s", duration_str)
        if s:
            parts.append(_("{}s").format(s.group(1)))
    return " ".join(parts) if parts else duration_str


def format_seconds(seconds: float) -> str:
    """Format a numeric duration (e.g. clip length) compactly."""
    total = max(0, int(round(float(seconds))))
    minutes, secs = divmod(total, 60)
    if minutes:
        if secs:
            return f"{_('{}m').format(minutes)} {_('{}s').format(secs)}"
        return _("{}m").format(minutes)
    return _("{}s").format(secs)



def calculate_uptime(start_time: str) -> str:
    """Calculate stream uptime from an ISO start timestamp."""
    started = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    uptime = now - started
    hours, remainder = divmod(uptime.total_seconds(), 3600)
    minutes, _secs = divmod(remainder, 60)
    return _("{}h {}m").format(int(hours), int(minutes))
