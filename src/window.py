# window.py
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

"""Main window — streamer list, navigation, chat, and VOD pages."""

from __future__ import annotations

import gettext
import logging

import gi

gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")

import requests
from gi.repository import Adw, Gio, GLib, Gtk

from .api import TwitchAPI
from .auto_refresh import AutoRefresher
from .backup import add_backup_import_filters, restore_backup_file
from .cache import clear_directory
from .chat.config import ChatOptions
from .clip_page import ClipPage
from .config import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    MIN_HEIGHT,
    MIN_WIDTH,
    SEARCH_MAX_WIDTH,
)
from .credentials_loader import load_twitch_credentials
from .dialogs import StreamlineDialogs
from .discover_page import CategoryPage, DiscoverPage
from .discover_service import DiscoverService
from .image_cache import image_cache
from .paths import APP_ID, cache_dir
from .player import (
    MAIN_PLAYERS,
    PLAYER_DISPLAY_NAMES,
    StreamPlayer,
    apply_detected_players,
    detect_available_players,
)
from .preferences import StreamlinePreferences
from .streamers import FollowOutcome, StreamerService, parse_usernames
from .streamer_list import StreamerRowManager
from .tasks import run_in_background
from .theme import ThemeManager
from .vod_page import VODPage
from .widgets import open_uri_in_browser

_ = gettext.gettext
logger = logging.getLogger(__name__)


@Gtk.Template(resource_path="/org/jfsen/Streamline/window.ui")
class StreamlineWindow(Adw.ApplicationWindow):
    """Main application window — streamer list, navigation, chat, and VODs."""

    __gtype_name__ = "StreamlineWindow"

    refresh_button = Gtk.Template.Child()
    pinned_group = Gtk.Template.Child()
    online_group = Gtk.Template.Child()
    offline_group = Gtk.Template.Child()
    search_empty_group = Gtk.Template.Child()
    toast_overlay = Gtk.Template.Child()
    discover_button = Gtk.Template.Child()
    streamer_search_revealer = Gtk.Template.Child()
    streamer_search_entry = Gtk.Template.Child()
    streamer_search_clamp = Gtk.Template.Child()
    main_stack = Gtk.Template.Child()
    streamer_scroll = Gtk.Template.Child()
    welcome_page = Gtk.Template.Child()
    welcome_discover_button = Gtk.Template.Child()
    welcome_restore_button = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.settings = Gio.Settings.new(APP_ID)
        self.twitch: TwitchAPI | None = None
        self.discover_service = DiscoverService()
        self._known_streamers = list(self.settings.get_strv("streamers"))
        self._startup_complete = False
        self._refresh_in_progress = False

        # Stored fetch data so preference changes can rebuild rows offline.
        self.last_online: list[str] = []
        self.last_info: dict = {}
        self.has_stream_data = False

        # ── Settings / theme / streamer reactions ───────────
        self.theme_manager = ThemeManager(self, self.settings)
        self.theme_manager.apply()
        self._settings_handlers = [
            self.settings.connect("changed::theme", self._on_theme_changed),
            self.settings.connect(
                "changed::show-profile-pictures", self._on_row_pref_changed
            ),
            self.settings.connect(
                "changed::show-stream-thumbnails", self._on_row_pref_changed
            ),
            self.settings.connect("changed::streamers", self._on_streamers_changed),
            self.settings.connect(
                "changed::pinned-streamers", self._on_pinned_changed
            ),
        ]

        self._streamer_service = StreamerService(self.settings)
        self._auto_refresher = AutoRefresher(self)

        # ── Window geometry ─────────────────────────────────
        self.set_size_request(MIN_WIDTH, MIN_HEIGHT)
        self.set_default_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)

        self.dialogs = StreamlineDialogs(self)

        # ── Streamer lists ──────────────────────────────────
        self.pinned_list = Gtk.ListBox()
        self.pinned_list.add_css_class("boxed-list")
        self.pinned_list.add_css_class("streamer-list")
        self.pinned_list.set_selection_mode(Gtk.SelectionMode.NONE)

        self.online_list = Gtk.ListBox()
        self.online_list.add_css_class("boxed-list")
        self.online_list.add_css_class("streamer-list")
        self.online_list.set_selection_mode(Gtk.SelectionMode.NONE)

        self.offline_list = Gtk.ListBox()
        self.offline_list.add_css_class("boxed-list")
        self.offline_list.add_css_class("streamer-list")
        self.offline_list.set_selection_mode(Gtk.SelectionMode.NONE)

        # Must be created before adding lists to groups, because it inserts
        # custom headers as each group's first child.
        self.row_manager = StreamerRowManager(self)
        self.pinned_group.add(self.pinned_list)
        self.online_group.add(self.online_list)
        self.offline_group.add(self.offline_list)

        self.player = StreamPlayer(self)

        self.refresh_button.connect("clicked", self.on_refresh_button_clicked)
        self.discover_button.connect("clicked", self.show_discover_page)
        self.welcome_discover_button.connect("clicked", self.show_discover_page)
        self.welcome_restore_button.connect(
            "clicked", self._on_welcome_restore_clicked
        )
        self._welcome_button_size_group = Gtk.SizeGroup.new(
            Gtk.SizeGroupMode.HORIZONTAL
        )
        self._welcome_button_size_group.add_widget(self.welcome_discover_button)
        self._welcome_button_size_group.add_widget(self.welcome_restore_button)
        self.streamer_search_clamp.set_maximum_size(SEARCH_MAX_WIDTH)
        self.streamer_search_entry.connect(
            "search-changed", self._on_streamer_search_changed
        )
        self.streamer_search_entry.connect(
            "stop-search", self._on_streamer_search_stop
        )

        # ── Navigation ──────────────────────────────────────
        self.navigation_view = Adw.NavigationView()
        self.navigation_view.connect(
            "popped", self._on_navigation_page_popped
        )
        self.main_content = self.get_content()
        self.set_content(self.navigation_view)

        self.main_page = Adw.NavigationPage(
            title=_("Streamline"), child=self.main_content
        )
        self.navigation_view.add(self.main_page)
        self._preferences = None
        self._active_chats: dict[str, object] = {}

        self.connect("close-request", self._on_close_request)
        self._update_main_stack()

        # Deferred heavy work — runs after the first frame paints.
        GLib.idle_add(self._complete_startup, priority=GLib.PRIORITY_LOW)

    # ── Settings-backed properties ───────────────────────────

    @property
    def all_streamers(self) -> list[str]:
        """Followed streamers, read from GSettings (authoritative)."""
        return list(self.settings.get_strv("streamers"))

    @property
    def show_profile_pictures(self) -> bool:
        return self.settings.get_boolean("show-profile-pictures")

    @property
    def show_stream_thumbnails(self) -> bool:
        return self.settings.get_boolean("show-stream-thumbnails")

    @property
    def pinned_streamers(self) -> list[str]:
        return list(self.settings.get_strv("pinned-streamers"))

    def is_pinned(self, streamer: str) -> bool:
        lower = streamer.lower()
        return any(s.lower() == lower for s in self.pinned_streamers)

    def toggle_pin(self, streamer: str) -> None:
        # The row may move between sections; drop focus so GTK does not
        # scroll the moved row (e.g. to the bottom of the offline list)
        # into view.
        self.set_focus(None)
        lower = streamer.lower()
        pinned = self.pinned_streamers
        if any(s.lower() == lower for s in pinned):
            pinned = [s for s in pinned if s.lower() != lower]
        else:
            pinned.append(lower)
        self.settings.set_value(
            "pinned-streamers", GLib.Variant("as", sorted(set(pinned)))
        )

    # ── Startup ──────────────────────────────────────────────

    def _complete_startup(self):
        """Finish initialization that can wait until the window is on screen."""
        if self._startup_complete:
            return GLib.SOURCE_REMOVE
        self._startup_complete = True

        self._init_twitch_api()
        if not self.twitch:
            self.update_action_rows([], {})
        self._auto_refresher.start()
        self._run_cache_maintenance()
        self._detect_media_player()
        return GLib.SOURCE_REMOVE

    def _detect_media_player(self):
        """Detect installed mpv/VLC and fall back if the selected one is missing."""
        if self.settings.get_string("player-type") not in MAIN_PLAYERS:
            return
        run_in_background(
            detect_available_players,
            on_done=self._apply_detected_players,
            on_error=lambda exc: logger.debug(
                "Media player detection failed: %s", exc
            ),
            name="player-detect",
        )

    def _apply_detected_players(self, available):
        selected = apply_detected_players(self.settings, available)
        if selected is None:
            return
        logger.info("Selected installed media player: %s", selected)
        self.show_toast(
            _("Media player set to {}").format(
                PLAYER_DISPLAY_NAMES.get(selected, selected)
            ),
            4,
        )

    def _run_cache_maintenance(self):
        try:
            image_cache.prune()
            self.discover_service.prune()
        except Exception:
            logger.debug("Cache maintenance failed", exc_info=True)

    def _init_twitch_api(self):
        """Initialize the Twitch API and show cached data immediately."""
        client_id, client_secret = load_twitch_credentials()
        if not client_id or not client_secret:
            logger.warning("Twitch API not configured — client ID or secret missing")
            return
        try:
            self.twitch = TwitchAPI(client_id, client_secret)
            self.discover_service.twitch = self.twitch
            logger.info("Twitch API initialized")
        except Exception:
            logger.exception("Failed to initialize Twitch API")
            self.twitch = None
            self.discover_service.twitch = None
            return

        self._streamer_service.api = self.twitch

        cached_data, _cooldown = self.twitch.get_cached_streams()
        if cached_data is not None:
            self.has_stream_data = True
            self.update_action_rows(
                list(cached_data["online"].keys()),
                cached_data["online"],
            )
        else:
            self.update_action_rows([], {})

        if self.all_streamers:
            self._background_fetch_streams()

    # ── Fetching ─────────────────────────────────────────────

    def _background_fetch_streams(self):
        api = self.twitch
        if api is None:
            return
        streamers = self.all_streamers
        if not streamers:
            return
        run_in_background(
            lambda: api.get_streams(streamers),
            on_done=self._on_streams_fetched,
            on_error=self._on_initial_fetch_error,
            name="initial-fetch",
        )

    def _on_streams_fetched(self, result):
        online, offline, info = result
        self.has_stream_data = True
        self.update_action_rows(online, info)
        self.start_avatar_downloads(online, offline)

    def _on_initial_fetch_error(self, exc: BaseException):
        logger.error("Initial stream fetch failed: %s", exc)
        self._show_fetch_error(exc)

    def _update_main_stack(self) -> None:
        """Show the welcome screen until at least one streamer is followed."""
        has_streamers = bool(self.all_streamers)
        if has_streamers:
            self.main_stack.set_visible_child(self.streamer_scroll)
        else:
            self.main_stack.set_visible_child(self.welcome_page)
            self.streamer_search_revealer.set_reveal_child(False)
        self.refresh_button.set_visible(has_streamers)

    def on_refresh_button_clicked(self, _button=None):
        """Refresh streamer data in a background thread."""
        if not self.twitch:
            self.show_toast(_("API not available"))
            return
        if not self.all_streamers:
            return
        if self._refresh_in_progress:
            return

        _cached, seconds_until_refresh = self.twitch.get_cached_streams()
        if seconds_until_refresh > 0:
            self.show_toast(
                _("Please wait {}s before refreshing").format(seconds_until_refresh)
            )
            return

        self._refresh_in_progress = True
        self.refresh_button.set_sensitive(False)
        api = self.twitch
        streamers = self.all_streamers
        run_in_background(
            lambda: api.get_streams(streamers),
            on_done=self._on_refresh_complete,
            on_error=self._on_refresh_error,
            name="streams-refresh",
        )

    def _on_refresh_complete(self, result):
        self._refresh_in_progress = False
        self.refresh_button.set_sensitive(True)
        self.has_stream_data = True
        self.show_toast(_("Stream data refreshed"))
        online, offline, info = result
        self.update_action_rows(online, info)
        self.start_avatar_downloads(online, offline)

    def _on_refresh_error(self, exc: BaseException):
        logger.error("Stream refresh failed: %s", exc)
        self._refresh_in_progress = False
        self.refresh_button.set_sensitive(True)
        if self.twitch is not None:
            self.twitch.invalidate_streams_cache()
        self._show_fetch_error(exc)

    def _show_fetch_error(self, error):
        """Show an appropriate error dialog for a fetch failure (main thread)."""
        if isinstance(error, requests.ConnectionError):
            self.show_error_dialog(
                _("Connection Error"),
                _(
                    "Could not fetch streamer data. "
                    "Please check your internet connection."
                ),
            )
        elif isinstance(error, requests.HTTPError):
            status = error.response.status_code if error.response is not None else None
            if status == 401:
                self.show_error_dialog(
                    _("Authentication Error"),
                    _(
                        "API authentication failed (HTTP 401). "
                        "Check your Twitch Client ID and Client Secret in credentials.py."
                    ),
                )
            elif status == 429:
                self.show_error_dialog(
                    _("API Rate Limit"),
                    _(
                        "API rate limit reached. "
                        "Please wait a few minutes before refreshing again."
                    ),
                )
            else:
                self.show_error_dialog(
                    _("API Error"),
                    _("HTTP error {} occurred while fetching streamer data.").format(
                        status
                    ),
                )
        else:
            self.show_error_dialog(
                _("API Error"),
                _("Failed to fetch streamer data: {}").format(str(error)[:100]),
            )

    # ── Row management ───────────────────────────────────────

    def update_action_rows(self, online_streamers, streamer_info):
        """Update the online and offline streamer lists.

        Reconciles the fetched data against the current follow list so a
        streamer added/removed while a fetch was in flight is never
        dropped from the view.  The offline list is derived from the
        current follow list minus the online list.
        """
        current = self.all_streamers
        current_lower = {s.lower(): s for s in current}
        info_by_lower = {k.lower(): v for k, v in streamer_info.items()}
        online = [s for s in online_streamers if s.lower() in current_lower]
        online_lower = {s.lower() for s in online}
        offline = [s for s in current if s.lower() not in online_lower]
        info = {s: info_by_lower.get(s.lower(), {}) for s in online}
        self.last_online = list(online)
        self.last_info = info
        self.row_manager.update_rows(online, offline, info)

    def _on_row_pref_changed(self, _settings, _key):
        """Rebuild rows when a preference affecting row rendering changes."""
        self._refresh_rows_from_cache()

    def _on_pinned_changed(self, _settings, _key):
        self._refresh_rows_from_cache()

    def _refresh_rows_from_cache(self):
        current = self.all_streamers
        online_set = {s.lower() for s in self.last_online}
        online = [s for s in current if s.lower() in online_set]
        offline = [s for s in current if s.lower() not in online_set]
        if online or offline:
            self.row_manager.update_rows(online, offline, self.last_info)
            self.start_avatar_downloads(online, offline)

    def start_avatar_downloads(self, online, offline):
        """Kick off background avatar downloads for uncached streamers."""
        if not self.show_profile_pictures or self.twitch is None:
            return
        if not online and not offline:
            return
        self.twitch.download_avatars_background(
            online + offline, self.row_manager.set_avatar
        )

    # ── Browser ──────────────────────────────────────────────

    def open_stream_in_browser(self, streamer):
        open_uri_in_browser(
            self, f"https://twitch.tv/{streamer}", description="stream"
        )

    def show_error_dialog(self, heading, message):
        self.dialogs.show_error_dialog(heading, message)

    # ── Follow / unfollow ────────────────────────────────────

    def unfollow_streamer(self, streamer):
        if streamer in self.all_streamers:
            self.dialogs.show_unfollow_dialog(streamer, self._handle_unfollow)

    def _handle_unfollow(self, dialog, _response, streamer):
        removed, _ = self._streamer_service.unfollow([streamer])
        if removed:
            logger.info("Unfollowed %s", streamer)

    def follow_streamer(self, *args):
        self.dialogs.show_follow_dialog(self._handle_follow)

    def _handle_follow(self, username):
        names = parse_usernames(username)
        if names:
            self.follow_usernames(names)

    def follow_usernames(self, usernames, notify=True, on_done=None):
        """Follow *usernames*, validating against the API off the main thread.

        ``on_done(outcome)`` is invoked on the main thread with a
        ``FollowOutcome``.  When *notify* is true, a toast summarises the
        result in the main window.
        """
        new, already = self._streamer_service.partition(usernames)
        if not new:
            self._finish_follow(FollowOutcome(already=already), notify, on_done)
            return

        service = self._streamer_service

        def _work():
            return service.validate(new)

        def _validated(result):
            valid, invalid, failed = result
            if failed:
                outcome = FollowOutcome(
                    already=already, invalid=invalid, api_failed=True
                )
            else:
                added = service.commit_follow(valid)
                outcome = FollowOutcome(
                    added=added, already=already, invalid=invalid
                )
            self._finish_follow(outcome, notify, on_done)

        def _failed(exc):
            logger.warning("Follow validation failed: %s", exc)
            self._finish_follow(
                FollowOutcome(already=already, api_failed=True), notify, on_done
            )

        run_in_background(_work, on_done=_validated, on_error=_failed, name="follow")

    def _finish_follow(self, outcome: FollowOutcome, notify: bool, on_done):
        if on_done is not None:
            on_done(outcome)
        if not notify:
            return
        if outcome.api_failed:
            self.show_toast(_("Could not reach the Twitch API"), 4)
            return

        parts = []
        if outcome.added:
            if len(outcome.added) == 1:
                parts.append(_("Added {}").format(outcome.added[0]))
            else:
                parts.append(_("Added {} streamers").format(len(outcome.added)))
        if outcome.invalid:
            if len(outcome.invalid) == 1:
                parts.append(_("'{}' is invalid").format(outcome.invalid[0]))
            else:
                parts.append(_("{} invalid names").format(len(outcome.invalid)))
        if outcome.already and not parts:
            if len(outcome.already) == 1:
                parts.append(_("Already following {}").format(outcome.already[0]))
            else:
                parts.append(_("Already following"))
        if parts:
            self.show_toast(" · ".join(parts), 4)

    def _on_streamers_changed(self, settings, key):
        """Sync the UI when the streamer list changes (CLI or follow ops)."""
        self._update_main_stack()
        new_list = list(settings.get_strv(key))
        old_list = self._known_streamers
        old_map = {s.lower(): s for s in old_list}
        new_map = {s.lower(): s for s in new_list}
        added = [s for s in new_list if s.lower() not in old_map]
        removed = [s for s in old_list if s.lower() not in new_map]
        self._known_streamers = new_list
        if not added and not removed:
            return

        for name in removed:
            self.row_manager.remove_streamer_row(name)
            lower = name.lower()
            self.last_online = [
                s for s in self.last_online if s.lower() != lower
            ]
            self.last_info.pop(name, None)
            logger.info("Removed streamer (external): %s", name)
        for name in added:
            self.row_manager.add_new_streamer(name)
            logger.info("Added streamer (external): %s", name)
        if added:
            self.start_avatar_downloads([], added)
        if removed:
            removed_lower = {name.lower() for name in removed}
            pinned = self.pinned_streamers
            kept = [s for s in pinned if s.lower() not in removed_lower]
            if len(kept) != len(pinned):
                self.settings.set_value(
                    "pinned-streamers", GLib.Variant("as", kept)
                )

    # ── Quick play ───────────────────────────────────────────

    def show_streamer_search(self, *args):
        """Reveal and focus the follow-list search entry."""
        if not self.all_streamers:
            return
        for _ in range(16):
            if self.navigation_view.get_visible_page() is self.main_page:
                break
            self.navigation_view.pop()
        self.streamer_search_revealer.set_reveal_child(True)
        self.streamer_search_entry.grab_focus()
        self.streamer_search_entry.select_region(
            0, len(self.streamer_search_entry.get_text())
        )

    def _on_streamer_search_changed(self, entry):
        self.row_manager.set_filter(entry.get_text())

    def _on_streamer_search_stop(self, entry):
        entry.set_text("")
        self.streamer_search_revealer.set_reveal_child(False)

    def quick_play(self, *args):
        self.dialogs.show_quick_play_dialog(self._handle_quick_play)

    def _handle_quick_play(self, username):
        name = username.strip().lower()
        if name:
            self.player.play_content(
                f"twitch.tv/{name}", is_vod=False, title=name
            )

    # ── Preferences / shortcuts ──────────────────────────────

    def _on_welcome_restore_clicked(self, _button):
        dialog = Gtk.FileChooserNative.new(
            title=_("Import Backup"),
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
            accept_label=_("Import"),
            cancel_label=_("Cancel"),
        )
        add_backup_import_filters(dialog)
        dialog.connect("response", self._on_welcome_restore_response)
        dialog.show()

    def _on_welcome_restore_response(self, dialog, response):
        if response == Gtk.ResponseType.ACCEPT:
            gfile = dialog.get_file()
            file_path = gfile.get_path() if gfile is not None else None
            if file_path is None:
                self.show_toast(_("Error importing file"))
            else:
                try:
                    names, is_backup = restore_backup_file(
                        self.settings, file_path
                    )
                except OSError as exc:
                    logger.exception("Error importing file")
                    self.show_toast(
                        _("Error importing file: {}").format(str(exc))
                    )
                except ValueError:
                    self.show_toast(_("Invalid backup file"))
                else:
                    if is_backup:
                        self.show_toast(_("Backup restored"))
                    if names:
                        self.follow_usernames(names, notify=True)
                    elif not is_backup:
                        self.show_toast(_("No streamer names found in file"))
        dialog.destroy()

    def show_preferences(self, *args):
        if not self._preferences:
            prefs = StreamlinePreferences(self)
            prefs.connect("closed", self._on_preferences_closed)
            self._preferences = prefs
        self._preferences.present(self)

    def _on_preferences_closed(self, dialog):
        dialog.cleanup()
        self._preferences = None

    def show_shortcuts(self, *args):
        dialog = Adw.ShortcutsDialog()

        app_section = Adw.ShortcutsSection(title=_("Application"))
        app_section.add(Adw.ShortcutsItem.new(_("Preferences"), "<primary>comma"))
        app_section.add(Adw.ShortcutsItem.new(_("Show Shortcuts"), "<primary>question"))
        app_section.add(Adw.ShortcutsItem.new(_("Quit"), "<primary>q"))
        dialog.add(app_section)

        stream_section = Adw.ShortcutsSection(title=_("Stream Management"))
        stream_section.add(Adw.ShortcutsItem.new(_("Follow"), "<primary>n"))
        stream_section.add(
            Adw.ShortcutsItem.new(_("Search Streamers"), "<primary>f")
        )
        stream_section.add(Adw.ShortcutsItem.new(_("Quick Play"), "<primary>p"))
        stream_section.add(Adw.ShortcutsItem.new(_("Discover"), "<primary>d"))
        try:
            refresh_item = Adw.ShortcutsItem.new(_("Refresh Streams"), "<primary>r")
            refresh_item.set_property("accelerator2", "F5")
            stream_section.add(refresh_item)
        except (AttributeError, TypeError):
            stream_section.add(
                Adw.ShortcutsItem.new(_("Refresh Streams"), "<primary>r")
            )
            stream_section.add(Adw.ShortcutsItem.new(_("Refresh Streams"), "F5"))
        dialog.add(stream_section)
        dialog.present(self)

    def show_toast(self, text, timeout=2):
        """Show a toast notification on the currently visible page."""
        visible = None
        try:
            visible = self.navigation_view.get_visible_page()
        except AttributeError:
            pass
        if (
            visible is not None
            and visible is not self.main_page
            and hasattr(visible, "show_toast")
        ):
            visible.show_toast(text, timeout)
            return
        toast = Adw.Toast.new(text)
        toast.set_timeout(timeout)
        self.toast_overlay.add_toast(toast)

    # ── Discover ─────────────────────────────────────────────

    @staticmethod
    def _release_page(page) -> None:
        for attr in ("cleanup", "_cleanup"):
            cleanup = getattr(page, attr, None)
            if callable(cleanup):
                try:
                    cleanup()
                except Exception:
                    logger.debug("Page cleanup failed", exc_info=True)
                break

    def _on_navigation_page_popped(self, _view, page) -> None:
        self._release_page(page)
        for key, value in list(self._active_chats.items()):
            if value is page:
                del self._active_chats[key]

    def _cleanup_navigation_pages(self) -> None:
        try:
            stack = self.navigation_view.get_navigation_stack()
        except AttributeError:
            return
        pages = [stack.get_item(i) for i in range(stack.get_n_items())]
        for page in pages:
            self._release_page(page)

    def _find_discover_page(self):
        """Return the Discover page already in the navigation stack, if any."""
        try:
            stack = self.navigation_view.get_navigation_stack()
        except AttributeError:
            return None
        for index in range(stack.get_n_items()):
            page = stack.get_item(index)
            if isinstance(page, DiscoverPage):
                return page
        return None

    def show_discover_page(self, *args):
        existing = self._find_discover_page()
        if existing is not None:
            if self.navigation_view.get_visible_page() is not existing:
                self.navigation_view.pop_to_page(existing)
            return
        logger.info("Opening Discover page")
        self.navigation_view.push(
            DiscoverPage(self, self.discover_service, self.player)
        )

    def show_category_page(self, game_id, game_name):
        logger.info("Opening category page for %s", game_name)
        self.navigation_view.push(
            CategoryPage(
                self, game_id, game_name, self.discover_service, self.player
            )
        )

    def set_followed(
        self, login, follow, on_done=None, stream_info=None, user_info=None
    ):
        """Follow/unfollow *login* from a secondary page (no dialog)."""
        if follow:
            if user_info and self.twitch is not None:
                self.twitch.remember_user(login, user_info)

            def _done(outcome):
                if (
                    stream_info
                    and stream_info.get("live")
                    and (outcome.added or outcome.already)
                ):
                    self._apply_known_stream_info(login, stream_info)
                if on_done is not None:
                    on_done(outcome)

            self.follow_usernames([login], notify=False, on_done=_done)
            return
        outcome = FollowOutcome()
        removed, _ = self._streamer_service.unfollow([login])
        if removed:
            logger.info("Unfollowed %s", login)
        if on_done is not None:
            on_done(outcome)

    def _apply_known_stream_info(self, login, info):
        """Place a freshly followed live streamer in the online list."""
        current = self.all_streamers
        matched = next(
            (s for s in current if s.lower() == login.lower()), None
        )
        if matched is None:
            return

        row_info = {
            "game": info.get("game") or _("Unknown"),
            "title": info.get("title") or "",
            "viewers": info.get("viewers", _("N/A")),
            "started_at": info.get("started_at"),
            "thumbnail_url": info.get("thumbnail_url", ""),
        }
        online = [
            s for s in self.last_online if s.lower() != matched.lower()
        ] + [matched]
        info_map = {
            s: v
            for s, v in self.last_info.items()
            if s.lower() != matched.lower()
        }
        info_map[matched] = row_info
        self.update_action_rows(online, info_map)
        self.start_avatar_downloads([matched], [])
        if self.twitch is not None:
            self.twitch.remember_live_stream(matched, row_info)

    def clear_caches(self):
        """Clear all cached API, Discover and image data."""
        if self.twitch is not None:
            self.twitch.clear_caches()
        self.discover_service.clear_memory()
        clear_directory(cache_dir())
        image_cache.clear_memory()
        logger.info("Caches cleared")

    # ── VODs ─────────────────────────────────────────────────

    def show_vods_page(self, streamer):
        logger.info("Opening VOD page for %s", streamer)
        page = VODPage(
            self, streamer, self._display_name(streamer), self.twitch, self.player
        )
        self.navigation_view.push(page)

    def show_clips_page(self, streamer):
        logger.info("Opening clips page for %s", streamer)
        page = ClipPage(
            self, streamer, self._display_name(streamer), self.twitch, self.player
        )
        self.navigation_view.push(page)

    # ── Chat ─────────────────────────────────────────────────

    def _display_name(self, streamer: str) -> str:
        if self.twitch is not None:
            return self.twitch.user_cache.get(streamer, {}).get("name", streamer)
        return streamer

    def _chat_options(self) -> ChatOptions:
        s = self.settings
        return ChatOptions(
            alternating_bg=s.get_boolean("chat-alternating-background"),
            disable_emote_animations=s.get_boolean("chat-disable-emote-animations"),
            theme=s.get_string("theme"),
            highlight_first_msg=s.get_boolean("chat-highlight-first-msg"),
            highlight_mod=s.get_boolean("chat-highlight-mod"),
            highlight_vip=s.get_boolean("chat-highlight-vip"),
            highlight_partner=s.get_boolean("chat-highlight-partner"),
            highlight_broadcaster=s.get_boolean("chat-highlight-broadcaster"),
        )

    def has_chat(self, streamer: str) -> bool:
        return streamer in self._active_chats

    def _present_existing_chat(self, existing) -> None:
        if isinstance(existing, Adw.NavigationPage):
            visible = None
            try:
                visible = self.navigation_view.get_visible_page()
            except AttributeError:
                pass
            if existing is visible:
                return
            pages = []
            try:
                stack = self.navigation_view.get_navigation_stack()
                pages = [
                    stack.get_item(i) for i in range(stack.get_n_items())
                ]
            except AttributeError:
                pass
            if existing in pages:
                self.navigation_view.pop_to_page(existing)
            else:
                self.navigation_view.push(existing)
        elif hasattr(existing, "present"):
            existing.present()

    def show_chat_page(self, streamer):
        """Show chat for *streamer*, reusing an existing chat if open."""
        existing = self._active_chats.get(streamer)
        if existing is not None:
            self._present_existing_chat(existing)
            return

        logger.info("Opening chat page for %s", streamer)
        from .chat.page import ChatPage

        page = ChatPage(
            self,
            streamer,
            display_name=self._display_name(streamer),
            options=self._chat_options(),
            twitch=self.twitch,
            enable_detach=True,
        )
        self._active_chats[streamer] = page
        self.navigation_view.push(page)

    def _open_chat_window(self, streamer, overlay: bool):
        existing = self._active_chats.get(streamer)
        if existing is not None:
            self._present_existing_chat(existing)
            return

        label = "overlay" if overlay else "popup"
        logger.info("Opening chat %s for %s", label, streamer)
        from .chat.chat_window import ChatWindow

        window = ChatWindow(
            twitch=self.twitch,
            streamer=streamer,
            display_name=self._display_name(streamer),
            options=self._chat_options(),
            transient_for=self,
            overlay=overlay,
        )
        window.connect("close-request", self._on_chat_window_close, streamer)
        self._active_chats[streamer] = window
        window.present()

    def _on_chat_window_close(self, window, streamer):
        if self._active_chats.get(streamer) is window:
            del self._active_chats[streamer]
        return False

    def show_chat_popup(self, streamer):
        self._open_chat_window(streamer, overlay=False)

    def show_chat_overlay(self, streamer):
        self._open_chat_window(streamer, overlay=True)

    def detach_chat(self, streamer):
        """Replace the inline chat page with a detached window."""
        self._active_chats.pop(streamer, None)
        self._open_chat_window(streamer, overlay=False)
        self.navigation_view.pop()

    # ── Shutdown ─────────────────────────────────────────────

    def _on_theme_changed(self, _settings, _key):
        self.theme_manager.apply()

    def _on_close_request(self, _window):
        self._auto_refresher.stop()
        self.row_manager.shutdown()
        self._cleanup_navigation_pages()
        if self._preferences is not None:
            try:
                self._preferences.cleanup()
            except Exception:
                pass
            self._preferences = None
        for chat in list(self._active_chats.values()):
            self._release_page(chat)
            if isinstance(chat, Gtk.Window):
                try:
                    chat.close()
                except Exception:
                    pass
        self._active_chats.clear()
        for handler_id in self._settings_handlers:
            try:
                if self.settings.handler_is_connected(handler_id):
                    self.settings.disconnect(handler_id)
            except (TypeError, ValueError):
                pass
        self._settings_handlers = []
        return False
