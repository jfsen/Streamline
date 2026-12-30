"""Unit tests for XDG path conventions (no display required)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import paths


class PathConventionTests(unittest.TestCase):
    def test_cache_dir_system_install_uses_app_id(self):
        with mock.patch.object(paths, "IS_FLATPAK", False), mock.patch.object(
            paths.GLib, "get_user_cache_dir", return_value="/tmp/cache"
        ):
            self.assertEqual(
                paths.cache_dir(), Path("/tmp/cache") / paths.APP_ID
            )

    def test_cache_dir_flatpak_uses_scoped_root(self):
        with mock.patch.object(paths, "IS_FLATPAK", True), mock.patch.object(
            paths.GLib, "get_user_cache_dir", return_value="/tmp/flatpak-cache"
        ):
            self.assertEqual(paths.cache_dir(), Path("/tmp/flatpak-cache"))

    def test_state_dir_follows_xdg_state_on_host(self):
        with mock.patch.object(paths, "IS_FLATPAK", False), mock.patch.object(
            paths.GLib, "get_user_state_dir", return_value="/tmp/state"
        ):
            self.assertEqual(
                paths.state_dir(), Path("/tmp/state") / paths.APP_ID
            )
            self.assertEqual(
                paths.log_file(),
                Path("/tmp/state") / paths.APP_ID / "streamline.log",
            )

    def test_clip_cache_path_varies_by_time_range(self):
        with mock.patch.object(
            paths, "cache_dir", return_value=Path("/tmp/cache")
        ):
            self.assertEqual(
                paths.clip_cache_path("shroud"),
                Path("/tmp/cache/clips/shroud.json"),
            )
            self.assertEqual(
                paths.clip_cache_path("shroud", "7d"),
                Path("/tmp/cache/clips/shroud-7d.json"),
            )

    def test_state_dir_stays_inside_flatpak_scope(self):
        with mock.patch.object(paths, "IS_FLATPAK", True), mock.patch.object(
            paths.GLib, "get_user_data_dir", return_value="/tmp/flatpak-data"
        ):
            self.assertEqual(
                paths.state_dir(), Path("/tmp/flatpak-data") / "state"
            )


if __name__ == "__main__":
    unittest.main()
