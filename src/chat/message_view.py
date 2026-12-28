# message_view.py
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

"""Builds and restyles chat message cards."""

from __future__ import annotations

import gettext
import logging
import weakref

from gi.repository import GLib, Gtk, Pango

from .badge_renderer import BADGE_SVGS, get_badge_texture
from .config import CHAT_STYLE, EMOTE_SIZE, FALLBACK_USER_COLOR, REBUILD_CHUNK
from .emote_cache import EMOTE_CACHE, EmotePicture
from .text_format import clamp_color

_ = gettext.gettext
logger = logging.getLogger(__name__)

# (CSS class suffix, normal background key, alternating background key)
_BACKGROUND_VARIANTS = [
    ("", "card_bg", "alt_row"),
    ("first", "first_msg_bg", "first_msg_alt_bg"),
    ("mod", "mod_bg", "mod_alt_bg"),
    ("vip", "vip_bg", "vip_alt_bg"),
    ("partner", "partner_bg", "partner_alt_bg"),
    ("broadcaster", "broadcaster_bg", "broadcaster_alt_bg"),
]


def build_card_css(dark: bool) -> str:
    """Generate the message-card CSS for the dark or light palette."""
    ns = CHAT_STYLE
    theme = ns["dark" if dark else "light"]
    common = (
        f"border-radius: {ns['card_radius']}px;"
        f"margin: {ns['card_margin']};"
        f"padding: {ns['card_padding']};"
    )

    rules = [
        f".msg-card {{ background: {theme['card_bg']}; {common} }}",
        f".msg-card-alt {{ background: {theme['alt_row']}; {common} }}",
    ]
    for suffix, bg_key, alt_key in _BACKGROUND_VARIANTS[1:]:
        cls = f".msg-card-{suffix}"
        rules.append(f"{cls} {{ background: {theme[bg_key]}; }}")
        rules.append(f".msg-card-alt{cls} {{ background: {theme[alt_key]}; }}")
    # Hover rules repeat each background so hovering never changes it.
    for suffix, bg_key, alt_key in _BACKGROUND_VARIANTS:
        if suffix:
            cls = f".msg-card-{suffix}"
            rules.append(f"{cls}:hover {{ background: {theme[bg_key]}; }}")
            rules.append(
                f".msg-card-alt{cls}:hover {{ background: {theme[alt_key]}; }}"
            )
        else:
            rules.append(f".msg-card:hover {{ background: {theme[bg_key]}; }}")
            rules.append(
                f".msg-card-alt:hover {{ background: {theme[alt_key]}; }}"
            )
    return "\n".join(rules)


class MessageCardBuilder:
    """Constructs and restyles message card widgets for one chat page."""

    def __init__(self, page, overlay: bool, more_button, reconnect_revealer):
        self._page = page
        self._overlay = overlay
        self._more_button = more_button
        self._reconnect_revealer = reconnect_revealer

        self._dark = True
        self._card_css_provider = Gtk.CssProvider()
        self._tv_css_provider = Gtk.CssProvider()
        self._tv_css_provider.load_from_data(
            "textview { background: transparent; }"
            "textview text { background: transparent; }",
            -1,
        )
        self._banner_css_provider: Gtk.CssProvider | None = None

        # Data needed to restyle widgets on theme changes without
        # stashing ad-hoc attributes on GTK objects.
        self._label_data: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self._identity_data: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self._rebuild_snapshot: list[Gtk.Widget] | None = None
        self._rebuild_gen = 0

    # ── Properties ───────────────────────────────────────────

    @property
    def card_css_provider(self) -> Gtk.CssProvider:
        return self._card_css_provider

    @property
    def tv_css_provider(self) -> Gtk.CssProvider:
        return self._tv_css_provider

    # ── Theme / CSS ──────────────────────────────────────────

    def _theme(self) -> dict:
        return CHAT_STYLE["dark" if self._dark else "light"]

    def set_dark(self, dark: bool) -> None:
        """Switch between dark and light palettes and refresh styling."""
        self._dark = dark
        self._apply_banner_style()
        self.update_card_css()

    def update_card_css(self) -> None:
        """Rebuild the shared card CSS provider for the current theme."""
        self._card_css_provider.load_from_data(build_card_css(self._dark), -1)

    def _apply_banner_style(self) -> None:
        ns = CHAT_STYLE
        theme = self._theme()

        if self._banner_css_provider is not None:
            self._more_button.get_style_context().remove_provider(
                self._banner_css_provider
            )
            self._reconnect_revealer.get_style_context().remove_provider(
                self._banner_css_provider
            )

        provider = Gtk.CssProvider()
        provider.load_from_data(
            f".more-msg-banner {{ "
            f"  font: {ns['banner_font']}; "
            f"  padding: {ns['banner_padding']}; "
            f"  background: {theme['banner_bg']}; "
            f"  color: {theme['banner_fg']}; "
            f"}}"
            f".reconnect-banner {{ "
            f"  font: {ns['banner_font']}; "
            f"  padding: {ns['banner_padding']}; "
            f"  background: {theme['banner_bg']}; "
            f"  color: {theme['banner_fg']}; "
            f"}}",
            -1,
        )
        self._banner_css_provider = provider
        self._more_button.get_style_context().add_provider(
            provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self._reconnect_revealer.get_style_context().add_provider(
            provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    # ── Markup helpers ───────────────────────────────────────

    def _text_markup(self, text: str, is_system: bool) -> str:
        theme = self._theme()
        bold = ' font_weight="bold"' if self._overlay else ""
        italic = ' style="italic"' if is_system else ""
        return (
            f'<span foreground="{theme["text_color"]}"{italic}{bold}>'
            f"{GLib.markup_escape_text(text)}"
            f"</span>"
        )

    def _user_markup(self, user_name: str, color_str: str, is_action: bool) -> str:
        weight = CHAT_STYLE["user_weight"]
        color = clamp_color(color_str, self._dark)
        return (
            f'<span font_weight="{weight}" foreground="{color}">'
            f"{GLib.markup_escape_text(user_name)}"
            f"{'' if is_action else ':'}"
            f"</span>"
        )

    def _make_text_label(self, text: str, is_system: bool) -> Gtk.Label:
        label = Gtk.Label()
        label.set_wrap(True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_xalign(0)
        label.set_selectable(True)
        label.set_halign(Gtk.Align.FILL)
        label.set_valign(Gtk.Align.FILL)
        label.set_margin_top(2)
        label.set_margin_bottom(2)
        label.set_markup(self._text_markup(text, is_system))
        self._label_data[label] = (text, is_system)
        return label

    # ── Card builder ─────────────────────────────────────────

    def build_card(self, msg: dict) -> Gtk.Widget:
        """Create one message card widget from the raw message dict."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("msg-card")
        card.get_style_context().add_provider(
            self._card_css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        if msg.get("system", False):
            card.append(self._make_text_label(msg["text"], is_system=True))
            return card

        identity = self._build_identity(msg)
        card.append(identity)

        segments = msg.get("segments", [{"type": "text", "content": msg["text"]}])
        card.append(self._build_body(segments, msg, card))
        return card

    def _build_identity(self, msg: dict) -> Gtk.Box:
        ns = CHAT_STYLE
        identity = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=int(ns["badge_spacing"]),
        )
        identity.set_valign(Gtk.Align.START)

        for display_name, badge_id, tenure in msg.get("badges", []):
            svg_data = BADGE_SVGS.get(badge_id)
            if svg_data is None:
                continue
            texture = get_badge_texture(badge_id, svg_data)
            if texture is None:
                continue
            badge = Gtk.Picture.new()
            badge.set_paintable(texture)
            badge.set_size_request(int(ns["badge_size"]), int(ns["badge_size"]))
            badge.set_valign(Gtk.Align.START)
            if tenure:
                tooltip = _("{tenure}-month {display_name}").format(
                    tenure=tenure, display_name=display_name
                )
            else:
                tooltip = display_name
            badge.set_tooltip_text(tooltip)
            identity.append(badge)

        color_str = msg.get("color", FALLBACK_USER_COLOR)
        user_name = msg["user"]
        is_action = msg.get("action", False)
        user_label = Gtk.Label()
        user_label.set_markup(self._user_markup(user_name, color_str, is_action))
        user_label.set_halign(Gtk.Align.START)
        user_label.set_valign(Gtk.Align.START)
        identity.append(user_label)
        self._identity_data[identity] = (user_name, color_str, is_action)
        return identity

    def _build_body(self, segments: list[dict], msg: dict, card: Gtk.Widget) -> Gtk.Widget:
        has_text = any(seg["type"] == "text" for seg in segments)
        has_emotes = any(seg["type"] == "emote" for seg in segments)

        if not has_emotes:
            return self._make_text_label(msg["text"], is_system=False)

        if has_emotes and not has_text:
            return self._build_emote_flow(segments, card)

        return self._build_mixed_body(segments, card)

    def _make_emote_picture(self, seg: dict, card: Gtk.Widget) -> EmotePicture:
        pic = EmotePicture(self._page, card, size=EMOTE_SIZE)
        pic.set_tooltip_text(f"{seg['name']} ({seg['source']})")
        return pic

    def _build_emote_flow(self, segments: list[dict], card: Gtk.Widget) -> Gtk.FlowBox:
        flow = Gtk.FlowBox()
        flow.set_halign(Gtk.Align.FILL)
        flow.set_valign(Gtk.Align.FILL)
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_activate_on_single_click(False)
        flow.set_margin_top(2)
        flow.set_margin_bottom(2)
        flow.set_column_spacing(2)
        flow.set_row_spacing(2)
        flow.set_min_children_per_line(1)
        flow.set_max_children_per_line(100)

        for seg in segments:
            if seg["type"] != "emote":
                continue
            pic = self._make_emote_picture(seg, card)
            flow.insert(pic, -1)
            EMOTE_CACHE.request(seg["url"], pic)
        return flow

    def _build_mixed_body(
        self, segments: list[dict], card: Gtk.Widget
    ) -> Gtk.TextView:
        text_view = Gtk.TextView()
        text_view.set_editable(False)
        text_view.set_cursor_visible(False)
        text_view.set_wrap_mode(Gtk.WrapMode.WORD)
        text_view.set_halign(Gtk.Align.FILL)
        text_view.set_valign(Gtk.Align.FILL)
        text_view.set_top_margin(2)
        text_view.set_bottom_margin(2)
        text_view.get_style_context().add_provider(
            self._tv_css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        theme = self._theme()
        buffer = text_view.get_buffer()
        tag_kwargs = {"foreground": theme["text_color"]}
        if self._overlay:
            tag_kwargs["weight"] = Pango.Weight.BOLD
        tag = buffer.create_tag("body", **tag_kwargs)

        for seg in segments:
            if seg["type"] == "text":
                buffer.insert_with_tags(buffer.get_end_iter(), seg["content"], tag)
            elif seg["type"] == "emote":
                anchor = buffer.create_child_anchor(buffer.get_end_iter())
                pic = self._make_emote_picture(seg, card)
                text_view.add_child_at_anchor(pic, anchor)
                EMOTE_CACHE.request(seg["url"], pic)

        # Buffer changes don't always queue a resize for unparented views.
        text_view.queue_resize()
        return text_view

    # ── Restyling on theme change ────────────────────────────

    def restyle_cards(self, cards) -> None:
        """Restyle all *cards* from newest to oldest in idle chunks."""
        snapshot = list(cards)
        self._rebuild_gen += 1
        self._rebuild_snapshot = snapshot
        if snapshot:
            gen = self._rebuild_gen
            self._restyle_chunk(gen, len(snapshot) - 1)

    def _restyle_chunk(self, gen: int, idx: int) -> bool:
        if gen != self._rebuild_gen or self._page.cleaned_up:
            return GLib.SOURCE_REMOVE
        snapshot = self._rebuild_snapshot
        if snapshot is None:
            return GLib.SOURCE_REMOVE

        end = max(idx - REBUILD_CHUNK + 1, 0)
        for i in range(idx, end - 1, -1):
            card = snapshot[i]
            first = card.get_first_child()
            if first is None:
                continue
            if isinstance(first, (Gtk.TextView, Gtk.Label)):
                self.restyle_body(first)
                continue
            self.restyle_identity(first)
            body = first.get_next_sibling()
            if body is not None:
                self.restyle_body(body)

        if end > 0:
            GLib.idle_add(self._restyle_chunk, gen, end - 1)
        else:
            self._rebuild_snapshot = None
        return GLib.SOURCE_REMOVE

    def restyle_identity(self, identity: Gtk.Box) -> None:
        data = self._identity_data.get(identity)
        if data is None:
            return
        child = identity.get_last_child()
        if child is None or not isinstance(child, Gtk.Label):
            return
        user_name, color_str, is_action = data
        child.set_markup(self._user_markup(user_name, color_str, is_action))

    def restyle_body(self, widget: Gtk.Widget) -> None:
        if isinstance(widget, Gtk.FlowBox):
            return  # emote-only card — no text to recolour
        if isinstance(widget, Gtk.Label):
            data = self._label_data.get(widget)
            if data is None:
                return
            text, is_system = data
            widget.set_markup(self._text_markup(text, is_system))
            return
        if isinstance(widget, Gtk.TextView):
            theme = self._theme()
            tag = widget.get_buffer().get_tag_table().lookup("body")
            if tag is not None:
                tag.set_property("foreground", theme["text_color"])
                tag.set_property(
                    "weight",
                    Pango.Weight.BOLD if self._overlay else Pango.Weight.NORMAL,
                )

    def stop(self) -> None:
        """Cancel any pending restyle work."""
        self._rebuild_gen += 1
        self._rebuild_snapshot = None
