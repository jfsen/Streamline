"""Unit tests for media-player discovery/selection (no display required)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import player


class _FakeSettings:
    def __init__(self, player_type="mpv"):
        self.player_type = player_type

    def get_string(self, key):
        assert key == "player-type"
        return self.player_type

    def set_string(self, key, value):
        assert key == "player-type"
        self.player_type = value


class PlayerDetectionTests(unittest.TestCase):
    def test_detect_available_players_in_preference_order(self):
        with mock.patch.object(
            player,
            "find_executable",
            side_effect=lambda name, is_flatpak=False: True,
        ):
            self.assertEqual(
                player.detect_available_players(is_flatpak=False),
                ["mpv", "vlc"],
            )
        with mock.patch.object(
            player,
            "find_executable",
            side_effect=lambda name, is_flatpak=False: name == "vlc",
        ):
            self.assertEqual(
                player.detect_available_players(is_flatpak=False), ["vlc"]
            )

    def test_choose_player_keeps_current_or_falls_back(self):
        self.assertEqual(player.choose_player("vlc", ["mpv", "vlc"]), "vlc")
        self.assertEqual(player.choose_player("mpv", ["vlc"]), "vlc")
        self.assertEqual(player.choose_player("mpv", []), "mpv")
        self.assertEqual(player.choose_player("custom", ["mpv"]), "custom")

    def test_apply_detected_players_updates_setting_only_when_changed(self):
        settings = _FakeSettings("mpv")
        selected = player.apply_detected_players(settings, ["vlc"])
        self.assertEqual(selected, "vlc")
        self.assertEqual(settings.player_type, "vlc")
        self.assertIsNone(player.apply_detected_players(settings, ["vlc"]))

        custom = _FakeSettings("custom")
        self.assertIsNone(player.apply_detected_players(custom, ["mpv", "vlc"]))
        self.assertEqual(custom.player_type, "custom")

    def test_find_streamlink_uses_which(self):
        with mock.patch.object(player.shutil, "which", return_value="/bin/streamlink"):
            self.assertEqual(player.find_streamlink(), "/bin/streamlink")
        with mock.patch.object(player.shutil, "which", return_value=None):
            self.assertIsNone(player.find_streamlink())


if __name__ == "__main__":
    unittest.main()
