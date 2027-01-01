"""Unit tests for core (non-GUI) Streamline modules."""

import argparse
import io
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gi.repository import GLib

from src.cache import JsonFile, read_bytes, write_bytes_atomic
from src.formatting import (
    calculate_uptime,
    format_date,
    format_duration,
)
from src.notifications import (
    filter_notifiable,
    should_notify,
    toggle_notification,
)
from src.streamers import StreamerService, parse_usernames


class FakeSettings:
    """Minimal Gio.Settings stand-in for streamer and CLI tests."""

    def __init__(self, streamers=None, booleans=None):
        self.values = {"streamers": list(streamers or [])}
        if booleans:
            self.values.update(booleans)

    def get_strv(self, key):
        return list(self.values.get(key, []))

    def get_boolean(self, key):
        return bool(self.values.get(key, False))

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


class LanguageDataTests(unittest.TestCase):
    def test_supported_languages_have_native_names(self):
        from src.discover.language_filter import LANGUAGE_NAMES, SUPPORTED_LANGUAGES

        codes = []
        for code, name, native in SUPPORTED_LANGUAGES:
            self.assertEqual(len(code), 2)
            self.assertTrue(name)
            self.assertTrue(native)
            self.assertEqual(LANGUAGE_NAMES[code], name)
            codes.append(code)
        self.assertEqual(len(codes), len(set(codes)))


class FormattingTests(unittest.TestCase):
    def test_format_duration(self):
        self.assertEqual(format_duration("1h23m45s"), "1h 23m")
        self.assertEqual(format_duration("45m10s"), "45m")
        self.assertEqual(format_duration("12s"), "12s")
        self.assertEqual(format_duration("weird"), "weird")


    def test_format_date_relative(self):
        now = datetime.now(UTC)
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
        old = datetime(now.year - 1, 7, 5, tzinfo=UTC)
        self.assertEqual(
            format_date(old.isoformat()), f"Jul 05, {now.year - 1}"
        )

    def test_calculate_uptime(self):
        start = datetime.now(UTC) - timedelta(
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


class NotificationTests(unittest.TestCase):
    @staticmethod
    def _settings(global_on=True, muted=None, notify=None, auto_refresh=True):
        return FakeSettings(
            booleans={
                "auto-refresh": auto_refresh,
                "live-notifications": global_on,
                "muted-streamers": list(muted or []),
                "notify-streamers": list(notify or []),
            }
        )

    def test_should_notify_global_on_uses_mutes(self):
        settings = self._settings(muted=["Alice"])
        self.assertFalse(should_notify(settings, "alice"))
        self.assertTrue(should_notify(settings, "bob"))

    def test_should_notify_global_off_uses_allow_list(self):
        settings = self._settings(global_on=False, notify=["Bob"])
        self.assertTrue(should_notify(settings, "bob"))
        self.assertFalse(should_notify(settings, "alice"))

    def test_filter_notifiable(self):
        settings = self._settings(muted=["Alice"])
        self.assertEqual(
            filter_notifiable(settings, ["alice", "Bob", "carol"]),
            ["Bob", "carol"],
        )
        settings = self._settings(global_on=False, notify=["Bob"])
        self.assertEqual(
            filter_notifiable(settings, ["alice", "Bob", "carol"]),
            ["Bob"],
        )

    def test_filter_notifiable_requires_auto_refresh(self):
        settings = self._settings(auto_refresh=False)
        self.assertEqual(
            filter_notifiable(settings, ["alice", "Bob"]),
            [],
        )

    def test_toggle_global_on(self):
        settings = self._settings()
        self.assertFalse(toggle_notification(settings, "Alice"))
        self.assertEqual(settings.values["muted-streamers"], ["alice"])
        self.assertEqual(settings.values["notify-streamers"], [])
        self.assertTrue(toggle_notification(settings, "Alice"))
        self.assertEqual(settings.values["muted-streamers"], [])

    def test_toggle_global_off(self):
        settings = self._settings(global_on=False)
        self.assertTrue(toggle_notification(settings, "Bob"))
        self.assertEqual(settings.values["notify-streamers"], ["bob"])
        self.assertEqual(settings.values["muted-streamers"], [])
        self.assertFalse(toggle_notification(settings, "Bob"))
        self.assertEqual(settings.values["notify-streamers"], [])

    def test_overrides_survive_global_changes(self):
        settings = self._settings()
        toggle_notification(settings, "Alice")  # mute Alice
        settings.set_value("live-notifications", GLib.Variant("b", False))
        toggle_notification(settings, "Bob")  # enable Bob while global is off
        settings.set_value("live-notifications", GLib.Variant("b", True))
        self.assertFalse(should_notify(settings, "alice"))
        self.assertTrue(should_notify(settings, "bob"))
        settings.set_value("live-notifications", GLib.Variant("b", False))
        self.assertFalse(should_notify(settings, "alice"))
        self.assertTrue(should_notify(settings, "bob"))


class StreamsCacheTests(unittest.TestCase):
    def _write_cache(self, path):
        JsonFile(path).write(
            {
                "timestamp": datetime.now(UTC).isoformat(),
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
                    "timestamp": datetime.now(UTC).isoformat(),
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
                    "timestamp": datetime.now(UTC).isoformat(),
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

    def test_user_cache_schema_roundtrip_and_legacy_flat_format(self):
        from src.twitch_cache import UserCache

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "users.json"
            cache = UserCache(path)
            cache.merge({"a": {"id": "1"}})
            self.assertEqual(UserCache(path).cache, {"a": {"id": "1"}})

            JsonFile(path).write({"schema": 999, "users": {"a": {"id": "1"}}})
            self.assertEqual(UserCache(path).cache, {})

            JsonFile(path).write({"a": {"id": "2"}})
            self.assertEqual(UserCache(path).cache, {"a": {"id": "2"}})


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
        api._request_with_auth = mock.Mock()
        return api

    def test_search_channels_parses_results_without_caching_users(self):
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
                        "broadcaster_language": "en",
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
                    "id": "123",
                    "login": "shroud",
                    "name": "shroud",
                    "game": "Valorant",
                    "title": "Ranked",
                    "live": True,
                    "started_at": "2026-01-01T00:00:00Z",
                    "profile_image_url": "https://img/avatar.png",
                    "language": "en",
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
        self.assertEqual(api._users.merged, [])

    def test_remember_user_caches_only_selected_user(self):
        api = self._api()
        api.remember_user(
            "Shroud",
            {
                "id": "123",
                "name": "shroud",
                "profile_image_url": "https://img/avatar.png",
                "unused": "ignored",
            },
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

    def test_top_games_parse_response(self):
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

    def test_category_streams_parse_and_paginate(self):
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
        self.assertEqual(
            kwargs["params"], [("game_id", "game1"), ("first", 10)]
        )
        self.assertEqual(api._users.merged, [])

        api._request_with_auth.return_value = FakeResponse(
            {"data": [], "pagination": {}}
        )
        next_streams, next_cursor = api.get_streams_by_game(
            "game1", limit=10, after="c1", languages=("de", "fr")
        )
        self.assertEqual(next_streams, [])
        self.assertIsNone(next_cursor)
        self.assertEqual(api._request_with_auth.call_count, 2)
        _args, kwargs = api._request_with_auth.call_args
        self.assertEqual(
            kwargs["params"],
            [
                ("game_id", "game1"),
                ("first", 10),
                ("after", "c1"),
                ("language", "de"),
                ("language", "fr"),
            ],
        )


class StreamBatchingTests(unittest.TestCase):
    class _Users:
        def __init__(self):
            self.cache = {}
            self.merge_calls = 0

        def merge(self, updates):
            self.merge_calls += 1
            self.cache.update(updates)

    def _api(self, online_logins):
        from src.api import TwitchAPI

        api = TwitchAPI.__new__(TwitchAPI)
        api._fetch_lock = threading.RLock()
        api._users = self._Users()
        api._streams = mock.Mock()
        api._streams.get.return_value = (None, 0)
        online_logins = set(online_logins)

        def request(_method, url, params=None, timeout=None):
            if url.endswith("/users"):
                data = [
                    {
                        "login": login,
                        "id": f"id-{login}",
                        "display_name": login.title(),
                        "profile_image_url": "https://img/avatar.png",
                    }
                    for _key, login in params
                ]
                return FakeResponse({"data": data})
            if url.endswith("/streams"):
                data = [
                    {
                        "user_id": f"id-{login}",
                        "user_login": login,
                        "user_name": login.title(),
                        "game_name": "Game",
                        "title": "Live",
                        "viewer_count": 10,
                        "started_at": "2026-01-01T00:00:00Z",
                        "thumbnail_url": "",
                    }
                    for _key, login in params
                    if login in online_logins
                ]
                return FakeResponse({"data": data})
            raise AssertionError(url)

        api._request_with_auth = mock.Mock(side_effect=request)
        return api

    def test_users_batches_over_100(self):
        api = self._api(set())
        logins = [f"user{i}" for i in range(250)]
        api.get_users(logins)
        self.assertEqual(api._request_with_auth.call_count, 3)
        batch_sizes = [
            len(call.kwargs["params"])
            for call in api._request_with_auth.call_args_list
        ]
        self.assertEqual(batch_sizes, [100, 100, 50])
        self.assertEqual(len(api._users.cache), 250)
        self.assertEqual(api._users.merge_calls, 1)

    def test_streams_fetch_batches_over_100_and_merges_results(self):
        online = {f"user{i}" for i in range(0, 250, 10)}
        api = self._api(online)
        logins = [f"user{i}" for i in range(250)]
        online_result, offline_result, info = api.get_streams(logins)
        self.assertEqual(api._request_with_auth.call_count, 6)
        stream_calls = [
            call
            for call in api._request_with_auth.call_args_list
            if call.args[1].endswith("/streams")
        ]
        self.assertEqual(
            [len(call.kwargs["params"]) for call in stream_calls],
            [100, 100, 50],
        )
        self.assertEqual(set(online_result), online)
        self.assertEqual(len(online_result), 25)
        self.assertEqual(len(offline_result), 225)
        self.assertEqual(set(info), online)
        self.assertFalse(set(online_result) & set(offline_result))
        self.assertEqual(api._users.merge_calls, 2)
        api._streams.save.assert_called_once()


class ClipApiTests(unittest.TestCase):
    @staticmethod
    def _api():
        from src.api import TwitchAPI

        api = TwitchAPI.__new__(TwitchAPI)
        api._fetch_lock = threading.RLock()
        api._users = mock.Mock()
        api._users.cache = {
            "shroud": {
                "id": "123",
                "name": "shroud",
                "profile_image_url": "https://img/avatar.png",
            }
        }
        api._request_with_auth = mock.Mock()
        return api

    def test_get_user_clips_parses_response(self):
        api = self._api()
        api._request_with_auth.return_value = FakeResponse(
            {
                "data": [
                    {
                        "id": "clip1",
                        "title": "Great play",
                        "url": "https://clips.twitch.tv/clip1",
                        "duration": 42.5,
                        "created_at": "2026-01-01T00:00:00Z",
                        "view_count": 1234,
                        "thumbnail_url": "https://img/clip.jpg",
                        "creator_name": "viewer",
                    },
                    {"title": "missing id"},
                    {
                        "id": "clip2",
                        "title": "More views",
                        "url": "https://clips.twitch.tv/clip2",
                        "duration": 20.0,
                        "created_at": "2025-12-31T00:00:00Z",
                        "view_count": 9999,
                        "thumbnail_url": "",
                        "creator_name": "viewer",
                    },
                ]
            }
        )
        clips = api.get_user_clips("shroud", limit=5)
        self.assertEqual(
            [clip["id"] for clip in clips],
            ["clip2", "clip1"],
        )
        self.assertEqual(
            clips[1],
            {
                "id": "clip1",
                "title": "Great play",
                "url": "https://clips.twitch.tv/clip1",
                "duration": 42.5,
                "created_at": "2026-01-01T00:00:00Z",
                "view_count": 1234,
                "thumbnail_url": "https://img/clip.jpg",
                "creator_name": "viewer",
            },
        )
        args, kwargs = api._request_with_auth.call_args
        self.assertTrue(args[1].endswith("/clips"))
        self.assertEqual(
            kwargs["params"], {"broadcaster_id": "123", "first": 5}
        )

    def test_get_user_clips_forwards_time_bounds(self):
        api = self._api()
        api._request_with_auth.return_value = FakeResponse({"data": []})
        api.get_user_clips(
            "shroud",
            limit=50,
            started_at="2026-01-01T00:00:00Z",
            ended_at="2026-01-08T00:00:00Z",
        )
        args, kwargs = api._request_with_auth.call_args
        self.assertTrue(args[1].endswith("/clips"))
        self.assertEqual(
            kwargs["params"],
            {
                "broadcaster_id": "123",
                "first": 50,
                "started_at": "2026-01-01T00:00:00Z",
                "ended_at": "2026-01-08T00:00:00Z",
            },
        )



class FakeDiscoverTwitch:
    def __init__(self):
        self.top_calls = []
        self.search_calls = []
        self.stream_calls = []
        self.games = [
            {"id": "1", "name": "One", "box_art_url": "a-{width}x{height}.jpg"},
            {"id": "2", "name": "Two", "box_art_url": "b-{width}x{height}.jpg"},
            {"id": "3", "name": "Three", "box_art_url": "c-{width}x{height}.jpg"},
        ]
        self.search_result = (
            [
                {
                    "id": "123",
                    "login": "shroud",
                    "name": "shroud",
                    "game": "Valorant",
                    "title": "Live",
                    "live": True,
                    "started_at": None,
                    "profile_image_url": "https://img/a.png",
                }
            ],
            "next",
        )
        self.stream_result = (
            [
                {
                    "login": "cellbit",
                    "name": "Cellbit",
                    "game": "Game",
                    "title": "Live",
                    "viewers": 10,
                    "started_at": None,
                    "thumbnail_url": "https://img/s.jpg",
                    "language": "en",
                    "live": True,
                }
            ],
            "c1",
        )

    def get_top_games(self, limit):
        self.top_calls.append(limit)
        return [dict(g) for g in self.games[:limit]]

    def search_channels(self, query, limit=20, after=None, live_only=False):
        self.search_calls.append((query, limit, after, live_only))
        return [dict(c) for c in self.search_result[0]], self.search_result[1]

    def get_streams_by_game(self, game_id, limit=20, after=None, languages=()):
        languages = tuple(languages)
        self.stream_calls.append((game_id, limit, after, languages))
        streams = [dict(s) for s in self.stream_result[0]]
        if languages:
            streams = [
                stream
                for stream in streams
                if stream.get("language") in languages
            ]
        return streams, self.stream_result[1]


class DiscoverServiceTests(unittest.TestCase):
    def test_top_games_disk_cache_and_force(self):
        from src.discover import DiscoverService

        with tempfile.TemporaryDirectory() as tmp:
            twitch = FakeDiscoverTwitch()
            service = DiscoverService(twitch, cache_dir=Path(tmp))
            games = service.get_top_games(limit=2)
            self.assertEqual([g["id"] for g in games], ["1", "2"])
            games[0]["name"] = "Mutated"
            self.assertEqual(service.get_top_games(limit=2)[0]["name"], "One")
            self.assertEqual(len(service.get_top_games(limit=1)), 1)
            self.assertEqual(twitch.top_calls, [2])

            other = FakeDiscoverTwitch()
            persisted = DiscoverService(other, cache_dir=Path(tmp))
            self.assertEqual(persisted.get_top_games(limit=2)[0]["name"], "One")
            self.assertEqual(other.top_calls, [])

            service.get_top_games(limit=2, force=True)
            self.assertEqual(twitch.top_calls, [2, 2])

    def test_search_cache_is_normalized_bounded_and_clearable(self):
        from src.discover import DiscoverService

        with tempfile.TemporaryDirectory() as tmp:
            twitch = FakeDiscoverTwitch()
            service = DiscoverService(twitch, cache_dir=Path(tmp))
            channels, cursor = service.search_channels("Shroud", limit=5)
            self.assertEqual(channels[0]["login"], "shroud")
            self.assertEqual(cursor, "next")
            self.assertEqual(len(twitch.search_calls), 1)

            channels[0]["login"] = "mutated"
            cached = service.cached_search("shroud", limit=5)
            self.assertEqual(cached[0][0]["login"], "shroud")
            service.search_channels("shroud", limit=5)
            self.assertEqual(len(twitch.search_calls), 1)

            service.search_channels("shroud", limit=5, force=True)
            self.assertEqual(len(twitch.search_calls), 2)
            service.clear_memory()
            service.search_channels("shroud", limit=5)
            self.assertEqual(len(twitch.search_calls), 3)

    def test_category_streams_disk_cache_pagination_and_force(self):
        from src.discover import DiscoverService

        with tempfile.TemporaryDirectory() as tmp:
            twitch = FakeDiscoverTwitch()
            service = DiscoverService(twitch, cache_dir=Path(tmp))
            streams, cursor = service.get_streams_by_game("game1", limit=10)
            self.assertEqual(streams[0]["login"], "cellbit")
            self.assertEqual(cursor, "c1")
            service.get_streams_by_game("game1", limit=10)
            self.assertEqual(len(twitch.stream_calls), 1)

            other = FakeDiscoverTwitch()
            persisted = DiscoverService(other, cache_dir=Path(tmp))
            self.assertEqual(
                persisted.get_streams_by_game("game1", limit=10)[0][0]["login"],
                "cellbit",
            )
            self.assertEqual(other.stream_calls, [])

            service.get_streams_by_game("game1", limit=10, after="c1")
            self.assertEqual(len(twitch.stream_calls), 2)
            service.get_streams_by_game("game1", limit=10, after="c1")
            self.assertEqual(len(twitch.stream_calls), 2)

            other2 = FakeDiscoverTwitch()
            persisted2 = DiscoverService(other2, cache_dir=Path(tmp))
            persisted2.get_streams_by_game("game1", limit=10, after="c1")
            self.assertEqual(other2.stream_calls, [])

            service.get_streams_by_game("game1", limit=10, force=True)
            self.assertEqual(len(twitch.stream_calls), 3)

    def test_category_streams_language_filter_and_cache(self):
        from src.discover import DiscoverService

        with tempfile.TemporaryDirectory() as tmp:
            twitch = FakeDiscoverTwitch()
            twitch.stream_result = (
                [
                    {
                        "login": "english",
                        "name": "English",
                        "game": "Game",
                        "title": "Live",
                        "viewers": 10,
                        "started_at": None,
                        "thumbnail_url": "",
                        "language": "en",
                        "live": True,
                    },
                    {
                        "login": "deutsch",
                        "name": "Deutsch",
                        "game": "Game",
                        "title": "Live",
                        "viewers": 5,
                        "started_at": None,
                        "thumbnail_url": "",
                        "language": "de",
                        "live": True,
                    },
                ],
                "c1",
            )
            service = DiscoverService(twitch, cache_dir=Path(tmp))

            streams, _ = service.get_streams_by_game(
                "game1", limit=10, languages=("de", "en")
            )
            self.assertEqual(
                [s["login"] for s in streams], ["english", "deutsch"]
            )
            self.assertEqual(len(twitch.stream_calls), 1)
            self.assertEqual(twitch.stream_calls[0][3], ("de", "en"))

            streams, _ = service.get_streams_by_game(
                "game1", limit=10, languages=("en",)
            )
            self.assertEqual([s["login"] for s in streams], ["english"])
            self.assertEqual(len(twitch.stream_calls), 2)
            self.assertEqual(twitch.stream_calls[-1][3], ("en",))

            service.get_streams_by_game(
                "game1", limit=10, languages=("en",)
            )
            self.assertEqual(len(twitch.stream_calls), 2)
            service.get_streams_by_game(
                "game1", limit=10, languages=("de", "en")
            )
            self.assertEqual(len(twitch.stream_calls), 2)
            service.get_streams_by_game(
                "game1", limit=10, languages=("de", "en")
            )
            self.assertEqual(len(twitch.stream_calls), 2)


class TtlCacheTests(unittest.TestCase):
    def test_memory_ttl_expiry_lru_and_invalidate(self):
        from src.cache import MemoryTtlCache

        now = [0.0]
        cache = MemoryTtlCache(ttl=10, max_entries=2, clock=lambda: now[0])
        cache.set("a", 1)
        cache.set("b", 2)
        self.assertEqual(cache.get("a"), 1)
        cache.set("c", 3)  # evicts "b"
        self.assertIsNone(cache.get("b"))
        self.assertEqual(cache.get("a"), 1)
        self.assertEqual(cache.get("c"), 3)
        now[0] = 10.0
        self.assertIsNone(cache.get("a"))
        cache.set("d", 4)
        cache.invalidate("d")
        self.assertIsNone(cache.get("d"))

    def test_json_ttl_cache_schema_and_invalidate(self):
        from src.cache import JsonTtlCache

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.json"
            cache = JsonTtlCache(path, 60)
            self.assertTrue(cache.set({"value": 1}))
            self.assertEqual(cache.get(), {"value": 1})
            stored = JsonFile(path).read()
            self.assertEqual(stored["schema"], 1)
            stored["schema"] = 999
            JsonFile(path).write(stored)
            self.assertIsNone(cache.get())
            cache.invalidate()
            self.assertFalse(path.exists())

    def test_json_ttl_cache_age(self):
        from src.cache import JsonTtlCache

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.json"
            cache = JsonTtlCache(path, 60)
            self.assertIsNone(cache.age())
            self.assertTrue(cache.set({"value": 1}))
            age = cache.age()
            self.assertIsNotNone(age)
            self.assertGreaterEqual(age, 0)
            self.assertLess(age, 60)
            stored = JsonFile(path).read()
            stored["schema"] = 999
            JsonFile(path).write(stored)
            self.assertIsNone(cache.age())

    def test_discover_category_cache_age_tracks_languages(self):
        from src.discover import DiscoverService

        with tempfile.TemporaryDirectory() as tmp:
            service = DiscoverService(cache_dir=Path(tmp))
            self.assertIsNone(service.category_cache_age("123"))
            payload = {"limit": 100, "pages": {}}
            service._category_cache("123", ("de", "en")).set(payload)
            age = service.category_cache_age("123", ("EN", "de"))
            self.assertIsNotNone(age)
            self.assertGreaterEqual(age, 0)
            self.assertIsNone(service.category_cache_age("123"))
            self.assertIsNone(service.category_cache_age("123", ("fr",)))


class ImageCacheTests(unittest.TestCase):
    def test_placeholder_url_detection(self):
        from src.image_cache import is_placeholder_url

        self.assertTrue(
            is_placeholder_url(
                "https://vod-secure.twitch.tv/_404/"
                "404_processing_%{width}x%{height}.png"
            )
        )
        self.assertFalse(
            is_placeholder_url("https://static-cdn.jtvnw.net/emote.png")
        )

    def test_cache_key_uses_resolved_url(self):
        from src import paths
        from src.image_cache import path_for

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(paths, "images_dir", return_value=Path(tmp)):
                first = path_for(
                    "https://img/{width}x{height}.png", 640, 360
                )
                second = path_for(
                    "https://img/{width}x{height}.png", 640, 360
                )
                other_size = path_for(
                    "https://img/{width}x{height}.png", 320, 180
                )
                other_url = path_for(
                    "https://img/other-{width}x{height}.png", 640, 360
                )
                fixed_a = path_for("https://img/avatar.png", 96, 96)
                fixed_b = path_for("https://img/avatar.png", 48, 48)
                self.assertEqual(first, second)
                self.assertNotEqual(first, other_size)
                self.assertNotEqual(first, other_url)
                self.assertEqual(fixed_a, fixed_b)
                self.assertEqual(first.suffix, ".png")
                self.assertEqual(first.parent, Path(tmp))

    def test_prune_removes_old_and_least_recent(self):
        import os
        from time import time

        from src import paths
        from src.image_cache import ImageCache

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "old.jpg"
            new = root / "new.jpg"
            old.write_bytes(b"x" * 10)
            new.write_bytes(b"y" * 10)
            old_time = time() - 1000
            os.utime(old, (old_time, old_time))
            cache = ImageCache(max_workers=1)
            with mock.patch.object(paths, "images_dir", return_value=root):
                self.assertEqual(
                    cache.prune(max_bytes=15, max_age_seconds=None), 1
                )
                self.assertFalse(old.exists())
                self.assertTrue(new.exists())

                old.write_bytes(b"x" * 10)
                os.utime(old, (old_time, old_time))
                self.assertEqual(
                    cache.prune(max_bytes=1000, max_age_seconds=100), 1
                )
                self.assertFalse(old.exists())


class ThumbnailCropTests(unittest.TestCase):
    def test_crop_to_aspect_preserves_native_resolution(self):
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        from src.image_cache import crop_to_aspect as _crop_to_aspect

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
