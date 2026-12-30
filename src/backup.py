# backup.py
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

"""JSON backup/restore of all application settings."""

from __future__ import annotations

import gettext
import json
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk

from .paths import APP_ID
from .streamers import parse_usernames

_ = gettext.gettext
BACKUP_VERSION = 1


def backup_file_filter() -> Gtk.FileFilter:
    """File filter for JSON backup files."""
    filter_backup = Gtk.FileFilter()
    filter_backup.set_name(_("Backup files"))
    filter_backup.add_mime_type("application/json")
    filter_backup.add_pattern("*.json")
    return filter_backup


def add_backup_import_filters(dialog: Gtk.FileChooserNative) -> None:
    """Allow selecting JSON backups and legacy text streamer lists."""
    dialog.add_filter(backup_file_filter())
    filter_text = Gtk.FileFilter()
    filter_text.set_name(_("Text files"))
    filter_text.add_mime_type("text/plain")
    filter_text.add_pattern("*.txt")
    dialog.add_filter(filter_text)


def backup_filename(now: datetime | None = None) -> str:
    """Return a timestamped default backup filename."""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return f"streamline-backup-{stamp}.json"


def serialize_backup(settings) -> str:
    """Serialize all current GSettings values to a pretty-printed JSON string."""
    values = {
        key: settings.get_value(key).unpack()
        for key in sorted(settings.list_keys())
    }
    payload = {
        "app": APP_ID,
        "version": BACKUP_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "settings": values,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def parse_backup(content: str) -> tuple[dict, list[str], bool]:
    """Parse backup *content*.

    Returns ``(settings_values, usernames, is_json_backup)``.  Plain text
    files from older versions are treated as legacy comma-separated
    streamer lists.  Raises ``ValueError`` for malformed JSON backups.
    """
    stripped = content.lstrip("\ufeff \t\r\n")
    if not stripped.startswith("{"):
        return {}, parse_usernames(content), False

    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError("Invalid JSON backup") from exc
    if not isinstance(data, dict) or not isinstance(data.get("settings"), dict):
        raise ValueError("Backup is missing settings")

    version = data.get("version", 1)
    if isinstance(version, int) and version > BACKUP_VERSION:
        raise ValueError("Unsupported backup version")

    values = data["settings"]
    raw_streamers = values.get("streamers", [])
    names: list[str] = []
    if isinstance(raw_streamers, list):
        names = parse_usernames(
            ", ".join(item for item in raw_streamers if isinstance(item, str))
        )
    return values, names, True


def restore_backup_file(settings, path: str) -> tuple[list[str], bool]:
    """Read, parse and apply a backup file.

    Returns ``(usernames, is_json_backup)``.  Raises ``OSError`` for read
    failures and ``ValueError`` for malformed backup content.
    """
    with open(path, encoding="utf-8") as file:
        content = file.read()
    values, names, is_backup = parse_backup(content)
    if is_backup:
        apply_backup_settings(settings, values)
    return names, is_backup


def apply_backup_settings(settings, values: dict) -> int:
    """Apply known, type-compatible keys from *values*; return count applied.

    ``streamers`` is intentionally excluded: streamer follows are committed
    through the normal validated follow flow by the caller.
    """
    if not isinstance(values, dict):
        return 0
    try:
        known_keys = set(settings.list_keys())
    except Exception:
        return 0

    applied = 0
    for key, value in values.items():
        if not isinstance(key, str) or key not in known_keys or key == "streamers":
            continue
        try:
            type_string = settings.get_value(key).get_type_string()
            variant = GLib.Variant(type_string, value)
        except (TypeError, ValueError):
            continue
        settings.set_value(key, variant)
        applied += 1
    return applied
