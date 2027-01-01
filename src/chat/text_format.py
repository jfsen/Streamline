# text_format.py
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

"""Pure helpers for chat message text and colour formatting."""

from __future__ import annotations


def build_segments(text: str, emotes: list[dict]) -> list[dict]:
    """Interleave plain-text and emote segments.

    Returns a list of dicts::

        {"type": "text", "content": "…"}
        {"type": "emote", "url": "https://…", "name": "Kappa", "source": "Twitch"}
    """
    if not emotes:
        return [{"type": "text", "content": text}]

    raw_positions: list[tuple[int, int, str, str, str]] = []
    for em in emotes:
        for start, end in em["positions"]:
            raw_positions.append(
                (start, end, em["url"], em.get("name", ""), em.get("source", ""))
            )
    raw_positions.sort(key=lambda x: x[0])

    segments: list[dict] = []
    cursor = 0
    for start, end, url, name, source in raw_positions:
        if start < cursor:
            continue
        if start > cursor:
            segments.append({"type": "text", "content": text[cursor:start]})
        segments.append(
            {
                "type": "emote",
                "url": url,
                "name": name or "Emote",
                "source": source or "?",
            }
        )
        cursor = end + 1

    if cursor < len(text):
        segments.append({"type": "text", "content": text[cursor:]})

    return segments


def _parse_hex(color: str) -> tuple[float, float, float] | None:
    clean = color.lstrip("#")
    if len(clean) != 6:
        return None
    try:
        red, green, blue = (
            int(clean[i : i + 2], 16) / 255.0 for i in (0, 2, 4)
        )
    except ValueError:
        return None
    return (red, green, blue)


def clamp_color(color: str, dark: bool) -> str:
    """Clamp a username colour so it remains legible on the theme background.

    Scales the channel values directly toward white (dark theme) or black
    (light theme) when the approximate HSL lightness is out of range.
    Returns a ``#rrggbb`` string; invalid input is returned unchanged.
    """
    rgb = _parse_hex(color)
    if rgb is None:
        return color
    r, g, b = rgb

    max_c = max(r, g, b)
    min_c = min(r, g, b)
    lightness = (max_c + min_c) / 2.0

    if dark and lightness < 0.78:
        t = (0.78 - lightness) / (1.0 - lightness) if lightness < 1.0 else 0.0
        r += (1.0 - r) * t
        g += (1.0 - g) * t
        b += (1.0 - b) * t
    elif not dark and lightness > 0.28:
        t = 0.28 / lightness if lightness > 0.0 else 0.0
        r *= t
        g *= t
        b *= t

    r = max(0.0, min(1.0, r))
    g = max(0.0, min(1.0, g))
    b = max(0.0, min(1.0, b))
    return f"#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}"
