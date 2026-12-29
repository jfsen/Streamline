"""Unit tests for JSON backup/restore helpers (no display required)."""

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from gi.repository import GLib

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backup import (
    BACKUP_VERSION,
    apply_backup_settings,
    backup_filename,
    parse_backup,
    restore_backup_file,
    serialize_backup,
)


class _FakeSettings:
    def __init__(self, values: dict[str, GLib.Variant]):
        self._values = dict(values)

    def list_keys(self):
        return list(self._values)

    def get_value(self, key):
        return self._values[key]

    def set_value(self, key, value):
        self._values[key] = value


class BackupTests(unittest.TestCase):
    def _settings(self):
        return _FakeSettings(
            {
                "streamers": GLib.Variant("as", ["alice", "bob"]),
                "pinned-streamers": GLib.Variant("as", ["bob"]),
                "muted-streamers": GLib.Variant("as", ["alice"]),
                "notify-streamers": GLib.Variant("as", []),
                "theme": GLib.Variant("s", "dark"),
                "auto-refresh-interval": GLib.Variant("i", 600),
                "live-notifications": GLib.Variant("b", False),
            }
        )

    def test_backup_filename_has_date_and_time(self):
        stamp = datetime(2026, 12, 29, 21, 30, 45)
        self.assertEqual(
            backup_filename(stamp), "streamline-backup-20261229-213045.json"
        )

    def test_serialize_parse_roundtrip(self):
        settings = self._settings()
        content = serialize_backup(settings)
        payload = json.loads(content)
        self.assertEqual(payload["version"], BACKUP_VERSION)
        self.assertEqual(payload["settings"]["theme"], "dark")
        self.assertEqual(payload["settings"]["streamers"], ["alice", "bob"])

        values, names, is_backup = parse_backup(content)
        self.assertTrue(is_backup)
        self.assertEqual(names, ["alice", "bob"])
        self.assertEqual(values["muted-streamers"], ["alice"])

    def test_parse_legacy_text_backup(self):
        values, names, is_backup = parse_backup("alice, Bob\ncharlie")
        self.assertFalse(is_backup)
        self.assertEqual(values, {})
        self.assertEqual(names, ["alice", "bob", "charlie"])

    def test_parse_invalid_json_raises(self):
        with self.assertRaises(ValueError):
            parse_backup('{"version": 1}')
        with self.assertRaises(ValueError):
            parse_backup('{not json')

    def test_restore_backup_file_applies_settings_and_returns_names(self):
        source = self._settings()
        content = serialize_backup(source)
        target = _FakeSettings(
            {
                "streamers": GLib.Variant("as", []),
                "pinned-streamers": GLib.Variant("as", []),
                "muted-streamers": GLib.Variant("as", []),
                "notify-streamers": GLib.Variant("as", []),
                "theme": GLib.Variant("s", "system"),
                "auto-refresh-interval": GLib.Variant("i", 300),
                "live-notifications": GLib.Variant("b", True),
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backup.json"
            path.write_text(content, encoding="utf-8")
            names, is_backup = restore_backup_file(target, str(path))
        self.assertTrue(is_backup)
        self.assertEqual(names, ["alice", "bob"])
        self.assertEqual(target.get_value("theme").unpack(), "dark")
        self.assertEqual(target.get_value("streamers").unpack(), [])

    def test_apply_restores_known_typed_keys_and_skips_streamers(self):
        target = _FakeSettings(
            {
                "streamers": GLib.Variant("as", ["existing"]),
                "pinned-streamers": GLib.Variant("as", []),
                "muted-streamers": GLib.Variant("as", []),
                "notify-streamers": GLib.Variant("as", []),
                "theme": GLib.Variant("s", "system"),
                "auto-refresh-interval": GLib.Variant("i", 300),
                "live-notifications": GLib.Variant("b", True),
            }
        )
        values = {
            "streamers": ["alice"],
            "pinned-streamers": ["bob"],
            "muted-streamers": ["alice"],
            "theme": "dark",
            "auto-refresh-interval": "wrong-type",
            "live-notifications": False,
            "unknown-key": "ignored",
        }
        applied = apply_backup_settings(target, values)
        self.assertEqual(applied, 4)
        self.assertEqual(target.get_value("streamers").unpack(), ["existing"])
        self.assertEqual(target.get_value("pinned-streamers").unpack(), ["bob"])
        self.assertEqual(target.get_value("muted-streamers").unpack(), ["alice"])
        self.assertEqual(target.get_value("theme").unpack(), "dark")
        self.assertEqual(target.get_value("auto-refresh-interval").unpack(), 300)
        self.assertFalse(target.get_value("live-notifications").unpack())


if __name__ == "__main__":
    unittest.main()
