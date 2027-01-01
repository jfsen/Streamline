"""Unit tests for chat text/IRC/emote logic (no GUI/display required)."""

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.chat import third_party_emotes as tpe
from src.chat.irc_client import TwitchChat, _parse_badges, _parse_emotes
from src.chat.message_view import MessageCardBuilder, build_card_css
from src.chat.text_format import build_segments, clamp_color
from src.chat.third_party_emotes import ThirdPartyEmotes, _pick_7tv_file, build_trie


class TextFormatTests(unittest.TestCase):
    def test_build_segments_interleaves_text_and_emotes(self):
        segs = build_segments(
            "hi Kappa bye",
            [{"url": "u", "name": "Kappa", "source": "Twitch", "positions": [(3, 7)]}],
        )
        self.assertEqual(
            segs,
            [
                {"type": "text", "content": "hi "},
                {"type": "emote", "url": "u", "name": "Kappa", "source": "Twitch"},
                {"type": "text", "content": " bye"},
            ],
        )

    def test_build_segments_without_emotes(self):
        self.assertEqual(
            build_segments("hello", []), [{"type": "text", "content": "hello"}]
        )

    def test_build_segments_skips_overlaps(self):
        segs = build_segments(
            "abcd",
            [
                {
                    "url": "u1",
                    "name": "A",
                    "source": "S",
                    "positions": [(0, 2)],
                },
                {
                    "url": "u2",
                    "name": "B",
                    "source": "S",
                    "positions": [(1, 3)],
                },
            ],
        )
        self.assertEqual([s["type"] for s in segs], ["emote", "text"])
        self.assertEqual(segs[1]["content"], "d")

    def test_clamp_color(self):
        self.assertEqual(clamp_color("#101010", True), "#c6c6c6")
        self.assertEqual(clamp_color("#fefefe", False), "#474747")
        self.assertEqual(clamp_color("not-a-color", True), "not-a-color")


class IrcParseTests(unittest.TestCase):
    def setUp(self):
        self.chat = TwitchChat("channel", on_message=lambda msg: None)

    def test_parse_privmsg_tags_emotes_and_badges(self):
        line = (
            "@badge-info=subscriber/6;badges=subscriber/12,moderator/1;"
            "color=#FF0000;display-name=Some\\sUser;emotes=25:3-7;first-msg=1 "
            ":someuser!someuser@someuser.tmi.twitch.tv PRIVMSG #channel :hi Kappa bye"
        )
        msg = self.chat._parse_privmsg(line)
        self.assertEqual(msg["user"], "Some User")
        self.assertEqual(msg["color"], "#FF0000")
        self.assertTrue(msg["mod"])
        self.assertTrue(msg["first_msg"])
        self.assertFalse(msg["action"])
        self.assertEqual(msg["text"], "hi Kappa bye")
        self.assertEqual(len(msg["emotes"]), 1)
        emote = msg["emotes"][0]
        self.assertEqual(emote["name"], "Kappa")
        self.assertEqual(emote["positions"], [(3, 7)])
        self.assertEqual(
            emote["url"],
            "https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/1.0",
        )
        self.assertEqual(msg["badges"][0], ["Subscriber", "subscriber", 6])

    def test_parse_privmsg_action_offsets(self):
        raw_text = "\x01ACTION hi Kappa\x01"
        # Kappa occupies indices 11..15 in the wrapped text.
        line = (
            "@display-name=Me;emotes=25:11-15 "
            ":me!me@me.tmi.twitch.tv PRIVMSG #channel :" + raw_text
        )
        msg = self.chat._parse_privmsg(line)
        self.assertTrue(msg["action"])
        self.assertEqual(msg["text"], "hi Kappa")
        self.assertEqual(msg["emotes"][0]["positions"], [(3, 7)])

    def test_parse_privmsg_without_tags_falls_back_to_login(self):
        line = ":someuser!someuser@someuser.tmi.twitch.tv PRIVMSG #channel :hello"
        msg = self.chat._parse_privmsg(line)
        self.assertEqual(msg["user"], "someuser")
        self.assertEqual(msg["text"], "hello")
        self.assertEqual(msg["color"], "#9147ff")

    def test_parse_clearchat_timeout_and_ban(self):
        timeout = (
            "@ban-duration=60 :tmi.twitch.tv CLEARCHAT #channel :baduser"
        )
        msg = self.chat._parse_clearchat(timeout)
        self.assertTrue(msg["system"])
        self.assertIn("baduser", msg["text"])
        self.assertIn("1 minute", msg["text"])

        ban = ":tmi.twitch.tv CLEARCHAT #channel :baduser"
        msg = self.chat._parse_clearchat(ban)
        self.assertIn("was banned", msg["text"])

    def test_parse_usernotice_sub_and_raid(self):
        sub = (
            "@display-name=Alice;msg-id=sub;msg-param-sub-plan=1000 "
            ":tmi.twitch.tv USERNOTICE #channel"
        )
        msg = self.chat._parse_usernotice(sub)
        self.assertIn("Alice subscribed with Tier 1!", msg["text"])

        raid = (
            "@msg-id=raid;msg-param-viewerCount=abc;msg-param-displayName=Bob "
            ":tmi.twitch.tv USERNOTICE #channel"
        )
        msg = self.chat._parse_usernotice(raid)
        self.assertIn("Bob", msg["text"])

        small_raid = (
            "@msg-id=raid;msg-param-viewerCount=5;msg-param-displayName=Bob "
            ":tmi.twitch.tv USERNOTICE #channel"
        )
        self.assertIsNone(self.chat._parse_usernotice(small_raid))

    def test_parse_roomstate(self):
        line = (
            "@emote-only=0;followers-only=-1;r9k=1;slow=30;subs-only=0 "
            ":tmi.twitch.tv ROOMSTATE #channel"
        )
        state = self.chat._parse_roomstate(line)
        self.assertEqual(
            state,
            {"emote-only": 0, "followers-only": -1, "r9k": 1, "slow": 30, "subs-only": 0},
        )

    def test_malformed_tags_do_not_raise(self):
        self.assertEqual(_parse_emotes("bad:x-y/25:0-1", "ab")[0]["positions"], [(0, 1)])
        self.assertEqual(_parse_emotes("25:oops", "ab"), [])
        self.assertEqual(_parse_badges(""), [])

    def test_handle_line_ping_and_garbage(self):
        self.assertIsNone(self.chat._handle_line("just garbage"))
        self.assertIsNone(self.chat._handle_line("PING :tmi.twitch.tv"))


class CardCssTests(unittest.TestCase):
    def test_generated_card_css_parses(self):
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        for dark in (True, False):
            css = build_card_css(dark)
            self.assertIn(".msg-card", css)
            self.assertIn(".msg-card-alt.msg-card-broadcaster:hover", css)
            provider = Gtk.CssProvider()
            provider.load_from_data(css, -1)


class MessageRestyleTests(unittest.TestCase):
    def test_restyle_identity_reclamps_color_for_theme(self):
        class _Label:
            markup = None

            def set_markup(self, markup):
                self.markup = markup

        class _Identity:
            def __init__(self):
                self.label = _Label()
                self._identity_data = (self.label, "Alice", "#fefefe", False)

        builder = MessageCardBuilder.__new__(MessageCardBuilder)
        identity = _Identity()
        builder._dark = True
        builder.restyle_identity(identity)
        self.assertIn('foreground="#fefefe"', identity.label.markup)
        builder._dark = False
        builder.restyle_identity(identity)
        self.assertIn('foreground="#474747"', identity.label.markup)


class ScrollerCullingTests(unittest.TestCase):
    def test_is_culling_flag_and_context_manager(self):
        from src.chat.scroller import ChatScroller

        class _Adjustment:
            def connect(self, *_args):
                return 1

        class _ScrolledWindow:
            def get_vadjustment(self):
                return _Adjustment()

        class _Button:
            def set_visible(self, _visible):
                pass

        scroller = ChatScroller(_ScrolledWindow(), _Button())
        self.assertFalse(scroller.is_culling)
        with scroller.culling():
            self.assertTrue(scroller.is_culling)
        self.assertFalse(scroller.is_culling)

    def test_animator_tick_advances_frames(self):
        from src.chat.animator import EmoteAnimator

        class _Frames:
            def __len__(self):
                return 2

            def get_frame(self, idx):
                return f"texture-{idx}", 40

        class _Widget:
            def __init__(self):
                self.paintable = None

            def set_paintable(self, paintable):
                self.paintable = paintable

            def connect(self, *_args):
                return 1

            def handler_is_connected(self, _handler_id):
                return False

        class _Scroller:
            is_culling = False

            def viewport(self):
                return 0.0, 100.0

        animator = EmoteAnimator(_Scroller())
        widget = _Widget()
        animator.register("url", widget, _Frames())
        self.assertEqual(widget.paintable, "texture-0")
        self.assertTrue(animator._tick())
        self.assertEqual(widget.paintable, "texture-1")


class EmoteProviderTests(unittest.TestCase):
    def test_build_trie_and_find_longest(self):
        trie = build_trie(
            {
                "Kappa": {"url": "u1", "source": "S"},
                "Kappa2": {"url": "u2", "source": "S"},
            }
        )
        emotes = ThirdPartyEmotes(None)
        emotes._trie = trie
        found = emotes.find_emotes("hello Kappa2 world")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["name"], "Kappa2")
        self.assertEqual(found[0]["positions"], [(6, 11)])
        self.assertEqual(emotes.find_emotes("xKappa"), [])
        self.assertEqual(emotes.find_emotes("Kappa!"), [])

    def test_pick_7tv_file(self):
        files = [
            {"name": "a.webp", "frame_count": 40},
            {"name": "b.png", "static_name": "b_static.png", "frame_count": 0},
        ]
        self.assertEqual(_pick_7tv_file(files, True), "b_static.png")
        self.assertEqual(_pick_7tv_file(files, False), "a.webp")

    def test_load_merges_in_priority_order(self):
        def fake_fetch(source, identifier, url, parse_fn, prefer_static, is_global):
            return (
                {
                    "same": {
                        "url": f"{source}-{identifier}",
                        "source": source.upper(),
                    }
                },
                False,
            )

        with mock.patch.object(tpe, "_fetch_emotes", side_effect=fake_fetch):
            emotes = ThirdPartyEmotes("42")
            emotes.load()
        # Channels beat globals and BTTV beats 7TV beats FFZ.
        self.assertEqual(emotes._emotes["same"]["url"], "bttv-42")

    def test_emote_json_cache_roundtrip_and_old_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(tpe.paths, "emote_json_dir", return_value=Path(tmp)):
                tpe._save_cache("bttv", "global", {"Kappa": {"url": "u", "source": "BTTV"}})
                self.assertEqual(
                    tpe._load_cache("bttv", "global"),
                    {"Kappa": {"url": "u", "source": "BTTV"}},
                )
                # Old-format cache (plain URL strings) is rejected.
                tpe.JsonFile(tpe._cache_path("bttv", "global")).write(
                    {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "emotes": {"Kappa": "https://example/emote"},
                    }
                )
                self.assertIsNone(tpe._load_cache("bttv", "global"))


if __name__ == "__main__":
    unittest.main()
