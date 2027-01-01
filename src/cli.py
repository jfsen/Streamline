# cli.py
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

"""CLI command handlers for Streamline.

Provides headless play, follow/unfollow, and status commands.  This
module must not import GTK or Adw so the CLI works without a display.
"""

import argparse
import gettext
import json
import logging
import shutil
import subprocess
import sys
from collections.abc import Callable
from typing import Any

from gi.repository import Gio

from .api import TwitchAPI
from .credentials_loader import load_twitch_credentials
from .paths import APP_ID
from .player import build_streamlink_command, find_player_executable
from .streamers import StreamerService, parse_usernames

_ = gettext.gettext
logger = logging.getLogger(__name__)

#: Keyword arguments passed straight to ``add_argument`` for one option.
_ArgSpec = dict[str, Any]
#: A subcommand: name, help text, argument list, handler.
_SubcommandSpec = tuple[str, str, list[tuple[str, _ArgSpec]], Callable[..., Any]]


class CliHandler:
    """Parses CLI arguments and dispatches to the appropriate subcommand.

    Each handler returns an exit code (0 = success, non-zero = failure).
    """

    def __init__(self, version):
        self.version = version
        self.settings = Gio.Settings.new(APP_ID)

    # ── Argument parsing ──────────────────────────────────────

    def parse_and_handle(self, argv):
        """Parse CLI args and dispatch to the correct handler.

        Returns the process exit code.  Returns ``None`` when no CLI
        command was detected.
        """
        argv = self._normalize_argv(argv)
        parser = self._build_parser()
        try:
            args = parser.parse_args(argv[1:])
        except SystemExit as exc:
            code = exc.code
            if isinstance(code, int):
                return code
            return 0 if code is None else 2

        if args.command is None:
            return None
        return args.func(args)

    def _subcommand_definitions(self) -> tuple[_SubcommandSpec, ...]:
        """Single source of truth for subcommand names, args and handlers."""
        usernames_help = _(
            "Comma-separated Twitch usernames (e.g. shroud,lirik)"
        )
        return (
            (
                "play",
                _("Play a stream"),
                [("username", {"help": _("Twitch username to watch")})],
                self._handle_play,
            ),
            (
                "follow",
                _("Follow one or more streamers"),
                [("usernames", {"help": usernames_help})],
                self._handle_follow,
            ),
            (
                "unfollow",
                _("Unfollow one or more streamers"),
                [("usernames", {"help": usernames_help})],
                self._handle_unfollow,
            ),
            (
                "status",
                _("Show status of followed streamers"),
                [
                    (
                        "--json",
                        {
                            "action": "store_true",
                            "dest": "json_output",
                            "help": _(
                                "Output in machine-parseable JSON format"
                            ),
                        },
                    )
                ],
                self._handle_status,
            ),
        )

    def _normalize_argv(self, argv):
        """Rewrite ``streamline USERNAME`` to ``streamline play USERNAME``."""
        argv = list(argv)
        commands = {name for name, *_rest in self._subcommand_definitions()}
        if (
            len(argv) >= 2
            and not argv[1].startswith("-")
            and argv[1] not in commands
        ):
            return [argv[0], "play", *argv[1:]]
        return argv

    def _build_parser(self):
        parser = argparse.ArgumentParser(
            prog="streamline",
            description=_("Watch Twitch streams in your local media player."),
            epilog=_(
                "Shortcut:  streamline USERNAME  "
                "(equivalent to 'streamline play USERNAME')"
            ),
        )
        parser.add_argument(
            "-V", "--version", action="version", version=f"streamline {self.version}"
        )
        parser.add_argument(
            "-d",
            "--debug",
            action="store_true",
            help=_("Enable debug logging"),
        )
        sub = parser.add_subparsers(dest="command", title=_("commands"))
        for name, help_text, args, handler in self._subcommand_definitions():
            command_parser = sub.add_parser(name, help=help_text)
            for arg_name, kwargs in args:
                command_parser.add_argument(arg_name, **kwargs)
            command_parser.set_defaults(func=handler)
        return parser

    # ── Helpers ──────────────────────────────────────────────

    @staticmethod
    def _err(msg, code=1):
        print(msg, file=sys.stderr)
        return code

    @staticmethod
    def _credentials_help():
        return _(
            "Twitch API credentials not configured.\n"
            "Copy src/credentials.example.py to src/credentials.py "
            "and fill in your Client ID and Client Secret."
        )

    def _init_api(self):
        client_id, client_secret = load_twitch_credentials()
        if not client_id or not client_secret:
            return None
        return TwitchAPI(client_id, client_secret)

    # ── play ──────────────────────────────────────────────────

    def _handle_play(self, args):
        username = args.username.strip().lstrip("#").lower()
        if not username:
            return self._err(_("No username provided."))

        player_cmd = find_player_executable(self.settings)
        if not player_cmd:
            player = self.settings.get_string("player-type")
            if player == "custom":
                path = self.settings.get_string("custom-player-path")
                if path:
                    msg = _("Could not find {} on your system.").format(path)
                else:
                    msg = _("No custom player executable configured.")
            else:
                msg = _(
                    "Could not find {} on your system. Please install it."
                ).format(player)
            return self._err(msg)

        cmd = build_streamlink_command(
            self.settings,
            f"https://www.twitch.tv/{username}",
            player_cmd=player_cmd,
            is_vod=False,
            title=f"Streamline - {username}",
        )

        print(_("Starting stream: {}").format(username))
        try:
            subprocess.Popen(
                cmd,
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            return self._err(
                _("Streamlink not found. Please install it:\n  pip install streamlink")
            )
        return 0

    # ── follow ────────────────────────────────────────────────

    def _handle_follow(self, args):
        names = parse_usernames(args.usernames)
        if not names:
            return self._err(_("No usernames provided."))

        api = self._init_api()
        if api is None:
            return self._err(self._credentials_help())

        service = StreamerService(self.settings, api)
        outcome = service.follow(names)
        if outcome.api_failed:
            return self._err(
                _("Could not reach the Twitch API. Check your internet connection.")
            )

        if outcome.added:
            print(_("Followed: {}").format(", ".join(outcome.added)))
        if outcome.already:
            print(_("Already followed: {}").format(", ".join(outcome.already)))
        if outcome.invalid:
            print(
                _("Not found on Twitch: {}").format(", ".join(outcome.invalid)),
                file=sys.stderr,
            )
        if not outcome.added and not outcome.already and outcome.invalid:
            return 1
        return 0

    # ── unfollow ──────────────────────────────────────────────

    def _handle_unfollow(self, args):
        names = parse_usernames(args.usernames)
        if not names:
            return self._err(_("No usernames provided."))

        service = StreamerService(self.settings)
        removed, not_followed = service.unfollow(names)
        if removed:
            print(_("Unfollowed: {}").format(", ".join(removed)))
        if not_followed:
            print(
                _("Not currently followed: {}").format(", ".join(not_followed)),
                file=sys.stderr,
            )
        return 0

    # ── status ────────────────────────────────────────────────

    def _handle_status(self, args):
        current = StreamerService(self.settings).streamers()
        if not current:
            if args.json_output:
                print(json.dumps({"online": [], "offline": []}))
            else:
                print(_("No streamers followed yet."))
            return 0

        api = self._init_api()
        if api is None:
            return self._err(self._credentials_help())

        try:
            online_usernames, offline_usernames, streamer_info = api.get_streams(
                current
            )
        except Exception as exc:
            logger.debug("Status fetch failed: %s", exc)
            return self._err(
                _("Could not reach the Twitch API. Check your internet connection.")
            )

        online_usernames = sorted(online_usernames)
        if args.json_output:
            self._print_status_json(
                online_usernames, offline_usernames, streamer_info, api
            )
        else:
            self._print_status_human(
                online_usernames, offline_usernames, streamer_info, api
            )
        return 0

    @staticmethod
    def _print_status_human(online, offline, info, api):
        """Print a human-friendly status table."""
        bold = "\033[1m" if sys.stdout.isatty() else ""
        reset = "\033[0m" if sys.stdout.isatty() else ""

        if online:
            print(f"{bold}  {_('ONLINE')}{reset}")
            for username in online:
                display = api.user_cache.get(username, {}).get("name", username)
                data = info.get(username, {})
                game = data.get("game", "")
                viewers = data.get("viewers", 0)
                parts = [display]
                if game:
                    parts.append(f"▶ {game}")
                if viewers:
                    parts.append(f"👤 {viewers:,}")
                print("  " + "  •  ".join(parts))
            print()

        if offline:
            print(f"{bold}  {_('OFFLINE')}{reset}")
            names = [
                api.user_cache.get(u, {}).get("name", u) for u in sorted(offline)
            ]
            if names:
                term_width = shutil.get_terminal_size((80, 24)).columns
                col_width = max(len(n) for n in names) + 3
                ncols = max(1, (term_width - 2) // col_width)
                for i in range(0, len(names), ncols):
                    row = names[i : i + ncols]
                    line = "  " + "".join(n.ljust(col_width) for n in row)
                    print(line.rstrip())
            print()

        total = len(online) + len(offline)
        print(
            _("Total: {} online, {} offline (of {} followed)").format(
                len(online), len(offline), total
            )
        )

    @staticmethod
    def _print_status_json(online, offline, info, api):
        """Print status as JSON for scripting."""
        online_data = []
        for username in online:
            entry = {
                "username": username,
                "display_name": api.user_cache.get(username, {}).get(
                    "name", username
                ),
            }
            data = info.get(username, {})
            for key in ("game", "title", "viewers"):
                if key in data:
                    entry[key] = data[key]
            online_data.append(entry)

        offline_data = [
            {
                "username": username,
                "display_name": api.user_cache.get(username, {}).get(
                    "name", username
                ),
            }
            for username in sorted(offline)
        ]
        print(json.dumps({"online": online_data, "offline": offline_data}, indent=2))
