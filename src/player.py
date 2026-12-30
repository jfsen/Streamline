# player.py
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

"""Launches streams and VODs in an external player via streamlink.

The command-building and executable-discovery logic is exposed as pure
functions so the CLI and the GUI share one implementation.
"""

from __future__ import annotations

import gettext
import logging
import shlex
import shutil
import subprocess
import threading

from gi.repository import GLib

from .config import PLAYER_DISCOVERY_TIMEOUT_SECONDS, QUALITY_PRESETS
from .paths import IS_FLATPAK, STREAMLINK_CMD

_ = gettext.gettext
logger = logging.getLogger(__name__)

MAIN_PLAYERS = ("mpv", "vlc")
PLAYER_DISPLAY_NAMES = {"mpv": "MPV", "vlc": "VLC"}


def resolve_quality(settings) -> str:
    """Return the streamlink quality string from GSettings."""
    quality_key = settings.get_string("stream-quality")
    if quality_key == "Custom":
        return settings.get_string("custom-quality")
    return QUALITY_PRESETS.get(quality_key, QUALITY_PRESETS["High"])


def find_executable(name: str, is_flatpak: bool = IS_FLATPAK) -> str | None:
    """Find an executable on the host system (Flatpak-aware)."""
    if is_flatpak:
        try:
            result = subprocess.run(
                ["flatpak-spawn", "--host", "which", name],
                capture_output=True,
                text=True,
                timeout=PLAYER_DISCOVERY_TIMEOUT_SECONDS,
            )
            if result.returncode == 0:
                return result.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            logger.debug("flatpak-spawn which failed for %s", name)
        return None
    return shutil.which(name)


def detect_available_players(is_flatpak: bool = IS_FLATPAK) -> list[str]:
    """Return installed main media players in preference order."""
    return [
        name
        for name in MAIN_PLAYERS
        if find_executable(name, is_flatpak=is_flatpak)
    ]


def choose_player(current: str, available: list[str]) -> str:
    """Pick a usable player, preserving *current* when possible."""
    if current in available:
        return current
    if current not in MAIN_PLAYERS:
        return current
    for candidate in MAIN_PLAYERS:
        if candidate in available:
            return candidate
    return current


def apply_detected_players(settings, available: list[str]) -> str | None:
    """Switch to an installed player when the configured one is missing."""
    current = settings.get_string("player-type")
    selected = choose_player(current, available)
    if selected == current:
        return None
    settings.set_string("player-type", selected)
    return selected


def find_player_executable(settings) -> str | None:
    """Return the path to the configured media player, or None."""
    player_type = settings.get_string("player-type")
    if player_type == "custom":
        path = settings.get_string("custom-player-path")
        if not path:
            return None
        return find_executable(path)
    return find_executable(player_type)


def find_streamlink() -> str | None:
    """Return the Streamlink executable (bundled in Flatpak, PATH otherwise)."""
    return shutil.which(STREAMLINK_CMD[0])


def build_streamlink_command(
    settings,
    url: str,
    *,
    player_cmd: str,
    is_vod: bool = False,
    is_clip: bool = False,
    title: str | None = None,
) -> list[str]:
    """Build the streamlink argv for *url* using current player settings."""
    cmd = list(STREAMLINK_CMD)

    if is_clip:
        # Clips are HTTP streams; hand the signed URL directly to the player.
        cmd.append("--player-passthrough=hls,http")
    elif is_vod:
        # Enable HLS passthrough for proper seeking in VODs.
        cmd.append("--player-passthrough=hls")
    elif settings.get_boolean("low-latency"):
        cmd.append("--twitch-low-latency")

    quality = resolve_quality(settings)
    title = title or url

    cmd.extend(["--title", title])
    if IS_FLATPAK:
        # Player runs on the host, so use flatpak-spawn as the player
        # executable and pass the real player via --player-args.
        cmd.extend(
            [
                "--player",
                "flatpak-spawn",
                "--player-args",
                f"--host {shlex.quote(player_cmd)}",
            ]
        )
    else:
        cmd.extend(["--player", player_cmd])
    cmd.extend([url, quality])
    return cmd


class StreamPlayer:
    """Launches streams and VODs in an external media player via streamlink."""

    def __init__(self, window):
        self.window = window

    def play_content(self, url, is_vod=False, is_clip=False, display_name=None):
        """Play a stream or VOD in the background.

        Returns True once the launch request has been queued.  Player
        resolution, process spawning and output monitoring all happen on
        a worker thread; user-visible errors are delivered on the main
        loop via the window.
        """
        self.window.show_toast(_("Connecting..."), 1)
        settings = self.window.settings
        title = display_name or url

        def _worker():
            try:
                self._launch_and_monitor(
                    settings, url, is_vod, is_clip, title
                )
            except Exception:
                logger.exception("Error in stream player thread")
                GLib.idle_add(
                    self.window.show_toast, _("Stream playback failed"), 3
                )

        try:
            threading.Thread(
                target=_worker, daemon=True, name="stream-player"
            ).start()
            return True
        except Exception:
            logger.exception("Error starting playback thread")
            self.window.show_toast(_("Error starting playback"), 3)
            return False

    def _launch_and_monitor(self, settings, url, is_vod, is_clip, title):
        player_cmd = find_player_executable(settings)
        if not player_cmd:
            GLib.idle_add(self._show_missing_deps_error)
            return
        if find_streamlink() is None:
            GLib.idle_add(self._show_missing_streamlink_error)
            return

        cmd = build_streamlink_command(
            settings,
            url,
            player_cmd=player_cmd,
            is_vod=is_vod,
            is_clip=is_clip,
            title=title,
        )
        logger.debug("Running: %s", " ".join(cmd))
        try:
            process = subprocess.Popen(
                cmd,
                start_new_session=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except OSError:
            logger.exception("Error starting streamlink")
            GLib.idle_add(self.window.show_toast, _("Error starting playback"), 3)
            return

        stream_not_available = False
        if process.stdout is not None:
            for line in process.stdout:
                logger.debug("Streamlink: %s", line.strip())
                if "No playable streams found on this URL" in line:
                    stream_not_available = True
                    GLib.idle_add(
                        self.window.show_toast, _("Stream not available"), 3
                    )
                elif "Waiting for pre-roll ads to finish" in line:
                    GLib.idle_add(
                        self.window.show_toast,
                        _("Waiting for ads to finish..."),
                        3,
                    )

        returncode = process.wait()
        if returncode == 0:
            logger.info("Stream playback ended normally")
            return
        logger.warning("Process ended with code %s", returncode)
        if not stream_not_available:
            GLib.idle_add(self.window.show_toast, _("Stream playback failed"), 3)

    def _show_missing_deps_error(self):
        """Show error dialog for missing player dependencies (main thread)."""
        settings = self.window.settings
        player = settings.get_string("player-type")
        if player == "custom":
            path = settings.get_string("custom-player-path")
            if path:
                message = _(
                    "Could not find {path} on your system.\n"
                    "Check the path in Preferences → Player → Custom player executable."
                ).format(path=path)
            else:
                message = _(
                    "No custom player executable configured.\n"
                    "Set the path to your player in Preferences → Player → Custom player executable."
                )
        else:
            message = _(
                "Could not find {player} on your system.\n"
                "Please install it using your distribution's package manager:\n\n"
                "• Arch: sudo pacman -S {player}\n"
                "• Ubuntu/Debian: sudo apt install {player}\n"
                "• Fedora: sudo dnf install {player}"
            ).format(player=player)
        self.window.show_error_dialog(_("Missing Player"), message)
        return GLib.SOURCE_REMOVE

    def _show_missing_streamlink_error(self):
        """Show error dialog when Streamlink is unavailable (main thread)."""
        self.window.show_error_dialog(
            _("Missing Streamlink"),
            _(
                "Could not find Streamlink on your system.\n"
                "Install it with your package manager or with:\n\n"
                "  pip install streamlink\n\n"
                "The Flatpak build includes Streamlink automatically."
            ),
        )
        return GLib.SOURCE_REMOVE
