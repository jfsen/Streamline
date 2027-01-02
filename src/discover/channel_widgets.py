# channel_widgets.py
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

"""Discover-specific rows, stream cards, follow button and context menu."""

from __future__ import annotations

import gettext

from gi.repository import Adw, Gtk, Pango

from ..config import (
    DISCOVER_AVATAR_SIZE,
    STREAM_THUMBNAIL_STALE_SECONDS,
    THUMBNAIL_DISPLAY_HEIGHT,
)
from ..formatting import calculate_uptime
from ..thumbnails import build_async_avatar, build_async_thumbnail
from ..widgets import make_plain_menu_row
from .page_base import escape_markup

_ = gettext.gettext


# ── Follow / play / menu actions ────────────────────────────


def _is_followed(page, login: str) -> bool:
    parent = getattr(page, "parent", None)
    if parent is None:
        return False
    try:
        return login.lower() in {s.lower() for s in parent.all_streamers}
    except Exception:
        return False


def _update_follow_button(page, button, login: str) -> None:
    followed = _is_followed(page, login)
    try:
        button.set_icon_name(
            "object-select-symbolic" if followed else "list-add-symbolic"
        )
        button.set_tooltip_text(_("Following") if followed else _("Follow"))
    except Exception:
        pass


def _make_follow_button(
    page,
    login: str,
    display: str,
    stream_info: dict | None = None,
    user_info: dict | None = None,
) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name("list-add-symbolic")
    button.add_css_class("flat")
    button.set_valign(Gtk.Align.CENTER)
    _update_follow_button(page, button, login)
    button.connect(
        "clicked",
        _on_follow_clicked,
        page,
        login,
        display,
        button,
        stream_info,
        user_info,
    )
    return button


def _on_follow_clicked(
    _button, page, login: str, display: str, button, stream_info, user_info
) -> None:
    button.set_sensitive(False)
    follow = not _is_followed(page, login)
    if page.parent is None:
        button.set_sensitive(True)
        return
    page.parent.set_followed(
        login,
        follow,
        on_done=lambda outcome: _on_follow_done(
            page, button, login, display, follow, outcome
        ),
        stream_info=stream_info if follow else None,
        user_info=user_info if follow else None,
    )


def _on_follow_done(page, button, login, display, follow, outcome) -> None:
    if getattr(page, "_destroyed", False):
        return
    try:
        button.set_sensitive(True)
    except Exception:
        pass
    if follow and outcome.api_failed:
        page.show_toast(_("Could not reach the Twitch API"), 4)
        _update_follow_button(page, button, login)
        return
    if follow and outcome.invalid:
        page.show_toast(_("'{}' is invalid").format(login), 4)
        _update_follow_button(page, button, login)
        return
    _update_follow_button(page, button, login)
    if follow:
        if outcome.added:
            page.show_toast(_("Followed {}").format(display), 2)
        elif outcome.already:
            page.show_toast(_("Already following {}").format(display), 2)
    else:
        page.show_toast(_("Unfollowed {}").format(display), 2)


def _play(page, channel: dict) -> None:
    login = channel["login"]
    page.player.play_content(
        f"twitch.tv/{login}",
        is_vod=False,
        title=channel.get("name") or login,
    )


def _build_result_menu(page, channel: dict) -> Gtk.Popover:
    popover = Gtk.Popover()
    popover.add_css_class("streamer-more-popover")
    popover.set_has_arrow(False)
    listbox = Gtk.ListBox()
    listbox.set_selection_mode(Gtk.SelectionMode.NONE)
    login = channel["login"]

    def add(label_text: str, callback) -> None:
        def _activate(*_args):
            popover.popdown()
            callback()

        listbox.append(make_plain_menu_row(label_text, _activate))

    if channel.get("live", False):
        add(_("Watch"), lambda: _play(page, channel))
    add(_("Open chat"), lambda: page.parent.show_chat_page(login))
    add(_("Show VODs"), lambda: page.parent.show_vods_page(login))
    add(_("Open in browser"), lambda: page.parent.open_stream_in_browser(login))

    popover.set_child(listbox)
    return popover


def _make_menu_button(page, channel: dict) -> Gtk.MenuButton:
    button = Gtk.MenuButton()
    button.set_icon_name("view-more-symbolic")
    button.add_css_class("flat")
    button.set_valign(Gtk.Align.CENTER)
    button.set_tooltip_text(_("More"))
    button.set_popover(_build_result_menu(page, channel))
    return button


# ── Row / card builders ─────────────────────────────────────


def _play_button(page, stream: dict) -> Gtk.Button:
    button = Gtk.Button(icon_name="media-playback-start-symbolic")
    button.add_css_class("flat")
    button.set_valign(Gtk.Align.CENTER)
    button.set_tooltip_text(_("Play stream"))
    if not stream.get("live", False):
        button.add_css_class("offline-stream-button")
    button.connect("clicked", lambda _b, s=stream: _play(page, s))
    return button


def make_channel_row(page, channel: dict) -> Adw.ActionRow:
    login = channel["login"]
    row = Adw.ActionRow()
    row.set_title(escape_markup(channel.get("name") or login))
    row.set_title_lines(1)
    row.add_css_class("action-row")
    row.add_css_class(
        "online-row" if channel.get("live", False) else "offline-row"
    )

    game = escape_markup(channel.get("game") or _("No category"))
    title_text = channel.get("title") or ""
    subtitle_lines = [game]
    if title_text:
        subtitle_lines.append(escape_markup(title_text))
    row.set_subtitle("\n".join(subtitle_lines))
    row.set_subtitle_lines(2)
    if title_text:
        row.set_tooltip_text(title_text)

    display_name = channel.get("name") or login
    if page._show_discover_images:
        avatar = build_async_avatar(
            channel.get("profile_image_url", ""),
            size=DISCOVER_AVATAR_SIZE,
            name=display_name,
        )
        row.add_prefix(avatar)
    else:
        row.add_prefix(_play_button(page, channel))
    follow_info = {
        "live": bool(channel.get("live", False)),
        "game": channel.get("game", ""),
        "title": channel.get("title", ""),
        "started_at": channel.get("started_at"),
    }
    user_info = {
        "id": channel.get("id", ""),
        "name": display_name,
        "profile_image_url": channel.get("profile_image_url", ""),
    }
    row.add_suffix(
        _make_follow_button(
            page, login, display_name, follow_info, user_info
        )
    )
    row.add_suffix(_make_menu_button(page, channel))
    if channel.get("live", False):
        row.set_activatable(True)
        row.connect(
            "activated", lambda _row, ch=channel: _play(page, ch)
        )
    return row


def build_stream_card(page, stream: dict) -> Gtk.Box:
    login = stream["login"]
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    card.add_css_class("card")
    card.append(
        build_async_thumbnail(
            stream.get("thumbnail_url", ""),
            height=THUMBNAIL_DISPLAY_HEIGHT,
            expand=True,
            max_age=STREAM_THUMBNAIL_STALE_SECONDS,
        )
    )

    text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    text_box.set_margin_start(10)
    text_box.set_margin_end(10)
    text_box.set_margin_top(8)
    text_box.set_margin_bottom(8)

    name_label = Gtk.Label(
        label=stream.get("name") or login,
        xalign=0,
        max_width_chars=24,
        ellipsize=Pango.EllipsizeMode.END,
        lines=1,
    )
    name_label.add_css_class("heading")
    text_box.append(name_label)

    game = stream.get("game") or _("No category")
    viewers = stream.get("viewers", 0)
    meta_label = Gtk.Label(
        label=_("{} — {} viewers").format(game, viewers),
        xalign=0,
        wrap=True,
        wrap_mode=Pango.WrapMode.WORD,
        max_width_chars=28,
    )
    meta_label.add_css_class("dim-label")
    meta_label.add_css_class("caption")
    text_box.append(meta_label)

    title = stream.get("title") or ""
    if title:
        title_label = Gtk.Label(
            label=title,
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD,
            max_width_chars=28,
            ellipsize=Pango.EllipsizeMode.END,
            lines=2,
        )
        title_label.set_tooltip_text(title)
        text_box.append(title_label)

    bottom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    bottom_row.set_margin_top(4)
    started_at = stream.get("started_at")
    uptime_label = Gtk.Label(
        label=calculate_uptime(started_at) if started_at else "",
        xalign=0,
        hexpand=True,
    )
    uptime_label.add_css_class("dim-label")
    uptime_label.add_css_class("caption")
    bottom_row.append(uptime_label)

    stream_follow_info = {
        "live": True,
        "game": stream.get("game", ""),
        "title": stream.get("title", ""),
        "viewers": stream.get("viewers", 0),
        "started_at": stream.get("started_at"),
        "thumbnail_url": stream.get("thumbnail_url", ""),
    }
    bottom_row.append(
        _make_follow_button(
            page,
            login,
            stream.get("name") or login,
            stream_follow_info,
        )
    )
    bottom_row.append(_play_button(page, stream))
    bottom_row.append(_make_menu_button(page, stream))

    text_box.append(bottom_row)
    card.append(text_box)
    return card


def build_compact_stream_card(page, stream: dict) -> Gtk.Box:
    """Compact stream card used when Discover thumbnails are disabled."""
    login = stream["login"]
    card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    card.add_css_class("card")
    card.add_css_class("compact-stream-card")

    display_name = stream.get("name") or login
    text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    text_box.set_hexpand(True)
    text_box.set_valign(Gtk.Align.CENTER)

    name_label = Gtk.Label(
        label=display_name,
        xalign=0,
        ellipsize=Pango.EllipsizeMode.END,
        lines=1,
    )
    name_label.add_css_class("heading")
    text_box.append(name_label)

    game = stream.get("game") or _("No category")
    viewers = stream.get("viewers", 0)
    meta_label = Gtk.Label(
        label=_("{} — {} viewers").format(game, viewers),
        xalign=0,
        wrap=True,
        wrap_mode=Pango.WrapMode.WORD,
    )
    meta_label.add_css_class("dim-label")
    meta_label.add_css_class("caption")
    text_box.append(meta_label)

    stream_follow_info = {
        "live": True,
        "game": stream.get("game", ""),
        "title": stream.get("title", ""),
        "viewers": viewers,
        "started_at": stream.get("started_at"),
        "thumbnail_url": stream.get("thumbnail_url", ""),
    }
    bottom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    started_at = stream.get("started_at")
    uptime_label = Gtk.Label(
        label=calculate_uptime(started_at) if started_at else "",
        xalign=0,
        hexpand=True,
    )
    uptime_label.add_css_class("dim-label")
    uptime_label.add_css_class("caption")
    bottom_row.append(uptime_label)
    bottom_row.append(
        _make_follow_button(page, login, display_name, stream_follow_info)
    )
    bottom_row.append(_play_button(page, stream))
    bottom_row.append(_make_menu_button(page, stream))
    text_box.append(bottom_row)
    card.append(text_box)

    title = stream.get("title") or ""
    if title:
        card.set_tooltip_text(title)
    return card
