# language_dialog.py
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

"""Searchable multi-select dialog for Discover language filtering."""

from __future__ import annotations

import gettext

from gi.repository import Adw, GLib, Gtk

_ = gettext.gettext

# Common broadcast languages available on Twitch (ISO 639-1 codes).
# Entries are (code, localized name, native name).
SUPPORTED_LANGUAGES = (
    ("ar", _("Arabic"), "العربية"),
    ("bg", _("Bulgarian"), "Български"),
    ("cs", _("Czech"), "Čeština"),
    ("da", _("Danish"), "Dansk"),
    ("de", _("German"), "Deutsch"),
    ("el", _("Greek"), "Ελληνικά"),
    ("en", _("English"), "English"),
    ("es", _("Spanish"), "Español"),
    ("et", _("Estonian"), "Eesti"),
    ("fi", _("Finnish"), "Suomi"),
    ("fr", _("French"), "Français"),
    ("he", _("Hebrew"), "עברית"),
    ("hi", _("Hindi"), "हिन्दी"),
    ("hr", _("Croatian"), "Hrvatski"),
    ("hu", _("Hungarian"), "Magyar"),
    ("id", _("Indonesian"), "Bahasa Indonesia"),
    ("it", _("Italian"), "Italiano"),
    ("ja", _("Japanese"), "日本語"),
    ("ko", _("Korean"), "한국어"),
    ("lt", _("Lithuanian"), "Lietuvių"),
    ("lv", _("Latvian"), "Latviešu"),
    ("ms", _("Malay"), "Bahasa Melayu"),
    ("nl", _("Dutch"), "Nederlands"),
    ("no", _("Norwegian"), "Norsk"),
    ("pl", _("Polish"), "Polski"),
    ("pt", _("Portuguese"), "Português"),
    ("ro", _("Romanian"), "Română"),
    ("ru", _("Russian"), "Русский"),
    ("sk", _("Slovak"), "Slovenčina"),
    ("sl", _("Slovenian"), "Slovenščina"),
    ("sr", _("Serbian"), "Српски"),
    ("sv", _("Swedish"), "Svenska"),
    ("th", _("Thai"), "ไทย"),
    ("tr", _("Turkish"), "Türkçe"),
    ("uk", _("Ukrainian"), "Українська"),
    ("vi", _("Vietnamese"), "Tiếng Việt"),
    ("zh", _("Chinese"), "中文"),
)

LANGUAGE_NAMES = {code: name for code, name, _native in SUPPORTED_LANGUAGES}


class LanguageSelectionDialog(Adw.Dialog):
    """Searchable language multi-select; selected languages move to the top."""

    __gtype_name__ = "StreamlineLanguageDialog"

    def __init__(self, settings):
        super().__init__()
        self._settings = settings
        self._known_codes = {
            code for code, _name, _native in SUPPORTED_LANGUAGES
        }
        self._selected = {
            str(code).lower()
            for code in settings.get_strv("discover-languages")
        } & self._known_codes
        self._initial = set(self._selected)

        self.set_title(_("Languages"))
        self.set_content_width(420)
        self.set_content_height(540)
        self._build_ui()
        self.connect("closed", self._on_closed)

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=_("Languages")))
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        intro = Gtk.Label(
            label=_(
                "Select languages to filter Discover. "
                "Leave none selected to show all languages."
            ),
            xalign=0,
            wrap=True,
        )
        intro.add_css_class("caption")
        intro.add_css_class("dim-label")
        intro.set_margin_start(12)
        intro.set_margin_end(12)
        intro.set_margin_top(8)
        content.append(intro)

        self._search_entry = Gtk.SearchEntry(
            placeholder_text=_("Search languages"),
            hexpand=True,
        )
        self._search_entry.add_css_class("language-search-entry")
        self._search_entry.set_margin_start(12)
        self._search_entry.set_margin_end(12)
        self._search_entry.connect(
            "search-changed", lambda _entry: self._render_list()
        )
        content.append(self._search_entry)

        self._list_box = Gtk.ListBox()
        self._list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self._list_box.add_css_class("boxed-list")
        self._list_box.set_margin_start(12)
        self._list_box.set_margin_end(12)
        self._list_box.set_margin_bottom(12)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(self._list_box)
        content.append(scrolled)

        toolbar.set_content(content)
        self.set_child(toolbar)
        self._render_list()

    @staticmethod
    def _sort_key(entry: tuple[str, str, str]) -> tuple[str, str]:
        # Sort by the localized (system-language) name so the list order is
        # stable for users regardless of each language's native spelling.
        return entry[1].casefold(), entry[2].casefold()

    def _render_list(self) -> None:
        while child := self._list_box.get_first_child():
            self._list_box.remove(child)

        query = self._search_entry.get_text().strip().casefold()
        entries = [
            (code, name, native)
            for code, name, native in SUPPORTED_LANGUAGES
            if not query
            or query in code.casefold()
            or query in name.casefold()
            or query in native.casefold()
        ]
        if not entries:
            self._list_box.append(Adw.ActionRow(title=_("No languages found")))
            return

        selected = sorted(
            [entry for entry in entries if entry[0] in self._selected],
            key=self._sort_key,
        )
        unselected = sorted(
            [entry for entry in entries if entry[0] not in self._selected],
            key=self._sort_key,
        )

        for code, name, native in selected + unselected:
            row = Adw.ActionRow(title=native)
            if name.casefold() != native.casefold():
                row.set_subtitle(name)
            row.set_activatable(True)
            check = Gtk.Image.new_from_icon_name("object-select-symbolic")
            check.set_valign(Gtk.Align.CENTER)
            check.add_css_class("language-check")
            check.set_visible(code in self._selected)
            row.add_suffix(check)
            row.connect("activated", self._on_row_activated, code)
            self._list_box.append(row)

    def _on_row_activated(self, _row, code: str) -> None:
        if code in self._selected:
            self._selected.remove(code)
        else:
            self._selected.add(code)
        self._render_list()

    def _on_closed(self, _dialog) -> None:
        if self._selected != self._initial:
            self._settings.set_value(
                "discover-languages",
                GLib.Variant("as", sorted(self._selected)),
            )
