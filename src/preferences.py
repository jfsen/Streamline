# preferences.py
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

import gettext
import logging

from gi.repository import Adw, Gio, Gtk

from .backup import (
    apply_backup_settings,
    backup_filename,
    parse_backup,
    serialize_backup,
)
from .config import (
    AUTO_REFRESH_INTERVAL_CHOICES_SECONDS,
    PLAYER_KEYS,
    QUALITY_KEYS,
    THEME_KEYS,
)

_ = gettext.gettext
logger = logging.getLogger(__name__)


def _theme_label(key: str) -> str:
    labels = {
        "system": _("System"),
        "light": _("Light"),
        "dark": _("Dark"),
        "anthracite": _("Anthracite"),
        "justin": _("Justin"),
        "oxide": _("Oxide"),
    }
    return labels.get(key, key.capitalize())


@Gtk.Template(resource_path="/org/jfsen/Streamline/preferences.ui")
class StreamlinePreferences(Adw.PreferencesDialog):
    __gtype_name__ = "StreamlinePreferences"

    # Template children — Appearance page
    theme_row = Gtk.Template.Child()
    profile_pictures_switch = Gtk.Template.Child()
    vod_thumbnails_switch = Gtk.Template.Child()
    stream_thumbnails_switch = Gtk.Template.Child()

    # Template children — Playback page
    player_row = Gtk.Template.Child()
    custom_player_row = Gtk.Template.Child()
    quality_row = Gtk.Template.Child()
    custom_quality_row = Gtk.Template.Child()
    low_latency_switch = Gtk.Template.Child()
    export_button = Gtk.Template.Child()
    import_button = Gtk.Template.Child()
    clear_cache_button = Gtk.Template.Child()

    # Template children — Chat page
    chat_alternating_bg_switch = Gtk.Template.Child()
    chat_disable_emote_animations_switch = Gtk.Template.Child()

    # Template children — Chat Highlighting page
    chat_highlight_first_msg_switch = Gtk.Template.Child()
    chat_highlight_mod_switch = Gtk.Template.Child()
    chat_highlight_vip_switch = Gtk.Template.Child()
    chat_highlight_partner_switch = Gtk.Template.Child()
    chat_highlight_broadcaster_switch = Gtk.Template.Child()

    # Template children — Refresh
    auto_refresh_switch = Gtk.Template.Child()
    auto_refresh_interval_row = Gtk.Template.Child()
    live_notifications_switch = Gtk.Template.Child()

    def __init__(self, parent, **kwargs):
        super().__init__(**kwargs)
        self.parent = parent
        settings = parent.settings

        # ``parent.settings`` outlives this dialog, so signal handlers and
        # bindings installed on it must be undone on close.
        self._settings = settings
        self._settings_handlers = []
        self._bindings = []

        # ── Combo row models built from config keys ──────────
        self.player_row.set_model(
            Gtk.StringList.new(["MPV", "VLC", _("Custom")])
        )
        self.quality_row.set_model(
            Gtk.StringList.new([_("High"), _("Medium"), _("Low"), _("Custom")])
        )
        self.theme_row.set_model(
            Gtk.StringList.new([_theme_label(k) for k in THEME_KEYS])
        )
        self.auto_refresh_interval_row.set_model(
            Gtk.StringList.new(
                [
                    _("{} minutes").format(k // 60)
                    for k in AUTO_REFRESH_INTERVAL_CHOICES_SECONDS
                ]
            )
        )

        # ── Combo rows — widget ↔ GSettings (manual two-way sync) ──
        self._combo_rows = (
            ("player-type", self.player_row, PLAYER_KEYS),
            ("stream-quality", self.quality_row, QUALITY_KEYS),
            ("theme", self.theme_row, THEME_KEYS),
        )
        for key, row, keys in self._combo_rows:
            row.connect(
                "notify::selected",
                self._on_combo_changed,
                settings,
                key,
                keys,
            )

        # ── Entry bindings (string ↔ string, direct match) ──
        for key, row in (
            ("custom-player-path", self.custom_player_row),
            ("custom-quality", self.custom_quality_row),
        ):
            settings.bind(key, row, "text", Gio.SettingsBindFlags.DEFAULT)
            self._bindings.append((row, "text"))

        # ── Switch bindings (boolean ↔ boolean, direct match) ──
        for key, row in (
            ("low-latency", self.low_latency_switch),
            ("chat-alternating-background", self.chat_alternating_bg_switch),
            (
                "chat-disable-emote-animations",
                self.chat_disable_emote_animations_switch,
            ),
            ("show-profile-pictures", self.profile_pictures_switch),
            ("show-vod-thumbnails", self.vod_thumbnails_switch),
            ("show-stream-thumbnails", self.stream_thumbnails_switch),
            ("chat-highlight-first-msg", self.chat_highlight_first_msg_switch),
            ("chat-highlight-mod", self.chat_highlight_mod_switch),
            ("chat-highlight-vip", self.chat_highlight_vip_switch),
            ("chat-highlight-partner", self.chat_highlight_partner_switch),
            (
                "chat-highlight-broadcaster",
                self.chat_highlight_broadcaster_switch,
            ),
            ("auto-refresh", self.auto_refresh_switch),
            ("live-notifications", self.live_notifications_switch),
        ):
            settings.bind(key, row, "active", Gio.SettingsBindFlags.DEFAULT)
            self._bindings.append((row, "active"))

        # ── Auto-refresh interval combo (int ↔ index) ──
        self.auto_refresh_interval_row.connect(
            "notify::selected",
            self._on_interval_changed,
            settings,
        )

        # ── Keep controls in sync with external changes (e.g. restore) ──
        for key in (
            "player-type",
            "stream-quality",
            "theme",
            "auto-refresh",
            "auto-refresh-interval",
        ):
            self._settings_handlers.append(
                settings.connect(
                    f"changed::{key}", self._sync_controls_from_settings
                )
            )
        self._sync_controls_from_settings()

        # ── Export / Import / Cache ──
        self.export_button.connect("clicked", self._on_export_clicked)
        self.import_button.connect("clicked", self._on_import_clicked)
        self.clear_cache_button.connect("clicked", self._on_clear_cache_clicked)

    # ── Teardown ─────────────────────────────────────────────

    def cleanup(self):
        """Undo GSettings signal handlers and bindings installed on open."""
        if self._settings is None:
            return
        for handler_id in self._settings_handlers:
            try:
                if self._settings.handler_is_connected(handler_id):
                    self._settings.disconnect(handler_id)
            except (TypeError, ValueError):
                pass
        self._settings_handlers.clear()
        for obj, prop in self._bindings:
            try:
                self._settings.unbind(obj, prop)
            except (TypeError, ValueError):
                pass
        self._bindings.clear()
        self._settings = None

    # ── Visibility helpers ───────────────────────────────────

    def _sync_controls_from_settings(self, *_args):
        """Reload combo controls and visibility from GSettings."""
        settings = self._settings
        if settings is None:
            return
        for key, row, keys in self._combo_rows:
            try:
                idx = keys.index(settings.get_string(key))
            except ValueError:
                idx = 0
            if row.get_selected() != idx:
                row.set_selected(idx)
        try:
            interval_idx = AUTO_REFRESH_INTERVAL_CHOICES_SECONDS.index(
                settings.get_int("auto-refresh-interval")
            )
        except ValueError:
            interval_idx = len(AUTO_REFRESH_INTERVAL_CHOICES_SECONDS) - 1
        if self.auto_refresh_interval_row.get_selected() != interval_idx:
            self.auto_refresh_interval_row.set_selected(interval_idx)
        self._sync_visibility(settings, None)

    @staticmethod
    def _on_combo_changed(row, _pspec, settings, key, keys):
        idx = row.get_selected()
        if 0 <= idx < len(keys):
            settings.set_string(key, keys[idx])

    @staticmethod
    def _on_interval_changed(row, _pspec, settings):
        idx = row.get_selected()
        if 0 <= idx < len(AUTO_REFRESH_INTERVAL_CHOICES_SECONDS):
            settings.set_int(
                "auto-refresh-interval",
                AUTO_REFRESH_INTERVAL_CHOICES_SECONDS[idx],
            )

    def _sync_visibility(self, settings, _key):
        self.custom_player_row.set_visible(
            settings.get_string("player-type") == "custom"
        )
        self.custom_quality_row.set_visible(
            settings.get_string("stream-quality") == "Custom"
        )
        self.auto_refresh_interval_row.set_visible(
            settings.get_boolean("auto-refresh")
        )

    # ── Feedback helper ──────────────────────────────────────

    def _toast(self, message: str) -> None:
        """Show feedback on this dialog, or the main window if closed."""
        if self._settings is not None:
            self.add_toast(Adw.Toast.new(message))
            return
        parent = getattr(self, "parent", None)
        if parent is not None and hasattr(parent, "show_toast"):
            parent.show_toast(message, 4)

    def _on_clear_cache_clicked(self, _button):
        parent = getattr(self, "parent", None)
        if parent is not None and hasattr(parent, "clear_caches"):
            parent.clear_caches()
            self._toast(_("Cache cleared"))

    # ── Backup / restore ─────────────────────────────────────

    @staticmethod
    def _backup_filter() -> Gtk.FileFilter:
        filter_backup = Gtk.FileFilter()
        filter_backup.set_name(_("Backup files"))
        filter_backup.add_mime_type("application/json")
        filter_backup.add_pattern("*.json")
        return filter_backup

    def _on_export_clicked(self, _button):
        """Save all settings and streamers to a timestamped JSON file."""
        parent = self.parent
        settings = self._settings
        if parent is None or settings is None:
            return
        backup_text = serialize_backup(settings)

        dialog = Gtk.FileChooserNative.new(
            title=_("Export Backup"),
            parent=parent,
            action=Gtk.FileChooserAction.SAVE,
            accept_label=_("Save"),
            cancel_label=_("Cancel"),
        )
        dialog.set_current_name(backup_filename())
        dialog.add_filter(self._backup_filter())

        dialog.connect("response", self._on_export_response, backup_text)
        dialog.show()

    def _on_export_response(self, dialog, response, backup_text):
        if response == Gtk.ResponseType.ACCEPT:
            gfile = dialog.get_file()
            file_path = gfile.get_path() if gfile is not None else None
            if file_path is None:
                self._toast(_("Error saving file"))
            else:
                try:
                    with open(file_path, "w", encoding="utf-8") as file:
                        file.write(backup_text)
                    self._toast(_("Backup saved to {}").format(file_path))
                except OSError as exc:
                    logger.exception("Error saving file")
                    self._toast(_("Error saving file: {}").format(str(exc)))
        dialog.destroy()

    def _on_import_clicked(self, _button):
        dialog = Gtk.FileChooserNative.new(
            title=_("Import Backup"),
            parent=self.parent,
            action=Gtk.FileChooserAction.OPEN,
            accept_label=_("Import"),
            cancel_label=_("Cancel"),
        )
        dialog.add_filter(self._backup_filter())
        filter_text = Gtk.FileFilter()
        filter_text.set_name(_("Text files"))
        filter_text.add_mime_type("text/plain")
        filter_text.add_pattern("*.txt")
        dialog.add_filter(filter_text)
        dialog.connect("response", self._on_import_response)
        dialog.show()

    def _on_import_response(self, dialog, response):
        if response == Gtk.ResponseType.ACCEPT:
            gfile = dialog.get_file()
            file_path = gfile.get_path() if gfile is not None else None
            if file_path is None:
                self._toast(_("Error importing file"))
                dialog.destroy()
                return
            try:
                with open(file_path, encoding="utf-8") as file:
                    content = file.read()
            except OSError as exc:
                logger.exception("Error importing file")
                self._toast(_("Error importing file: {}").format(str(exc)))
                dialog.destroy()
                return

            try:
                values, names, is_backup = parse_backup(content)
            except ValueError:
                self._toast(_("Invalid backup file"))
                dialog.destroy()
                return

            if is_backup and self._settings is not None:
                apply_backup_settings(self._settings, values)
                self._sync_controls_from_settings()
                self._toast(_("Backup restored"))

            if names:
                parent = self.parent
                if parent is not None and hasattr(parent, "follow_usernames"):
                    parent.follow_usernames(
                        names, notify=False, on_done=self._on_import_finished
                    )
            elif not is_backup:
                self._toast(_("No streamer names found in file"))
        dialog.destroy()

    def _on_import_finished(self, outcome):
        if outcome.api_failed:
            self._toast(_("Could not reach the Twitch API"))
        elif outcome.added:
            message = _("Added {} streamer(s)").format(len(outcome.added))
            if outcome.invalid:
                message += _(" ({} invalid)").format(len(outcome.invalid))
            self._toast(message)
        elif outcome.invalid:
            self._toast(
                _("{} invalid streamer name(s)").format(len(outcome.invalid))
            )
        else:
            self._toast(_("All streamers already followed"))
