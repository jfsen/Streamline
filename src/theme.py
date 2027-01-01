# theme.py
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

"""Application theme management — system, light, dark, and custom CSS."""

import gettext
import logging

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk

from .paths import APP_ID

_ = gettext.gettext
logger = logging.getLogger(__name__)
_APP_CSS_LOADED = False


def ensure_app_css(display) -> None:
    """Load the bundled application CSS onto *display* once per process."""
    global _APP_CSS_LOADED
    if _APP_CSS_LOADED or display is None:
        return
    _APP_CSS_LOADED = True
    provider = Gtk.CssProvider()
    provider.load_from_resource("/org/jfsen/Streamline/css/streamline.css")
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


# Builtin themes use Adwaita palettes; custom themes use CSS files
# bundled in the GResource.  To add a new custom theme:
#   1. Create its .css file in src/css/
#   2. Add it to src/streamline.gresource.xml
#   3. Append its key to _CUSTOM_THEME_KEYS below
# The preferences combo is built from THEME_KEYS.  Display labels are
# looked up in _THEME_LABELS, falling back to a title-cased key.
_BUILTIN_THEME_KEYS = ("system", "light", "dark")
_CUSTOM_THEME_KEYS = ("anthracite", "justin", "oxide")
THEME_KEYS = [*_BUILTIN_THEME_KEYS, *_CUSTOM_THEME_KEYS]

_RESOURCE_PREFIX = "/" + APP_ID.replace(".", "/") + "/css"
THEME_CSS = {
    k: f"{_RESOURCE_PREFIX}/{k}.css" for k in _CUSTOM_THEME_KEYS
}


_THEME_LABELS = {
    "system": _("System"),
    "light": _("Light"),
    "dark": _("Dark"),
    "anthracite": _("Anthracite"),
    "justin": _("Justin"),
    "oxide": _("Oxide"),
}


def theme_label(key: str) -> str:
    """Return the display label for a theme key."""
    label = _THEME_LABELS.get(key)
    if label is not None:
        return label
    return key.replace("_", " ").replace("-", " ").title()


class ThemeManager:
    """Manages the application colour scheme and custom CSS providers."""

    def __init__(self, window, settings):
        self._window = window
        self._settings = settings
        self._provider = None
        self._style_manager = Adw.StyleManager.get_default()

    def apply(self):
        """Apply the current theme from GSettings."""
        theme = self._settings.get_string("theme")
        logger.debug("Applying theme: %s", theme)

        display = self._window.get_display()
        if self._provider is not None:
            if display is not None:
                Gtk.StyleContext.remove_provider_for_display(display, self._provider)
            self._provider = None

        if theme in THEME_CSS:
            self._style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            if display is not None:
                self._provider = self._load_css(display, THEME_CSS[theme])
        elif theme == "light":
            self._style_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        elif theme == "dark":
            self._style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        else:
            self._style_manager.set_color_scheme(Adw.ColorScheme.DEFAULT)

    @staticmethod
    def _load_css(display, resource_path):
        provider = Gtk.CssProvider()
        provider.load_from_resource(resource_path)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        return provider
