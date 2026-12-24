"""Unit tests for core (non-GUI) Streamline modules."""

import argparse
import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.cache import JsonFile, read_bytes, write_bytes_atomic
from src.formatting import calculate_uptime, format_date, format_duration
from src.streamers import StreamerService, parse_usernames


class FakeSettings:
    """Minimal Gio.Settings stand-in for streamer and CLI tests."""

    def __init__(self, streamers=None):
        self.values = {"streamers": list(streamers or [])}

    def get_strv(self, key):
        return list(self.values.get(key, []))

    def set_value(self, key, variant):
        self.values[key] = variant.unpack()


class FakeApi:
    def __init__(self, users=None, error=None):
        self.user_cache = dict(users or {})
        self.error = error
        self.requests = []

    def get_users(self, logins):
        self.requests.append(list(logins))
        if self.error:
            raise self.error


class CacheTests(unittest.TestCase):
    def test_json_roundtrip_and_atomic_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "data.json"
            cache = JsonFile(path)
            self.assertIsNone(cache.read())
            self.assertTrue(cache.write({"a": 1}))
            self.assertEqual(cache.read(), {"a": 1})
            new = cache.update(lambda data: {**data, "b": 2})
            self.assertEqual(new, {"a": 1, "b": 2})
            self.assertEqual(cache.read(), {"a": 1, "b": 2})
            cache.delete()
            self.assertIsNone(cache.read())

    def test_corrupt_json_is_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertIsNone(JsonFile(path).read())

    def test_bytes_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "blob.bin"
            self.assertTrue(write_bytes_atomic(path, b"hello"))
            self.assertEqual(read_bytes(path), b"hello")
            self.assertIsNone(read_bytes(Path(tmp) / "missing.bin"))


class FormattingTests(unittest.TestCase):
    def test_format_duration(self):
        self.assertEqual(format_duration("1h23m45s"), "1h 23m")
        self.assertEqual(format_duration("45m10s"), "45m")
        self.assertEqual(format_duration("12s"), "12s")
        self.assertEqual(format_duration("weird"), "weird")

    def test_format_date_relative(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(
            format_date((now - timedelta(minutes=10, seconds=30)).isoformat()),
            "10m ago",
        )
        self.assertEqual(
            format_date((now - timedelta(hours=3, minutes=30)).isoformat()),
            "3h ago",
        )
        self.assertEqual(
            format_date((now - timedelta(days=2, hours=1)).isoformat()),
            "2d ago",
        )
        self.assertEqual(
            format_date((now - timedelta(days=14)).isoformat()), "2w ago"
        )

    def test_calculate_uptime(self):
        start = datetime.now(timezone.utc) - timedelta(
            hours=2, minutes=5, seconds=30
        )
        self.assertEqual(calculate_uptime(start.isoformat()), "2h 5m")


class StreamerServiceTests(unittest.TestCase):
    def test_parse_usernames_dedupes_and_lowercases(self):
        self.assertEqual(
            parse_usernames(" Shroud, Lirik\nshroud, , "), ["shroud", "lirik"]
        )

    def test_partition(self):
        settings = FakeSettings(["Existing"])
        service = StreamerService(settings)
        new, already = service.partition(["existing", "New", "new"])
        self.assertEqual(new, ["new"])
        self.assertEqual(already, ["Existing"])

    def test_follow_adds_valid_and_reports_invalid(self):
        settings = FakeSettings(["existing"])
        api = FakeApi({"newuser": {"id": "1", "name": "NewUser"}})
        service = StreamerService(settings, api)
        with mock.patch("src.streamers.update_streams_cache") as update_cache:
            outcome = service.follow(
                parse_usernames("newuser, existing, unknown")
            )
        self.assertEqual(outcome.added, ["newuser"])
        self.assertEqual(outcome.already, ["existing"])
        self.assertEqual(outcome.invalid, ["unknown"])
        self.assertFalse(outcome.api_failed)
        self.assertEqual(settings.values["streamers"], ["existing", "newuser"])
        update_cache.assert_called_once_with("newuser", add=True)

    def test_follow_network_failure_does_not_add(self):
        settings = FakeSettings([])
        api = FakeApi(error=RuntimeError("offline"))
        service = StreamerService(settings, api)
        with mock.patch("src.streamers.update_streams_cache") as update_cache:
            outcome = service.follow(["someone"])
        self.assertTrue(outcome.api_failed)
        self.assertEqual(outcome.added, [])
        self.assertEqual(settings.values["streamers"], [])
        update_cache.assert_not_called()

    def test_unfollow_updates_settings_and_cache(self):
        settings = FakeSettings(["a", "b"])
        service = StreamerService(settings)
        with mock.patch("src.streamers.update_streams_cache") as update_cache:
            removed, not_followed = service.unfollow(["A", "c"])
        self.assertEqual(removed, ["a"])
        self.assertEqual(not_followed, ["c"])
        self.assertEqual(settings.values["streamers"], ["b"])
        update_cache.assert_called_once_with("a", add=False)

    def test_validate_without_api_accepts_names(self):
        service = StreamerService(FakeSettings())
        self.assertEqual(service.validate(["x"]), (["x"], [], False))


class StreamsCacheTests(unittest.TestCase):
    def _write_cache(self, path):
        JsonFile(path).write(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "data": {"online": {"live": {"game": "G"}}, "offline": ["b", "c"]},
            }
        )

    def test_update_streams_cache_add_and_remove(self):
        from src import twitch_cache

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "streams.json"
            self._write_cache(path)
            with mock.patch.object(
                twitch_cache.paths, "streams_cache_path", return_value=path
            ):
                twitch_cache.update_streams_cache("aaa", add=True)
                data = JsonFile(path).read()
                self.assertEqual(data["data"]["offline"], ["aaa", "b", "c"])
                self.assertTrue(data["timestamp"])
                twitch_cache.update_streams_cache("live", add=False)
                data = JsonFile(path).read()
                self.assertNotIn("live", data["data"]["online"])
                twitch_cache.update_streams_cache("b", add=False)
                data = JsonFile(path).read()
                self.assertEqual(data["data"]["offline"], ["aaa", "c"])

    def test_mark_online_moves_streamer_and_records_info(self):
        from src.twitch_cache import StreamsCache

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "streams.json"
            JsonFile(path).write(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "data": {
                        "online": {"live": {"game": "G"}},
                        "offline": ["new", "other"],
                    },
                }
            )
            cache = StreamsCache(path)
            cache.mark_online(
                "new",
                {
                    "game": "New Game",
                    "title": "Title",
                    "viewers": 42,
                    "started_at": None,
                    "thumbnail_url": "",
                },
            )
            payload = JsonFile(path).read()["data"]
            self.assertNotIn("new", payload["offline"])
            self.assertIn("other", payload["offline"])
            self.assertEqual(payload["online"]["new"]["game"], "New Game")
            self.assertEqual(payload["online"]["new"]["viewers"], 42)

    def test_update_streams_cache_missing_file_is_noop(self):
        from src import twitch_cache

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.json"
            with mock.patch.object(
                twitch_cache.paths, "streams_cache_path", return_value=path
            ):
                twitch_cache.update_streams_cache("x", add=True)
            self.assertFalse(path.exists())


class TwitchApiCacheTests(unittest.TestCase):
    def test_filter_cached_streams_matches_follow_list(self):
        from src.twitch_cache import StreamsCache

        payload = {
            "online": {
                "live": {"game": "G"},
                "unfollowed": {"game": "X"},
            },
            "offline": ["b", "unfollowed_offline"],
        }
        online, offline, info = StreamsCache.filter_payload(
            payload, ["live", "b", "new"]
        )
        self.assertEqual(online, ["live"])
        self.assertEqual(offline, ["b", "new"])
        self.assertEqual(info, {"live": {"game": "G"}})

    def test_save_streams_cache_preserves_concurrent_additions(self):
        from src.twitch_cache import StreamsCache

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "streams.json"
            cache = StreamsCache(path)
            JsonFile(path).write(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "data": {"online": {}, "offline": ["added_mid_fetch"]},
                }
            )
            cache.save(
                {"online": {}, "offline": ["fetched_offline"]},
                snapshot_usernames=["fetched_offline"],
            )
            payload = JsonFile(path).read()["data"]
            self.assertIn("added_mid_fetch", payload["offline"])
            self.assertIn("fetched_offline", payload["offline"])

    def test_user_cache_copy_on_write(self):
        from src.twitch_cache import UserCache

        with tempfile.TemporaryDirectory() as tmp:
            cache = UserCache(Path(tmp) / "users.json")
            self.assertEqual(cache.cache, {})
            cache.merge({"a": {"id": "1", "name": "A"}})
            snapshot = cache.cache
            cache.merge({"a": {"profile_image_url": "u"}, "b": {"id": "2"}})
            self.assertNotIn("profile_image_url", snapshot["a"])
            self.assertEqual(cache.cache["a"]["profile_image_url"], "u")
            self.assertIn("b", cache.cache)


class FakeDiscoverUsers:
    def __init__(self):
        self.merged = []

    def merge(self, updates):
        self.merged.append({key: dict(value) for key, value in updates.items()})


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class DiscoverApiTests(unittest.TestCase):
    def _api(self):
        from src.api import TwitchAPI

        api = TwitchAPI.__new__(TwitchAPI)
        api.client_id = "client"
        api._fetch_lock = threading.RLock()
        api._users = FakeDiscoverUsers()
        api._top_games_cache = None
        api._game_streams_cache = {}
        api._request_with_auth = mock.Mock()
        return api

    def test_search_channels_parses_results_and_merges_users(self):
        api = self._api()
        api._request_with_auth.return_value = FakeResponse(
            {
                "data": [
                    {
                        "id": "123",
                        "broadcaster_login": "shroud",
                        "display_name": "shroud",
                        "game_name": "Valorant",
                        "title": "Ranked",
                        "is_live": True,
                        "started_at": "2026-01-01T00:00:00Z",
                        "thumbnail_url": "https://img/avatar.png",
                    },
                    {"display_name": "Missing login"},
                ],
                "pagination": {"cursor": "next"},
            }
        )
        channels, cursor = api.search_channels(
            "shroud", limit=5, after="prev", live_only=True
        )
        self.assertEqual(
            channels,
            [
                {
                    "login": "shroud",
                    "name": "shroud",
                    "game": "Valorant",
                    "title": "Ranked",
                    "live": True,
                    "started_at": "2026-01-01T00:00:00Z",
                    "thumbnail_url": "https://img/avatar.png",
                }
            ],
        )
        self.assertEqual(cursor, "next")
        args, kwargs = api._request_with_auth.call_args
        self.assertEqual(args[0], "GET")
        self.assertTrue(args[1].endswith("/search/channels"))
        self.assertEqual(
            kwargs["params"],
            [
                ("query", "shroud"),
                ("first", 5),
                ("live_only", "true"),
                ("after", "prev"),
            ],
        )
        self.assertEqual(
            api._users.merged,
            [
                {
                    "shroud": {
                        "id": "123",
                        "name": "shroud",
                        "profile_image_url": "https://img/avatar.png",
                    }
                }
            ],
        )

    def test_top_games_are_cached_and_force_refreshes(self):
        api = self._api()
        api._request_with_auth.return_value = FakeResponse(
            {
                "data": [
                    {
                        "id": "1",
                        "name": "Game One",
                        "box_art_url": "art-{width}x{height}.jpg",
                    },
                    {"name": "Missing id"},
                ]
            }
        )
        games = api.get_top_games(limit=5)
        self.assertEqual(
            games,
            [
                {
                    "id": "1",
                    "name": "Game One",
                    "box_art_url": "art-{width}x{height}.jpg",
                }
            ],
        )
        args, kwargs = api._request_with_auth.call_args
        self.assertTrue(args[1].endswith("/games/top"))
        self.assertEqual(kwargs["params"], {"first": 5})

        games[0]["name"] = "Mutated"
        self.assertEqual(api.get_top_games(limit=5)[0]["name"], "Game One")
        self.assertEqual(len(api.get_top_games(limit=1)), 1)
        self.assertEqual(api._request_with_auth.call_count, 1)

        api._request_with_auth.return_value = FakeResponse(
            {"data": [{"id": "2", "name": "Two", "box_art_url": ""}]}
        )
        api.get_top_games(limit=10)
        self.assertEqual(api._request_with_auth.call_count, 2)
        api.get_top_games(limit=10, force=True)
        self.assertEqual(api._request_with_auth.call_count, 3)

    def test_category_streams_parse_cache_and_paginate(self):
        api = self._api()
        api._request_with_auth.return_value = FakeResponse(
            {
                "data": [
                    {
                        "user_id": "999",
                        "user_login": "cellbit",
                        "user_name": "Cellbit",
                        "game_name": "Game",
                        "title": "Live now",
                        "viewer_count": 1234,
                        "started_at": "2026-01-01T01:00:00Z",
                        "thumbnail_url": "https://img/stream.jpg",
                        "language": "pt",
                    }
                ],
                "pagination": {"cursor": "c1"},
            }
        )
        streams, cursor = api.get_streams_by_game("game1", limit=10)
        self.assertEqual(
            streams,
            [
                {
                    "login": "cellbit",
                    "name": "Cellbit",
                    "game": "Game",
                    "title": "Live now",
                    "viewers": 1234,
                    "started_at": "2026-01-01T01:00:00Z",
                    "thumbnail_url": "https://img/stream.jpg",
                    "language": "pt",
                    "live": True,
                }
            ],
        )
        self.assertEqual(cursor, "c1")
        args, kwargs = api._request_with_auth.call_args
        self.assertTrue(args[1].endswith("/streams"))
        self.assertEqual(kwargs["params"], {"game_id": "game1", "first": 10})
        self.assertEqual(
            api._users.merged,
            [{"cellbit": {"id": "999", "name": "Cellbit"}}],
        )

        cached_streams, cached_cursor = api.get_streams_by_game("game1", limit=10)
        self.assertEqual(cached_streams, streams)
        self.assertEqual(cached_cursor, "c1")
        self.assertEqual(api._request_with_auth.call_count, 1)

        api._request_with_auth.return_value = FakeResponse(
            {"data": [], "pagination": {}}
        )
        next_streams, next_cursor = api.get_streams_by_game(
            "game1", limit=10, after="c1"
        )
        self.assertEqual(next_streams, [])
        self.assertIsNone(next_cursor)
        self.assertEqual(api._request_with_auth.call_count, 2)

        api.get_streams_by_game("game1", limit=10, force=True)
        self.assertEqual(api._request_with_auth.call_count, 3)


class ThumbnailCropTests(unittest.TestCase):
    def test_crop_to_aspect_preserves_native_resolution(self):
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        from src.thumbnails import _crop_to_aspect

        with tempfile.TemporaryDirectory() as tmp:
            for source_size in ((40, 30), (30, 40), (50, 50)):
                path = Path(tmp) / f"{source_size[0]}x{source_size[1]}.png"
                pixbuf = GdkPixbuf.Pixbuf.new(
                    GdkPixbuf.Colorspace.RGB, True, 8, *source_size
                )
                pixbuf.fill(0x336699FF)
                pixbuf.savev(str(path), "png", [], [])

                portrait = _crop_to_aspect(path, 54, 72)
                self.assertAlmostEqual(
                    portrait.get_width() / portrait.get_height(),
                    54 / 72,
                    delta=0.05,
                )
                self.assertGreaterEqual(
                    portrait.get_height(), min(source_size[1], 30)
                )
                square = _crop_to_aspect(path, 1, 1)
                self.assertEqual(square.get_width(), square.get_height())


class CliTests(unittest.TestCase):
    def _handler(self, settings=None):
        from src.cli import CliHandler

        settings = settings or FakeSettings()
        with mock.patch("src.cli.Gio.Settings.new", return_value=settings):
            return CliHandler("5.0.0"), settings

    def test_help_and_version_exit_zero(self):
        handler, _ = self._handler()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(
                handler.parse_and_handle(["streamline", "--version"]), 0
            )
        with redirect_stdout(io.StringIO()):
            self.assertEqual(handler.parse_and_handle(["streamline", "--help"]), 0)

    def test_parse_error_exits_two(self):
        handler, _ = self._handler()
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                handler.parse_and_handle(["streamline", "play", "--nope"]), 2
            )

    def test_username_shortcut_rewrite(self):
        handler, _ = self._handler()
        self.assertEqual(
            handler._normalize_argv(["streamline", "shroud"]),
            ["streamline", "play", "shroud"],
        )
        self.assertEqual(
            handler._normalize_argv(["streamline", "status"]),
            ["streamline", "status"],
        )

    def test_gapplication_service_flag_reaches_gui(self):
        from src import main as main_module

        captured = {}

        class FakeApp:
            def __init__(self, version):
                captured["version"] = version

            def run(self, argv):
                captured["argv"] = list(argv)
                return 0

        fake_app_module = type(sys)("src.app")
        fake_app_module.StreamlineApplication = FakeApp
        with mock.patch.dict(sys.modules, {"src.app": fake_app_module}), mock.patch.object(
            sys, "argv", ["streamline", "--gapplication-service"]
        ):
            code = main_module.main("5.0.0")
        self.assertEqual(code, 0)
        self.assertEqual(captured["argv"], ["streamline", "--gapplication-service"])

    def test_cli_unfollow_updates_cache(self):
        handler, settings = self._handler(FakeSettings(["old"]))
        with mock.patch("src.cli.StreamerService") as service_cls:
            service = service_cls.return_value
            service.unfollow.return_value = (["old"], [])
            with redirect_stdout(io.StringIO()):
                code = handler._handle_unfollow(
                    argparse.Namespace(usernames="old")
                )
        self.assertEqual(code, 0)
        service_cls.assert_called_once_with(settings)
        service.unfollow.assert_called_once_with(["old"])


if __name__ == "__main__":
    unittest.main()
