# page.py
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

"""Chat page using native GTK widgets."""

from __future__ import annotations

import gettext
import logging
import threading
import weakref

from gi.repository import Adw, GLib, Gtk

from .animator import EmoteAnimator
from .config import ChatOptions, MAX_MESSAGES
from .emote_cache import EMOTE_CACHE
from .irc_client import ConnectionState, TwitchChat
from .message_list import MessageList
from .message_view import MessageCardBuilder
from .roomstate import RoomStateView
from .scroller import ChatScroller
from .text_format import build_segments
from .third_party_emotes import ThirdPartyEmotes
from .widget_utils import gc_collect_idle, teardown_subtree

_ = gettext.gettext
logger = logging.getLogger(__name__)


class ChatPage(Adw.NavigationPage):
    """A read-only Twitch chat page rendered with native GTK widgets."""

    def __init__(
        self,
        parent,
        streamer,
        display_name=None,
        options: ChatOptions | None = None,
        twitch=None,
        enable_detach=False,
        overlay=False,
        hide_toolbar=False,
        max_messages=MAX_MESSAGES,
    ):
        super().__init__(title=_("Chat: {}").format(display_name or streamer))

        self.parent = weakref.proxy(parent) if parent is not None else None
        self.options = options or ChatOptions()
        self._streamer = streamer
        self._display_name = display_name
        self._overlay = overlay
        self._cleaned_up = False
        self._chat: TwitchChat | None = None
        self._third_party_emotes: ThirdPartyEmotes | None = None

        self._style_manager = Adw.StyleManager.get_default()
        self._dark = self._resolve_dark()
        self._theme_handler_id = self._style_manager.connect(
            "notify::dark", self._on_style_dark_changed
        )

        # ── Message container (plain vertical Box) ───────────
        self._msg_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._msg_box.set_halign(Gtk.Align.FILL)

        # ── Scrolled window ─────────────────────────────────
        self._scrolled = Gtk.ScrolledWindow()
        self._scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.ALWAYS)
        self._scrolled.set_child(self._msg_box)

        # ── "More messages below" banner ────────────────────
        self._more_button = Gtk.Button(
            child=Gtk.Label(label=_("More messages below")),
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.END,
            visible=False,
        )
        self._more_button.add_css_class("more-msg-banner")
        self._more_button.add_css_class("suggested-action")
        self._more_button.set_margin_bottom(8)

        overlay_box = Gtk.Overlay()
        overlay_box.set_vexpand(True)
        overlay_box.set_hexpand(True)
        overlay_box.set_child(self._scrolled)
        overlay_box.add_overlay(self._more_button)
        overlay_box.set_measure_overlay(self._more_button, True)

        # ── Reconnect banner ───────────────────────────────
        self._reconnect_revealer = Gtk.Revealer()
        self._reconnect_revealer.set_transition_type(
            Gtk.RevealerTransitionType.SLIDE_DOWN
        )
        self._reconnect_revealer.set_transition_duration(250)

        reconnect_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        reconnect_box.set_margin_start(12)
        reconnect_box.set_margin_end(12)
        reconnect_box.set_margin_top(4)
        reconnect_box.set_margin_bottom(4)
        reconnect_box.add_css_class("reconnect-banner")

        self._reconnect_spinner = Gtk.Spinner()
        self._reconnect_spinner.set_visible(False)
        reconnect_box.append(self._reconnect_spinner)

        self._reconnect_label = Gtk.Label()
        self._reconnect_label.set_halign(Gtk.Align.START)
        self._reconnect_label.set_hexpand(True)
        reconnect_box.append(self._reconnect_label)

        self._reconnect_button = Gtk.Button(label=_("Reconnect"))
        self._reconnect_button.set_visible(False)
        self._reconnect_button.connect("clicked", self._on_reconnect_clicked)
        reconnect_box.append(self._reconnect_button)

        self._reconnect_revealer.set_child(reconnect_box)

        # ── Card builder, scroll controller, message list ───
        self._builder = MessageCardBuilder(
            self, overlay, self._more_button, self._reconnect_revealer
        )
        self._builder.set_dark(self._dark)

        self._scroller = ChatScroller(self._scrolled, self._more_button)
        scroll_ctrl = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL
        )
        scroll_ctrl.connect("scroll", self._scroller.on_scroll_event)
        self._scrolled.add_controller(scroll_ctrl)

        self._messages = MessageList(
            self, self._msg_box, self._builder, self._scroller, max_messages
        )
        self._animator = EmoteAnimator(self._scroller)
        self._more_button.connect("clicked", self._on_more_clicked)
        self._roomstate = RoomStateView(lambda: self._dark)

        # ── Content assembly ────────────────────────────────
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content_box.set_vexpand(True)
        content_box.set_hexpand(True)
        content_box.append(self._reconnect_revealer)
        content_box.append(overlay_box)

        if hide_toolbar:
            self.set_child(content_box)
        else:
            toolbar = Adw.ToolbarView()
            header = Adw.HeaderBar()
            header.set_show_back_button(True)

            info_button = Gtk.Button(
                icon_name="dialog-information-symbolic",
                tooltip_text=_("Room state"),
            )
            info_button.add_css_class("flat")
            info_button.connect("clicked", self._on_info_clicked)
            header.pack_start(info_button)

            if enable_detach:
                detach_button = Gtk.Button(
                    icon_name="window-new-symbolic",
                    tooltip_text=_("Detach chat"),
                )
                detach_button.add_css_class("flat")
                detach_button.connect("clicked", self._on_detach)
                header.pack_end(detach_button)

            toolbar.add_top_bar(header)
            toolbar.set_content(content_box)
            self.set_child(toolbar)

        self._toplevel_root = None
        self._toplevel_active_id: int | None = None

        self.connect("hidden", self._on_hidden)
        self.connect("map", self._on_map)

        # ── Emotes + IRC ────────────────────────────────────
        user_id = None
        twitch_api = twitch
        if twitch_api is None and self.parent is not None:
            twitch_api = getattr(self.parent, "twitch", None)
        if twitch_api is not None:
            user_id = twitch_api.user_cache.get(streamer, {}).get("id")

        self._third_party_emotes = ThirdPartyEmotes(
            user_id,
            prefer_static=self.options.disable_emote_animations,
        )
        self._chat = TwitchChat(
            streamer,
            on_message=self._on_message,
            prefer_static_emotes=self.options.disable_emote_animations,
            on_state_change=self._on_irc_state_change,
            on_roomstate=self._on_roomstate,
        )
        self._chat.start()
        threading.Thread(
            target=self._load_third_party_emotes, daemon=True, name="chat-emotes"
        ).start()

    # ── Public accessors for collaborators ───────────────────

    @property
    def cleaned_up(self) -> bool:
        return self._cleaned_up

    def register_animation(self, url: str, widget: Gtk.Picture, frames) -> None:
        self._animator.register(url, widget, frames)

    def unregister_animation(self, widget: Gtk.Widget) -> None:
        self._animator.unregister(widget)

    # ── Emote loading ────────────────────────────────────────

    def _load_third_party_emotes(self) -> None:
        emotes = self._third_party_emotes
        if self._cleaned_up or emotes is None:
            return
        try:
            emotes.load()
        except Exception as exc:
            logger.warning("Emote loading failed for #%s: %s", self._streamer, exc)

    # ── Message processing ────────────────────────────────────

    def _on_message(self, msg: dict) -> None:
        if self._cleaned_up:
            return
        self._messages.add_message(self._build_message_data(msg))

    def _build_message_data(self, msg: dict) -> dict:
        if msg.get("system", False):
            return {
                "user": "",
                "text": msg["text"],
                "color": msg["color"],
                "segments": [{"type": "text", "content": msg["text"]}],
                "badges": [],
                "action": False,
                "first_msg": False,
                "mod": False,
                "vip": False,
                "partner": False,
                "broadcaster": False,
                "system": True,
            }

        emotes = list(msg.get("emotes", []))
        if self._third_party_emotes is not None:
            emotes.extend(self._third_party_emotes.find_emotes(msg["text"]))
        return {
            "user": msg["user"],
            "text": msg["text"],
            "color": msg["color"],
            "segments": build_segments(msg["text"], emotes),
            "badges": msg.get("badges", []),
            "action": msg.get("action", False),
            "first_msg": msg.get("first_msg", False),
            "mod": msg.get("mod", False),
            "vip": msg.get("vip", False),
            "partner": msg.get("partner", False),
            "broadcaster": msg.get("broadcaster", False),
        }

    # ── Scrolling / theming / lifecycle ──────────────────────

    def _on_more_clicked(self, _button: Gtk.Button) -> None:
        self._scroller.jump_to_bottom()

    def _resolve_dark(self) -> bool:
        if self.options.theme == "light":
            return False
        if self.options.theme == "dark":
            return True
        return Adw.StyleManager.get_default().get_dark()

    def _on_style_dark_changed(self, _style_manager, _pspec) -> None:
        if self._cleaned_up:
            return
        self._dark = self._resolve_dark()
        self._builder.set_dark(self._dark)
        self._builder.restyle_cards(self._messages.cards)

    def _on_map(self, _widget) -> None:
        """Reset scroll and animation state when the page becomes visible."""
        if self._cleaned_up:
            return
        self._scroller.reset_on_map()
        self._animator.start()
        self._watch_toplevel()

    def _watch_toplevel(self) -> None:
        root = self.get_root()
        if root is None:
            return
        if root is self._toplevel_root and self._toplevel_active_id is not None:
            return
        self._unwatch_toplevel()
        self._toplevel_root = root
        self._toplevel_active_id = root.connect(
            "notify::is-active", self._on_toplevel_active
        )

    def _unwatch_toplevel(self) -> None:
        if self._toplevel_active_id is not None and self._toplevel_root is not None:
            try:
                if self._toplevel_root.handler_is_connected(
                    self._toplevel_active_id
                ):
                    self._toplevel_root.disconnect(self._toplevel_active_id)
            except (TypeError, ValueError):
                pass
        self._toplevel_active_id = None
        self._toplevel_root = None

    def _on_toplevel_active(self, window, _pspec) -> None:
        """Force re-layout when the window regains focus.

        After a workspace suspend/resume, GTK may have given widgets stale
        (zero-width) allocations; queuing a resize fixes wrapped TextViews
        before the user notices.
        """
        if window.is_active() and self._msg_box is not None:
            self._msg_box.queue_resize()

    def _on_hidden(self, _page) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        """Stop chat and release resources.  Idempotent."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        logger.info("Closing chat for #%s", self._streamer)

        if self._style_manager is not None and self._theme_handler_id is not None:
            try:
                if self._style_manager.handler_is_connected(self._theme_handler_id):
                    self._style_manager.disconnect(self._theme_handler_id)
            except (TypeError, ValueError):
                pass
        self._theme_handler_id = None
        self._style_manager = None

        self._builder.stop()
        self._messages.stop()
        self._animator.stop()
        self._scroller.cleanup()
        self._unwatch_toplevel()

        if self._chat is not None:
            self._chat.detach()
            self._chat.stop()
            self._chat = None

        self._roomstate.close()

        root_box = self._msg_box
        if root_box is not None:
            teardown_subtree(root_box, self)
            if self._scrolled is not None:
                self._scrolled.set_child(None)

        self._third_party_emotes = None
        EMOTE_CACHE.evict_page(self)
        self._msg_box = None
        self._scrolled = None
        GLib.idle_add(gc_collect_idle)

    # ── Room state ───────────────────────────────────────────

    def _on_info_clicked(self, button: Gtk.Button) -> None:
        self._roomstate.toggle(button)

    def _on_roomstate(self, state: dict) -> None:
        if self._cleaned_up:
            return
        self._roomstate.update(state)

    # ── IRC state ───────────────────────────────────────────

    def _on_irc_state_change(self, state: ConnectionState, retry_count: int) -> None:
        """Update the reconnect banner in response to IRC state transitions."""
        if self._cleaned_up:
            return
        if state == ConnectionState.CONNECTING:
            logger.info("Connecting to chat for #%s", self._streamer)
            self._reconnect_label.set_text(_("Connecting to chat…"))
            self._reconnect_spinner.set_visible(True)
            self._reconnect_spinner.start()
            self._reconnect_button.set_visible(False)
            self._reconnect_revealer.set_reveal_child(True)
        elif state == ConnectionState.CONNECTED:
            logger.info("Connected to chat for #%s", self._streamer)
            self._reconnect_spinner.stop()
            self._reconnect_revealer.set_reveal_child(False)
        elif state == ConnectionState.RECONNECTING:
            logger.warning(
                "Reconnecting to chat for #%s (attempt %d)",
                self._streamer,
                retry_count,
            )
            self._reconnect_label.set_text(
                _("Reconnecting… (attempt {})").format(retry_count)
            )
            self._reconnect_spinner.set_visible(True)
            self._reconnect_spinner.start()
            self._reconnect_button.set_visible(False)
            self._reconnect_revealer.set_reveal_child(True)
        elif state == ConnectionState.DISCONNECTED:
            logger.warning("Disconnected from chat for #%s", self._streamer)
            self._reconnect_spinner.stop()
            self._reconnect_spinner.set_visible(False)
            self._reconnect_label.set_text(_("Disconnected."))
            self._reconnect_button.set_visible(True)
            self._reconnect_revealer.set_reveal_child(True)

    def _on_reconnect_clicked(self, _button: Gtk.Button) -> None:
        if self._chat is not None:
            self._chat.reconnect()

    def _on_detach(self, _button: Gtk.Button) -> None:
        """Open the chat in a separate window and pop this page."""
        if self.parent is None:
            return
        try:
            self.parent.detach_chat(self._streamer)
        except ReferenceError:
            pass
