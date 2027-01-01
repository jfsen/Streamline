# chat_window.py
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

"""Standalone chat windows — detached popup and floating overlay."""

import gettext
import logging
from typing import cast

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib, Gtk

from .config import MAX_MESSAGES, OVERLAY_MAX_MESSAGES, ChatOptions

_ = gettext.gettext
logger = logging.getLogger(__name__)


class ChatWindow(Adw.Window):
    """A self-contained window hosting a read-only Twitch chat.

    Supports two modes:

    * **detached** — a normal window you can move, resize, and minimise.
    * **overlay** — borderless, always-on-top, semi-transparent;
      designed to float next to (or on top of) a video player.
    """

    def __init__(
        self,
        twitch,
        streamer,
        display_name=None,
        options: ChatOptions | None = None,
        transient_for=None,
        overlay=False,
    ):
        super().__init__(title=_("Chat: {}").format(display_name or streamer))
        self.set_default_size(360, 520)
        self._overlay = overlay
        self._streamer = streamer
        self._options = options or ChatOptions()
        self._overlay_handler_id = None
        self._overlay_css_provider = None
        self._overlay_style_manager = None
        self._overlay_display = None
        self._header_hide_timeout = None
        self._cleaned_up = False

        if transient_for:
            self.set_transient_for(transient_for)
        if overlay:
            self.set_decorated(False)

        from .page import ChatPage

        self._chat_page = ChatPage(
            parent=None,
            streamer=streamer,
            display_name=display_name,
            options=self._options,
            twitch=twitch,
            enable_detach=False,
            hide_toolbar=overlay,
            max_messages=OVERLAY_MAX_MESSAGES if overlay else MAX_MESSAGES,
            overlay=overlay,
        )

        if overlay:
            content = self._build_overlay_content()
        else:
            content = self._chat_page
        self.set_content(content)
        self.connect("close-request", self._on_close_request)

    def _build_overlay_content(self):
        """Wrap the chat page with a flat, auto-hiding native headerbar."""
        header = Adw.HeaderBar()
        header.add_css_class("flat")
        header.set_visible(False)
        self._header = header

        title_label = Gtk.Label(
            label=_("Chat: {}").format(self._streamer),
            xalign=0,
            tooltip_text=_("Right-click → Always on Top to pin above other windows"),
        )
        title_label.add_css_class("title")
        header.set_title_widget(title_label)

        drag = Gtk.GestureDrag.new()
        drag.connect("drag-begin", self._on_drag_begin)
        title_label.add_controller(drag)

        # Transparent window + rounded content box styling.
        self._overlay_css_provider = Gtk.CssProvider()
        self.add_css_class("overlay-chat")
        self._overlay_style_manager = Adw.StyleManager.get_default()
        self._apply_overlay_css()
        display = self.get_display()
        self._overlay_display = display
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._overlay_css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
        self._overlay_handler_id = self._overlay_style_manager.connect(
            "notify::dark", self._on_overlay_dark_changed
        )

        chat_page = self._chat_page
        assert chat_page is not None  # assigned in __init__ before this runs
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(header)
        content.append(chat_page)

        motion = Gtk.EventControllerMotion.new()
        motion.connect("motion", self._on_overlay_motion)
        content.add_controller(motion)
        return content

    def _on_overlay_dark_changed(self, *_args):
        if self._overlay_css_provider is not None:
            self._apply_overlay_css()

    def _on_overlay_motion(self, controller, x, y):
        if y < 60:
            self._header.set_visible(True)
            if self._header_hide_timeout is not None:
                GLib.source_remove(self._header_hide_timeout)
                self._header_hide_timeout = None
        elif self._header_hide_timeout is None:
            self._header_hide_timeout = GLib.timeout_add(500, self._hide_header)

    def _hide_header(self):
        if self._header is not None:
            self._header.set_visible(False)
        self._header_hide_timeout = None
        return GLib.SOURCE_REMOVE

    def _on_drag_begin(self, gesture, x, y):
        surface = self.get_surface()
        # GDK models the toplevel interface separately from Gdk.Surface; a
        # window's surface always implements it.
        if surface is None or not hasattr(surface, "begin_move"):
            return
        toplevel = cast(Gdk.Toplevel, surface)
        device = gesture.get_device()
        toplevel.begin_move(device, 1, int(x), int(y), 0)

    def _apply_overlay_css(self):
        """Rebuild the overlay CSS for the current dark/light preference."""
        manager = self._overlay_style_manager
        provider = self._overlay_css_provider
        if manager is None or provider is None:
            return
        dark = manager.get_dark()
        bg = "rgba(0,0,0,0.50)" if dark else "rgba(255,255,255,0.55)"
        provider.load_from_data(
            f"window.overlay-chat {{ background: {bg}; border-radius: 0; }}"
            f"scrolledwindow scrollbar {{ opacity: 0; }}",
            -1,
        )

    def _on_close_request(self, window):
        """Clean up the chat connection and global styling hooks."""
        label = "Overlay" if self._overlay else "Detached"
        logger.info("%s chat window closed for #%s", label, self._streamer)
        self.cleanup()
        return False  # Allow the window to close normally

    def cleanup(self) -> None:
        """Release the chat page, timers and styling hooks.  Idempotent."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._chat_page is not None:
            self._chat_page.cleanup()
            self._chat_page = None

        if self._header_hide_timeout is not None:
            GLib.source_remove(self._header_hide_timeout)
            self._header_hide_timeout = None

        if (
            self._overlay_style_manager is not None
            and self._overlay_handler_id is not None
        ):
            try:
                if self._overlay_style_manager.handler_is_connected(
                    self._overlay_handler_id
                ):
                    self._overlay_style_manager.disconnect(self._overlay_handler_id)
            except (TypeError, ValueError):
                pass
            self._overlay_handler_id = None

        if self._overlay_css_provider is not None:
            display = self._overlay_display or self.get_display()
            if display is not None:
                try:
                    Gtk.StyleContext.remove_provider_for_display(
                        display, self._overlay_css_provider
                    )
                except Exception:
                    pass
            self._overlay_css_provider = None
            self._overlay_display = None
