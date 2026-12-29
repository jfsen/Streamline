# app.py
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

"""GTK/Adw application singleton (GUI entry point)."""

import gettext
import logging

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, Gtk

from .paths import APP_ID
from .widgets import ensure_app_css
from .window import StreamlineWindow

_ = gettext.gettext
logger = logging.getLogger(__name__)


class StreamlineApplication(Adw.Application):
    """The main application singleton class."""

    def __init__(self, version):
        super().__init__(application_id=APP_ID)
        self._version = version

    def do_startup(self):
        """Called when application is starting up."""
        Adw.Application.do_startup(self)
        Adw.init()
        logger.info("Streamline %s starting", self._version)

        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.IconTheme.get_for_display(display).add_resource_path(
                "/org/jfsen/Streamline/icons"
            )
        ensure_app_css(display)

        self.create_action("quit", lambda *_: self.quit(), ["<primary>q"])
        self.create_action("about", self.on_about_action)
        self.create_action(
            "preferences", self.on_preferences_action, ["<primary>comma"]
        )
        self.create_action(
            "shortcuts", self.on_shortcuts_action, ["<primary>question"]
        )
        self.create_action("follow", self.on_follow_action, ["<primary>n"])
        self.create_action("search", self.on_search_action, ["<primary>f"])
        self.create_action("quick-play", self.on_quick_play_action, ["<primary>p"])
        self.create_action("discover", self.on_discover_action, ["<primary>d"])
        self.create_action("refresh", self.on_refresh_action, ["<primary>r", "F5"])

    def do_activate(self):
        """Called when the application is activated."""
        win = self.props.active_window
        if not win:
            win = StreamlineWindow(application=self)
        win.present()
        logger.info("Main window presented")

    def do_shutdown(self):
        logger.info("Streamline shutting down")
        Adw.Application.do_shutdown(self)

    def on_about_action(self, *args):
        about = Adw.AboutDialog(
            application_name="Streamline",
            application_icon=APP_ID,
            developer_name="jfsen",
            version=self._version,
            developers=["jfsen"],
            copyright="© 2025 jfsen",
            license_type=Gtk.License.GPL_3_0,
        )
        # Translators: Replace "translator-credits" with your name/username.
        about.set_translator_credits(_("translator-credits"))
        about.present(self.props.active_window)

    def on_preferences_action(self, *args):
        win = self.props.active_window
        if isinstance(win, StreamlineWindow):
            win.show_preferences()

    def on_shortcuts_action(self, *args):
        win = self.props.active_window
        if isinstance(win, StreamlineWindow):
            win.show_shortcuts()

    def on_follow_action(self, *args):
        win = self.props.active_window
        if isinstance(win, StreamlineWindow):
            win.follow_streamer()

    def on_search_action(self, *args):
        win = self.props.active_window
        if isinstance(win, StreamlineWindow):
            win.show_streamer_search()

    def on_quick_play_action(self, *args):
        win = self.props.active_window
        if isinstance(win, StreamlineWindow):
            win.quick_play()

    def on_discover_action(self, *args):
        win = self.props.active_window
        if isinstance(win, StreamlineWindow):
            win.show_discover_page()

    def on_refresh_action(self, *args):
        win = self.props.active_window
        if isinstance(win, StreamlineWindow):
            win.on_refresh_button_clicked()

    def create_action(self, name, callback, shortcuts=None):
        """Add an application action with optional accelerators."""
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f"app.{name}", shortcuts)
