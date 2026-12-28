# irc_client.py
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

"""Twitch IRC chat client (read-only, anonymous)."""

import enum
import gettext
import logging
import random
import re
import socket
import threading
import time

from gi.repository import GLib

from .config import (
    FALLBACK_USER_COLOR,
    IRC_BATCH_MS,
    IRC_BATCH_SIZE,
    IRC_HOST,
    IRC_PORT,
    PING_CHECK_INTERVAL,
    PING_INTERVAL,
    PING_TIMEOUT,
    RECONNECT_BASE_DELAY,
    RECONNECT_JITTER,
    RECONNECT_MAX_ATTEMPTS,
    RECONNECT_MAX_DELAY,
    TWITCH_EMOTE_CDN,
    TWITCH_EMOTE_CDN_STATIC,
)

logger = logging.getLogger(__name__)

_ = gettext.gettext


class ConnectionState(enum.Enum):
    """Public connection states emitted via ``on_state_change``."""

    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"


# Twitch IRC tag block at the start of a line, e.g. "@a=b;c=d :user!..." .
_TAG_RE = re.compile(r"@([^ ]+) ")
# Single-pass tag parser: "key=value;key2=value2" -> dict.
_TAGS_PARSE_RE = re.compile(r"([^;=\s]+)=([^;]*)")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

# Known badge names — only these are rendered from the IRC badges tag.
# Keys are IRC badge IDs; values are the display name used in tooltips.
_BADGE_NAMES = {
    "broadcaster": _("Broadcaster"),
    "moderator": _("Moderator"),
    "vip": _("VIP"),
    "subscriber": _("Subscriber"),
    "founder": _("Founder"),
    "partner": _("Partner"),
    "staff": _("Staff"),
    "admin": _("Admin"),
    "global_mod": _("Global Moderator"),
    "no_audio": _("No Audio"),
    "no_video": _("No Video"),
    "premium": _("Free Subscription Tier"),
}


def _safe_int(value, default=None):
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class TwitchChat:
    """Connects to Twitch IRC and emits messages via a callback.

    Automatically reconnects on connection loss with exponential
    back-off and jitter.  Gives up after ``RECONNECT_MAX_ATTEMPTS``
    consecutive failures and transitions to ``DISCONNECTED``.
    """

    def __init__(
        self,
        channel,
        on_message,
        prefer_static_emotes=False,
        on_state_change=None,
        on_roomstate=None,
    ):
        self._channel = channel.lstrip("#").lower()
        self._on_message = on_message
        self._prefer_static_emotes = prefer_static_emotes
        self._on_state_change = on_state_change
        self._on_roomstate = on_roomstate
        self._sock = None
        self._socket_lock = threading.Lock()
        self._running = False
        self._retry_count = 0
        self._state = ConnectionState.DISCONNECTED
        # Parsed messages are accumulated on the IRC thread and
        # dispatched to the main thread in bulk.
        self._irc_batch: list = []
        self._irc_batch_time = 0.0
        self._wake_event = threading.Event()

    # ── Public API ─────────────────────────────────────────

    @property
    def state(self):
        """Current ``ConnectionState``."""
        return self._state

    def start(self):
        """Begin connecting.  Idempotent."""
        if self._running:
            return
        self._running = True
        self._wake_event.clear()
        self._retry_count = 0
        self._set_state(ConnectionState.CONNECTING)
        threading.Thread(
            target=self._connect, daemon=True, name="twitch-irc"
        ).start()

    def detach(self):
        """Drop all callbacks so no delivery races with teardown."""
        self._on_message = None
        self._on_state_change = None
        self._on_roomstate = None

    def stop(self):
        """Disconnect and stop retrying.  Idempotent.

        Does not fire ``on_state_change``: the caller is tearing down
        the UI and any idle callback would race with widget destruction.

        Does not close the socket synchronously (which could block the
        GTK thread on a dead connection); the daemon thread notices
        ``_running == False`` and cleans up.
        """
        self._running = False
        self._wake_event.set()
        self._state = ConnectionState.DISCONNECTED

    def reconnect(self):
        """Manual reconnect after the client has given up."""
        if self._state != ConnectionState.DISCONNECTED:
            return
        self._running = True
        self._wake_event.clear()
        self._retry_count = 0
        self._set_state(ConnectionState.CONNECTING)
        threading.Thread(
            target=self._connect, daemon=True, name="twitch-irc"
        ).start()

    # ── Internal helpers ───────────────────────────────────

    def _set_state(self, state):
        """Thread-safe state transition; callback fires on the main loop."""
        self._state = state
        if self._on_state_change is not None:
            GLib.idle_add(self._on_state_change, state, self._retry_count)

    def _close_socket(self):
        with self._socket_lock:
            if self._sock is None:
                return
            # SHUT_RD only — unblocks recv() without network I/O.
            try:
                self._sock.shutdown(socket.SHUT_RD)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send_raw(self, command, *args):
        if self._sock:
            msg = f"{command} {' '.join(args)}\r\n"
            self._sock.sendall(msg.encode())

    # ── Connection loop ────────────────────────────────────

    def _connect(self):
        """Reconnection loop — blocks until ``_running`` is cleared."""
        while self._running:
            try:
                self._sock = socket.create_connection((IRC_HOST, IRC_PORT), timeout=10)
                logger.info("IRC socket connected to %s:%s", IRC_HOST, IRC_PORT)
                self._sock.settimeout(PING_CHECK_INTERVAL)
                self._send_raw("PASS", "justinfan12345")
                self._send_raw("NICK", "justinfan12345")
                self._send_raw("CAP REQ", ":twitch.tv/tags")
                self._send_raw("CAP REQ", ":twitch.tv/commands")
                self._send_raw("JOIN", f"#{self._channel}")

                self._retry_count = 0
                self._set_state(ConnectionState.CONNECTED)
                self._irc_batch = []
                self._irc_batch_time = time.monotonic()

                buf = b""
                last_data = time.monotonic()
                ping_sent_at: float | None = None

                while self._running:
                    try:
                        data = self._sock.recv(4096)
                        if not data:
                            self._flush_irc_batch()
                            break
                        last_data = time.monotonic()
                        ping_sent_at = None  # any data counts as a response
                        buf += data
                        while b"\r\n" in buf:
                            raw_line, buf = buf.split(b"\r\n", 1)
                            try:
                                parsed = self._handle_line(
                                    raw_line.decode("utf-8", errors="replace")
                                )
                            except Exception:
                                # One malformed line must never kill chat.
                                logger.exception("Failed to handle IRC line")
                                continue
                            if parsed is not None:
                                kind, payload = parsed
                                if kind == "msg":
                                    self._irc_batch.append(payload)
                                elif (
                                    kind == "roomstate"
                                    and self._on_roomstate is not None
                                ):
                                    GLib.idle_add(self._on_roomstate, payload)
                                now = time.monotonic()
                                if len(self._irc_batch) >= IRC_BATCH_SIZE or (
                                    now - self._irc_batch_time >= IRC_BATCH_MS
                                ):
                                    self._flush_irc_batch()
                    except socket.timeout:
                        now = time.monotonic()
                        idle = now - last_data
                        if ping_sent_at is None:
                            if idle >= PING_INTERVAL:
                                self._send_raw("PING", ":tmi.twitch.tv")
                                ping_sent_at = now
                        elif (now - ping_sent_at) >= PING_INTERVAL:
                            self._flush_irc_batch()
                            break
                        if idle >= PING_TIMEOUT:
                            self._flush_irc_batch()
                            break
                    except OSError:
                        break
            except OSError as e:
                logger.debug("IRC connection error: %s", e)
            finally:
                self._close_socket()

            if not self._running:
                break

            self._retry_count += 1
            if self._retry_count > RECONNECT_MAX_ATTEMPTS:
                logger.warning(
                    "Giving up on IRC for #%s after %d attempts",
                    self._channel,
                    self._retry_count,
                )
                self._set_state(ConnectionState.DISCONNECTED)
                self._running = False
                break

            self._set_state(ConnectionState.RECONNECTING)

            # Exponential back-off with jitter.
            base = RECONNECT_BASE_DELAY * (2 ** (self._retry_count - 1))
            delay = min(base, RECONNECT_MAX_DELAY)
            jitter = delay * RECONNECT_JITTER * (random.random() * 2 - 1)
            delay = max(0.5, delay + jitter)
            self._wake_event.wait(delay)
            if not self._running:
                break

    # ── Line handlers ──────────────────────────────────────

    @staticmethod
    def _empty_msg(text):
        """Return a minimal system-message dict with the given text."""
        return {
            "user": "",
            "text": text,
            "color": FALLBACK_USER_COLOR,
            "emotes": [],
            "badges": [],
            "action": False,
            "first_msg": False,
            "mod": False,
            "vip": False,
            "partner": False,
            "broadcaster": False,
            "system": True,
        }

    @staticmethod
    def _parse_tags(tags_str: str) -> dict[str, str]:
        """Parse an IRC tags string into a dict; ``\\s`` becomes a space."""
        result: dict[str, str] = {}
        for match in _TAGS_PARSE_RE.finditer(tags_str):
            result[match.group(1)] = match.group(2).replace("\\s", " ")
        return result

    @classmethod
    def _tags_from_line_prefix(cls, prefix: str) -> dict[str, str]:
        """Return the parsed tags from the ``@...`` prefix (or {})."""
        match = _TAG_RE.match(prefix)
        if not match:
            return {}
        return cls._parse_tags(match.group(1))

    def _parse_clearchat(self, line):
        """Parse a CLEARCHAT line (timeout / ban), or return None."""
        parts = line.split("CLEARCHAT #", 1)
        if len(parts) != 2:
            return None
        tags = self._tags_from_line_prefix(parts[0])
        body = parts[1]
        if " :" not in body:
            return None
        _channel, target = body.split(" :", 1)
        target = target.strip()

        ban_duration = _safe_int(tags.get("ban-duration"))
        if ban_duration is not None:
            minutes = ban_duration // 60
            if minutes == 1:
                text = _("{target} was timed out (1 minute)").format(target=target)
            else:
                text = _("{target} was timed out ({minutes} minutes)").format(
                    target=target, minutes=minutes
                )
        else:
            text = _("{target} was banned").format(target=target)
        return self._empty_msg(text)

    @staticmethod
    def _tier_label(plan_id):
        """Convert a sub-plan ID to a human-readable label."""
        if not plan_id:
            return "?"
        if plan_id == "Prime":
            return "Prime"
        if plan_id in ("1000", "2000", "3000"):
            return _("Tier {}").format(plan_id[0])
        return _("Tier {}").format("1")

    def _build_sub_msg(self, tags: dict, is_resub: bool):
        """Build a subscription message from parsed USERNOTICE tags."""
        name = tags.get("display-name") or _("Someone")
        tier = self._tier_label(tags.get("msg-param-sub-plan"))

        if not is_resub:
            return self._empty_msg(
                _("{name} subscribed with {tier}!").format(name=name, tier=tier)
            )

        months = tags.get("msg-param-cumulative-months")
        streak = tags.get("msg-param-streak-months")
        share = tags.get("msg-param-should-share-streak")

        base = _("{name} subscribed for {months} months").format(
            name=name, months=months or "?"
        )
        if share == "1" and streak and streak != "0" and streak != months:
            base += _(" ({streak} streak)").format(streak=streak)
        return self._empty_msg(_("{base} with {tier}!").format(base=base, tier=tier))

    def _build_subgift_msg(self, tags: dict, is_anon: bool):
        """Build a gift-sub message from parsed USERNOTICE tags."""
        recipient = (
            tags.get("msg-param-recipient-display-name") or _("Someone")
        )
        tier = self._tier_label(tags.get("msg-param-sub-plan"))

        if is_anon:
            return self._empty_msg(
                _("Anonymous gifted {tier} to {recipient}!").format(
                    tier=tier, recipient=recipient
                )
            )
        gifter = tags.get("display-name") or _("Someone")
        return self._empty_msg(
            _("{gifter} gifted {tier} to {recipient}!").format(
                gifter=gifter, tier=tier, recipient=recipient
            )
        )

    def _parse_usernotice(self, line):
        """Parse a USERNOTICE line (sub / raid / …), or return None."""
        parts = line.split("USERNOTICE #", 1)
        if len(parts) != 2:
            return None
        tags = self._tags_from_line_prefix(parts[0])
        msg_id = tags.get("msg-id")
        if not msg_id:
            return None

        if msg_id in ("sub", "resub"):
            return self._build_sub_msg(tags, msg_id == "resub")
        if msg_id in ("subgift", "anonsubgift"):
            return self._build_subgift_msg(tags, msg_id == "anonsubgift")
        if msg_id == "raid":
            raw_viewers = tags.get("msg-param-viewerCount")
            viewers = _safe_int(raw_viewers)
            if viewers is not None and viewers < 10:
                return None
            name = tags.get("msg-param-displayName") or _("Someone")
            return self._empty_msg(
                _("{name} is raiding with {count} viewers!").format(
                    name=name, count=raw_viewers or "?"
                )
            )
        if msg_id in ("bitsbadgetier", "viewermilestone"):
            return None
        if msg_id == "announcement":
            body = parts[1].split(" :", 1)[1] if " :" in parts[1] else ""
            name = tags.get("display-name") or _("Someone")
            return self._empty_msg(_("📢 {name}: {body}").format(name=name, body=body))
        sys_msg = tags.get("system-msg")
        if sys_msg:
            return self._empty_msg(sys_msg)
        return None

    def _parse_roomstate(self, line):
        """Parse a ROOMSTATE line into a dict of mode -> int values."""
        parts = line.split("ROOMSTATE #", 1)
        if len(parts) != 2:
            return None
        tags = self._tags_from_line_prefix(parts[0])
        state = {}
        for key in ("emote-only", "followers-only", "r9k", "slow", "subs-only"):
            value = _safe_int(tags.get(key))
            if value is not None:
                state[key] = value
        return state if state else None

    def _handle_line(self, line):
        """Parse one IRC line, returning (kind, data) or None."""
        if line.startswith("PING"):
            self._send_raw("PONG", line[5:])
            return None

        msg = self._parse_privmsg(line)
        if msg:
            return ("msg", msg)
        msg = self._parse_clearchat(line)
        if msg:
            return ("msg", msg)
        msg = self._parse_usernotice(line)
        if msg:
            return ("msg", msg)
        state = self._parse_roomstate(line)
        if state:
            return ("roomstate", state)
        return None

    def _flush_irc_batch(self):
        """Dispatch the accumulated IRC batch to the main thread."""
        if not self._irc_batch or self._on_message is None:
            self._irc_batch = []
            return
        batch = self._irc_batch
        self._irc_batch = []
        self._irc_batch_time = time.monotonic()
        GLib.idle_add(self._dispatch_batch, batch)

    def _dispatch_batch(self, batch):
        """Deliver a batch of messages on the main thread."""
        callback = self._on_message
        if callback is None:
            return GLib.SOURCE_REMOVE
        for msg in batch:
            callback(msg)
        return GLib.SOURCE_REMOVE

    def _parse_privmsg(self, line):
        """Parse a PRIVMSG line into a dict, or return None."""
        parts = line.split("PRIVMSG #", 1)
        if len(parts) != 2:
            return None
        prefix, body = parts
        if " :" not in body:
            return None
        _channel, raw_text = body.split(" :", 1)
        tags = self._tags_from_line_prefix(prefix)

        color = tags.get("color", "")
        if not _HEX_COLOR_RE.match(color):
            color = FALLBACK_USER_COLOR

        display_name = tags.get("display-name") or None
        if not display_name:
            # Fallback: extract the login from ":user!user@host".
            head = line.split("!", 1)[0]
            display_name = head.rsplit(":", 1)[-1].strip() or "unknown"

        emotes_tag = tags.get("emotes", "")
        emotes = (
            _parse_emotes(emotes_tag, raw_text, self._prefer_static_emotes)
            if emotes_tag
            else []
        )
        badges_tag = tags.get("badges", "")
        badges = _parse_badges(badges_tag, tags.get("badge-info")) if badges_tag else []
        first_msg = tags.get("first-msg") == "1"

        # Detect and strip CTCP ACTION (/me); emote offsets are relative
        # to the original text, so adjust them afterwards.
        action = False
        text = raw_text
        if text.startswith("\x01ACTION ") and text.endswith("\x01"):
            action = True
            offset = len("\x01ACTION ")
            text = text[offset:-1]
            for em in emotes:
                em["positions"] = [
                    (s - offset, e - offset) for s, e in em["positions"]
                ]

        # Strip surrounding whitespace, keeping emote offsets aligned.
        stripped = text.strip()
        lead = len(text) - len(text.lstrip())
        if lead:
            adjusted = []
            for em in emotes:
                positions = []
                for start, end in em["positions"]:
                    start -= lead
                    end -= lead
                    if end < 0 or start >= len(stripped):
                        continue
                    positions.append((max(0, start), min(len(stripped) - 1, end)))
                if positions:
                    em["positions"] = positions
                    adjusted.append(em)
            emotes = adjusted

        def _has_badge(badge_id: str) -> bool:
            return any(b[1] == badge_id for b in badges)

        return {
            "user": display_name,
            "text": stripped,
            "color": color,
            "emotes": emotes,
            "badges": badges,
            "action": action,
            "first_msg": first_msg,
            "mod": _has_badge("moderator"),
            "vip": _has_badge("vip"),
            "partner": _has_badge("partner"),
            "broadcaster": _has_badge("broadcaster"),
        }


def _parse_badges(tag_value, badge_info_value=None):
    """Parse the badges tag into a list of [display_name, badge_id, tenure]."""
    sub_tenure = None
    if badge_info_value:
        for info in badge_info_value.split(","):
            info = info.strip()
            if info.startswith("subscriber/"):
                sub_tenure = _safe_int(info.split("/", 1)[1])
                break

    result = []
    for badge in tag_value.split(","):
        badge = badge.strip()
        if "/" not in badge:
            continue
        name, version = badge.split("/", 1)
        if name == "predictions":
            # Version is colour + tier, e.g. "blue-1", "pink-2".
            result.append([_("Prediction"), f"{name}-{version}", None])
            continue
        display = _BADGE_NAMES.get(name)
        if display:
            tenure = sub_tenure if name == "subscriber" else None
            result.append([display, name, tenure])
    return result


def _parse_emotes(tag_value, text, prefer_static=False):
    """Parse the emotes tag into a list of {source, name, url, positions}."""
    cdn = TWITCH_EMOTE_CDN_STATIC if prefer_static else TWITCH_EMOTE_CDN
    result = []
    for emote in tag_value.split("/"):
        if ":" not in emote:
            continue
        emote_id, positions_str = emote.split(":", 1)
        positions = []
        name = None
        for pos in positions_str.split(","):
            if "-" not in pos:
                continue
            start_s, end_s = pos.split("-", 1)
            start = _safe_int(start_s)
            end = _safe_int(end_s)
            if start is None or end is None:
                continue
            positions.append((start, end))
            if name is None and 0 <= start <= end < len(text):
                name = text[start : end + 1]
        if positions:
            result.append(
                {
                    "source": "Twitch",
                    "name": name or emote_id,
                    "url": cdn.format(id=emote_id),
                    "positions": positions,
                }
            )
    return result
