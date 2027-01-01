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
from dataclasses import dataclass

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


_RESOURCE_PREFIX = "/" + APP_ID.replace(".", "/") + "/css"


@dataclass(frozen=True)
class Theme:
    """One selectable theme: key, label, Adwaita scheme and optional CSS."""

    key: str
    label: str
    color_scheme: Adw.ColorScheme
    has_css: bool = False

    @property
    def css_resource(self) -> str | None:
        if not self.has_css:
            return None
        return f"{_RESOURCE_PREFIX}/{self.key}.css"


# Single source of truth for themes.  Builtin themes use Adwaita palettes;
# custom themes force dark and layer their CSS file from src/css/ (which
# must also be listed in streamline.gresource.xml).
THEMES = (
    Theme("system", _("System"), Adw.ColorScheme.DEFAULT),
    Theme("light", _("Light"), Adw.ColorScheme.FORCE_LIGHT),
    Theme("dark", _("Dark"), Adw.ColorScheme.FORCE_DARK),
    Theme("anthracite", _("Anthracite"), Adw.ColorScheme.FORCE_DARK, True),
    Theme("justin", _("Justin"), Adw.ColorScheme.FORCE_DARK, True),
    Theme("oxide", _("Oxide"), Adw.ColorScheme.FORCE_DARK, True),
)
THEME_KEYS = [theme.key for theme in THEMES]
_THEMES_BY_KEY = {theme.key: theme for theme in THEMES}


class ThemeManager:
    """Manages the application colour scheme and custom CSS providers."""

    def __init__(self, window, settings):
        self._window = window
        self._settings = settings
        self._provider = None
        self._style_manager = Adw.StyleManager.get_default()

    def apply(self):
        """Apply the current theme from GSettings."""
        key = self._settings.get_string("theme")
        logger.debug("Applying theme: %s", key)

        display = self._window.get_display()
        if self._provider is not None:
            if display is not None:
                Gtk.StyleContext.remove_provider_for_display(display, self._provider)
            self._provider = None

        theme = _THEMES_BY_KEY.get(key, THEMES[0])
        self._style_manager.set_color_scheme(theme.color_scheme)
        if theme.css_resource and display is not None:
            self._provider = self._load_css(display, theme.css_resource)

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
