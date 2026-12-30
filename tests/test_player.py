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


class _CommandSettings:
    def __init__(self, quality="High", low_latency=True):
        self.quality = quality
        self.low_latency = low_latency

    def get_string(self, key):
        assert key == "stream-quality"
        return self.quality

    def get_boolean(self, key):
        assert key == "low-latency"
        return self.low_latency


class StreamlinkCommandTests(unittest.TestCase):
    def test_clip_uses_http_passthrough_without_low_latency(self):
        with mock.patch.object(player, "IS_FLATPAK", False):
            cmd = player.build_streamlink_command(
                _CommandSettings(),
                "https://clips.twitch.tv/clip",
                player_cmd="/usr/bin/mpv",
                is_vod=True,
                is_clip=True,
            )
        self.assertIn("--player-passthrough=hls,http", cmd)
        self.assertNotIn("--player-passthrough=hls", cmd)
        self.assertNotIn("--twitch-low-latency", cmd)

    def test_vod_and_live_passthrough_modes(self):
        with mock.patch.object(player, "IS_FLATPAK", False):
            vod_cmd = player.build_streamlink_command(
                _CommandSettings(),
                "https://twitch.tv/videos/1",
                player_cmd="/usr/bin/mpv",
                is_vod=True,
            )
            live_cmd = player.build_streamlink_command(
                _CommandSettings(),
                "https://twitch.tv/channel",
                player_cmd="/usr/bin/mpv",
                is_vod=False,
            )
        self.assertIn("--player-passthrough=hls", vod_cmd)
        self.assertNotIn("--player-passthrough=hls,http", vod_cmd)
        self.assertIn("--twitch-low-latency", live_cmd)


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
