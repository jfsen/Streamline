# emote_cache.py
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

"""Emote image cache: download, decode and texture-cache emotes."""

from __future__ import annotations

import hashlib
import logging
import threading
import weakref
from collections import OrderedDict
from io import BytesIO
from pathlib import Path

import requests
from gi.repository import Gdk, GLib, Gtk
from PIL import Image

from .. import paths
from ..cache import write_bytes_atomic
from .config import (
    EMOTE_DOWNLOAD_TIMEOUT,
    EMOTE_SIZE,
    MAX_EMOTE_TEXTURES,
)

logger = logging.getLogger(__name__)


class EmotePicture(Gtk.Picture):
    """Gtk.Picture carrying chat-specific metadata for animated emotes."""

    __gtype_name__ = "StreamlineEmotePicture"

    def __init__(self, page, card, size: int = EMOTE_SIZE):
        super().__init__()
        self.page_ref = weakref.ref(page)
        self.card_ref = weakref.ref(card)
        self.anim_url: str | None = None
        self.anim_paused = False
        self.unrealized = False
        self.anim_map_id: int | None = None
        self.anim_unmap_id: int | None = None
        self.anim_destroy_id: int | None = None
        self.set_size_request(size, size)
        self.set_can_shrink(False)
        self.set_content_fit(Gtk.ContentFit.CONTAIN)

    @property
    def page(self):
        return self.page_ref() if self.page_ref is not None else None

    @property
    def card(self):
        return self.card_ref() if self.card_ref is not None else None


class EmoteTextureCache:
    """Downloads emote images and caches them as Gdk.Texture.

    Two-tier caching: an in-memory LRU of decoded textures (bounded by
    ``MAX_EMOTE_TEXTURES``, counting animation frames individually) and
    an on-disk cache of raw image bytes so textures survive restarts.
    Decoding uses Pillow so WebP/GIF/PNG/JPEG all work regardless of the
    system gdk-pixbuf loaders.
    """

    def __init__(self):
        self._textures: OrderedDict[str, Gdk.Texture | AnimatedFrames] = OrderedDict()
        self._texture_count = 0
        self._pending: dict[str, list[EmotePicture]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _url_hash(url: str) -> str:
        return hashlib.sha256(url.encode()).hexdigest()[:16]

    def _disk_path(self, url: str) -> Path:
        return paths.emote_image_dir() / self._url_hash(url)

    def request(self, url: str, widget: EmotePicture) -> None:
        """Ensure *widget* displays the emote at *url*, downloading if needed."""
        cached = None
        target: tuple[str, str | Path] | None = None
        with self._lock:
            if url in self._textures:
                cached = self._textures.pop(url)
                self._textures[url] = cached
            elif url in self._pending:
                self._pending[url].append(widget)
                return
            else:
                self._pending[url] = [widget]
                disk_path = self._disk_path(url)
                target = ("disk", disk_path) if disk_path.exists() else ("net", url)

        if cached is not None:
            if widget.get_root() is not None:
                apply_texture(widget, url, cached)
            else:
                GLib.idle_add(apply_texture, widget, url, cached)
            return

        assert target is not None  # set whenever nothing was cached
        kind, arg = target
        if kind == "disk":
            threading.Thread(
                target=self._load_from_disk,
                args=(url, arg),
                daemon=True,
                name="emote-disk",
            ).start()
        else:
            threading.Thread(
                target=self._download,
                args=(url,),
                daemon=True,
                name="emote-net",
            ).start()

    def _load_from_disk(self, url: str, path: Path) -> None:
        try:
            data = path.read_bytes()
        except OSError as exc:
            logger.warning("Failed to read emote from disk %s: %s", path, exc)
            self._download(url)
            return
        GLib.idle_add(self._on_data, url, data)

    def _download(self, url: str) -> None:
        data = None
        try:
            response = requests.get(url, timeout=EMOTE_DOWNLOAD_TIMEOUT)
            response.raise_for_status()
            data = response.content
            if not write_bytes_atomic(self._disk_path(url), data):
                logger.warning("Failed to write emote to disk %s", url)
        except Exception as exc:
            logger.warning("Failed to download emote %s: %s", url, exc)
        GLib.idle_add(self._on_data, url, data)

    def evict_page(self, page) -> None:
        """Drop pending downloads for widgets belonging to *page*."""
        with self._lock:
            urls_to_drop = []
            for url, widgets in list(self._pending.items()):
                kept = [w for w in widgets if _page_of(w) is not page]
                if kept:
                    self._pending[url] = kept
                else:
                    urls_to_drop.append(url)
            for url in urls_to_drop:
                del self._pending[url]

    @staticmethod
    def _texture_weight(decoded) -> int:
        if isinstance(decoded, AnimatedFrames):
            return max(1, len(decoded))
        return 1

    def _on_data(self, url: str, data: bytes | None) -> bool:
        decoded = None
        if data:
            decoded = self._decode(data)
            if decoded is None:
                logger.warning("Failed to decode emote %s", url)

        with self._lock:
            if decoded is not None:
                self._textures[url] = decoded
                self._textures.move_to_end(url)
                self._texture_count += self._texture_weight(decoded)
                while self._texture_count > MAX_EMOTE_TEXTURES and self._textures:
                    _key, old = self._textures.popitem(last=False)
                    self._texture_count -= self._texture_weight(old)
            widgets = self._pending.pop(url, [])

        if decoded is not None:
            for widget in widgets:
                apply_texture(widget, url, decoded)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _decode(data: bytes) -> Gdk.Texture | AnimatedFrames | None:
        """Decode to a static Gdk.Texture or an AnimatedFrames (lazy frames)."""
        try:
            img = Image.open(BytesIO(data))
        except Exception as exc:
            logger.warning("Emote decode failed: %s", exc)
            return None

        if getattr(img, "is_animated", False):
            img.close()
            return AnimatedFrames(data)

        img = img.convert("RGBA")
        width, height = img.size
        return Gdk.MemoryTexture.new(
            width,
            height,
            Gdk.MemoryFormat.R8G8B8A8,
            GLib.Bytes.new(img.tobytes()),
            width * 4,
        )


class AnimatedFrames:
    """Animated emote frames — first frame pre-decoded, rest lazy.

    Frame 0 is decoded eagerly so initial display never hits Pillow on
    the main thread.  Later frames are decoded on demand via ``get_frame``.
    """

    def __init__(self, raw_data: bytes):
        self._textures: dict[int, tuple[Gdk.Texture, int]] = {}
        self._img = Image.open(BytesIO(raw_data))
        self._frame_count = getattr(self._img, "n_frames", 1)
        if self._frame_count > 0:
            try:
                self.get_frame(0)
            except Exception:
                logger.debug("Failed to pre-decode frame 0 for animated emote")

    def get_frame(self, idx: int) -> tuple[Gdk.Texture, int]:
        """Return (texture, duration_ms) for frame *idx*, decoding lazily."""
        if idx in self._textures:
            return self._textures[idx]
        try:
            self._img.seek(idx)
        except Exception as exc:
            logger.warning("Failed to seek frame %s: %s", idx, exc)
            texture = Gdk.MemoryTexture.new(
                1,
                1,
                Gdk.MemoryFormat.R8G8B8A8,
                GLib.Bytes.new(b"\x00\x00\x00\x00"),
                4,
            )
            self._textures[idx] = (texture, 100)
            return texture, 100
        frame = self._img.convert("RGBA")
        # WebP only populates ``duration`` when the frame is loaded.
        delay_raw = self._img.info.get("duration", 100)
        try:
            delay_value = int(delay_raw) if delay_raw else 0
        except (TypeError, ValueError):
            delay_value = 0
        delay_ms = max(delay_value, 20) if delay_value > 0 else 100
        width, height = frame.size
        texture = Gdk.MemoryTexture.new(
            width,
            height,
            Gdk.MemoryFormat.R8G8B8A8,
            GLib.Bytes.new(frame.tobytes()),
            width * 4,
        )
        self._textures[idx] = (texture, delay_ms)
        return texture, delay_ms

    def __len__(self) -> int:
        return self._frame_count

    def __iter__(self):
        return iter(range(self._frame_count))


EMOTE_CACHE = EmoteTextureCache()


def _page_of(widget):
    """Return the ChatPage a widget belongs to via its weak reference."""
    if isinstance(widget, EmotePicture):
        return widget.page
    return None


def apply_texture(
    widget: EmotePicture, url: str, data: Gdk.Texture | AnimatedFrames
) -> bool:
    """Set an emote's texture (static Gdk.Texture or AnimatedFrames).

    No-op if the widget has been removed from the tree or torn down.
    """
    if not widget.get_root() or getattr(widget, "unrealized", False):
        return GLib.SOURCE_REMOVE

    if isinstance(data, Gdk.Texture):
        widget.set_paintable(data)
    else:
        page = _page_of(widget)
        if page is not None:
            page.register_animation(url, widget, data)
    widget.queue_resize()
    return GLib.SOURCE_REMOVE

