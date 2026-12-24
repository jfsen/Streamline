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

"""Centralised tunables and options for the chat module."""

from __future__ import annotations

from dataclasses import dataclass

# ── Styling ────────────────────────────────────────────────
# Typography, banner and colour palettes.  Consumers: page.py,
# message_view.py, roomstate.py.

CHAT_STYLE = {
    # typography
    "user_weight": "700",
    # "more messages" / reconnect banner
    "banner_font": "bold 14px Inter, sans-serif",
    "banner_padding": "8px 12px",
    # message card (GTK-only)
    "card_radius": 8,  # px — corner rounding
    "card_margin": "3px 6px",  # spacing between cards
    "card_padding": "5px 10px",  # internal padding
    # identity (badges + username)
    "badge_spacing": 2,  # px between adjacent badges and badges / name
    "badge_size": 18,  # px square
    "dark": {
        "text_color": "#dedede",
        "banner_bg": "rgba(0,0,0,0.60)",
        "banner_fg": "#C7C7C7",
        "first_msg_bg": "rgba(30,90,200,0.25)",
        "first_msg_alt_bg": "rgba(30,90,200,0.20)",
        "mod_bg": "rgba(30,180,80,0.25)",
        "mod_alt_bg": "rgba(30,180,80,0.20)",
        "vip_bg": "rgba(255,100,168,0.25)",
        "vip_alt_bg": "rgba(255,100,168,0.20)",
        "partner_bg": "rgba(140,40,200,0.25)",
        "partner_alt_bg": "rgba(140,40,200,0.20)",
        "broadcaster_bg": "rgba(200,40,40,0.30)",
        "broadcaster_alt_bg": "rgba(200,40,40,0.25)",
        "card_bg": "rgba(255,255,255,0.06)",
        "alt_row": "rgba(255,255,255,0.02)",
    },
    "light": {
        "text_color": "#2e2e2e",
        "banner_bg": "rgba(255,255,255,0.70)",
        "banner_fg": "#121212",
        "first_msg_bg": "rgba(30,90,200,0.20)",
        "first_msg_alt_bg": "rgba(30,90,200,0.15)",
        "mod_bg": "rgba(30,180,80,0.20)",
        "mod_alt_bg": "rgba(30,180,80,0.15)",
        "vip_bg": "rgba(255,100,168,0.20)",
        "vip_alt_bg": "rgba(255,100,168,0.15)",
        "partner_bg": "rgba(140,40,200,0.20)",
        "partner_alt_bg": "rgba(140,40,200,0.15)",
        "broadcaster_bg": "rgba(200,40,40,0.25)",
        "broadcaster_alt_bg": "rgba(200,40,40,0.20)",
        "card_bg": "rgba(0,0,0,0.04)",
        "alt_row": "rgba(0,0,0,0.02)",
    },
}

# Fallback username colour when the IRC tags don't include a colour.
FALLBACK_USER_COLOR = "#9147ff"  # Twitch purple

# ── Behaviour ───────────────────────────────────────────────

MAX_MESSAGES = 500  # messages kept before culling oldest
CULL_CHUNK = 50  # oldest messages removed per cull pass
BUILD_CHUNK = 5  # cards built per idle iteration
REBUILD_CHUNK = 20  # cards restyled per idle iteration on theme change
FLUSH_MS = 250  # incoming message batch window
ANIM_TICK_MS = 40  # animated emote frame tick (25 fps)
EMOTE_SIZE = 28  # px square for inline emotes
SCROLL_RETRY_MS = 16  # scroll-to-bottom retry interval (one frame)
SCROLL_MAX_RETRIES = 3  # retries before giving up on a scroll target
SCROLL_BOTTOM_DELAY_MS = 16  # delay before scrolling after appending cards
OVERLAY_MAX_MESSAGES = 150  # message limit for floating overlay chats

# ── Emote caches ───────────────────────────────────────────
# Per-service, per-scope cache lifetimes in seconds.
EMOTE_CACHE_TTL = {
    "bttv": {"global": 86400, "channel": 3600},
    "7tv": {"global": 86400, "channel": 3600},
    "ffz": {"global": 86400, "channel": 3600},
}
EMOTE_DOWNLOAD_TIMEOUT = 15
EMOTE_API_TIMEOUT = 10
MAX_EMOTE_TEXTURES = 200  # individual Gdk.Texture objects (frames count separately)

# ── IRC ─────────────────────────────────────────────────────

IRC_HOST = "irc.chat.twitch.tv"
IRC_PORT = 6667
IRC_BATCH_SIZE = 20  # parsed lines per dispatched batch
IRC_BATCH_MS = 0.1  # batch dispatch interval

# Reconnection: exponential back-off with jitter, giving up after
# RECONNECT_MAX_ATTEMPTS consecutive failures.
RECONNECT_BASE_DELAY = 1.0
RECONNECT_MAX_DELAY = 60.0
RECONNECT_JITTER = 0.2  # ±20 %
RECONNECT_MAX_ATTEMPTS = 10

# Keepalive: send a proactive PING after PING_INTERVAL seconds of
# silence; treat the connection as dead if a PING gets no response
# within another PING_INTERVAL.  PING_TIMEOUT is the absolute maximum
# silence tolerated.  PING_CHECK_INTERVAL is the socket read timeout.
PING_CHECK_INTERVAL = 10
PING_INTERVAL = 15
PING_TIMEOUT = 180

# ── Emote CDNs ──────────────────────────────────────────────

TWITCH_EMOTE_CDN = "https://static-cdn.jtvnw.net/emoticons/v2/{id}/default/dark/1.0"
TWITCH_EMOTE_CDN_STATIC = (
    "https://static-cdn.jtvnw.net/emoticons/v2/{id}/static/light/1.0"
)

# ── Third-party emote API endpoints ─────────────────────────

_BTTV_GLOBAL = "https://api.betterttv.net/3/cached/emotes/global"
_BTTV_CHANNEL = "https://api.betterttv.net/3/cached/users/twitch/{user_id}"
_SEVENTV_GLOBAL = "https://7tv.io/v3/emote-sets/global"
_SEVENTV_CHANNEL = "https://7tv.io/v3/users/twitch/{user_id}"
_FFZ_GLOBAL = "https://api.frankerfacez.com/v1/set/global"
_FFZ_CHANNEL = "https://api.frankerfacez.com/v1/room/id/{user_id}"


@dataclass
class ChatOptions:
    """Per-chat display preferences (read from GSettings by the window)."""

    alternating_bg: bool = False
    disable_emote_animations: bool = False
    theme: str = "system"
    highlight_first_msg: bool = True
    highlight_mod: bool = False
    highlight_vip: bool = False
    highlight_partner: bool = False
    highlight_broadcaster: bool = True
