# image_cache.py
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

"""URL- and size-keyed image cache with single-flight downloads."""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
from collections import OrderedDict
from pathlib import Path
from time import time
from urllib.parse import urlsplit

import gi
import requests

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib

from . import paths
from .cache import write_bytes_atomic
from .config import (
    IMAGE_CACHE_MAX_AGE_SECONDS,
    IMAGE_CACHE_MAX_BYTES,
    IMAGE_CACHE_MAX_WORKERS,
    IMAGE_CACHE_TEXTURE_ENTRIES,
    IMAGE_DOWNLOAD_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def is_placeholder_url(url: str) -> bool:
    """Return True for Twitch's placeholder URL for processing VODs."""
    lower = (url or "").lower()
    return "/_404/" in lower or "404_processing_" in lower


def resolved_url(url: str, width: int, height: int) -> str:
    """Substitute Twitch's ``{width}``/``{height}`` URL placeholders."""
    w, h = str(width), str(height)
    return (
        url.replace("%{width}", w)
        .replace("%{height}", h)
        .replace("{width}", w)
        .replace("{height}", h)
    )


def cache_key(url: str, width: int, height: int) -> str:
    resolved = resolved_url(url, width, height)
    digest = hashlib.sha256(resolved.encode()).hexdigest()[:24]
    suffix = Path(urlsplit(resolved).path).suffix.lower()
    if suffix not in _IMAGE_EXTENSIONS:
        suffix = ".img"
    return f"{digest}{suffix}"


def path_for(url: str, width: int, height: int) -> Path:
    """Return the disk path for *url* at *width* x *height*."""
    return paths.images_dir() / cache_key(url, width, height)


def is_fresh(path: Path, max_age: float | None) -> bool:
    if max_age is None:
        return path.exists()
    try:
        return time() - path.stat().st_mtime <= max_age
    except OSError:
        return False


def crop_to_aspect(
    path: Path, aspect_width: int, aspect_height: int
) -> GdkPixbuf.Pixbuf:
    """Crop *path* to the target aspect ratio at its native resolution."""
    pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
    if pixbuf is None:
        raise ValueError(f"could not load image: {path}")
    source_width, source_height = pixbuf.get_width(), pixbuf.get_height()
    if source_width <= 0 or source_height <= 0:
        raise ValueError("empty image")

    target_ratio = aspect_width / aspect_height
    source_ratio = source_width / source_height
    if source_ratio > target_ratio:
        crop_width = max(
            1, min(source_width, round(source_height * target_ratio))
        )
        x = (source_width - crop_width) // 2
        pixbuf = pixbuf.new_subpixbuf(x, 0, crop_width, source_height)
    elif source_ratio < target_ratio:
        crop_height = max(
            1, min(source_height, round(source_width / target_ratio))
        )
        y = (source_height - crop_height) // 2
        pixbuf = pixbuf.new_subpixbuf(0, y, source_width, crop_height)
    return pixbuf


class _WorkerPool:
    """Small daemon-thread pool so downloads never block app shutdown."""

    def __init__(self, max_workers: int):
        self._size = max(1, int(max_workers))
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._started = 0

    def submit(self, task) -> None:
        with self._lock:
            if self._started < self._size:
                self._started += 1
                threading.Thread(
                    target=self._work,
                    daemon=True,
                    name=f"image-{self._started}",
                ).start()
        self._queue.put(task)

    def _work(self) -> None:
        while True:
            task = self._queue.get()
            try:
                task()
            except Exception:
                logger.exception("Image cache worker failed")
            finally:
                self._queue.task_done()


class ImageCache:
    """Shared URL-keyed image cache with bounded downloads and textures."""

    def __init__(
        self,
        max_workers: int = IMAGE_CACHE_MAX_WORKERS,
        texture_entries: int = IMAGE_CACHE_TEXTURE_ENTRIES,
    ):
        self._pool = _WorkerPool(max_workers)
        self._texture_entries = max(1, int(texture_entries))
        self._textures: OrderedDict[tuple, Gdk.Texture] = OrderedDict()
        self._texture_lock = threading.RLock()
        self._inflight_lock = threading.RLock()
        self._inflight: dict[str, list] = {}

    # ── Paths / downloads ────────────────────────────────────

    def path_for(self, url: str, width: int, height: int) -> Path:
        return path_for(url, width, height)

    def is_fresh(self, path: Path, max_age: float | None) -> bool:
        return is_fresh(Path(path), max_age)

    def _download_to(
        self, url: str, path: Path, width: int, height: int
    ) -> bool:
        try:
            response = requests.get(
                resolved_url(url, width, height),
                timeout=IMAGE_DOWNLOAD_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            return write_bytes_atomic(path, response.content)
        except Exception as exc:
            logger.debug("Image download failed for %s: %s", url, exc)
            return False

    def download(self, url: str, width: int, height: int) -> Path | None:
        """Download *url* synchronously and return its cached path."""
        if not url or is_placeholder_url(url):
            return None
        path = self.path_for(url, width, height)
        return path if self._download_to(url, path, width, height) else None

    def request(self, url: str, width: int, height: int, callback) -> Path | None:
        """Download *url* in the background, coalescing duplicate requests.

        *callback(path_or_none)* runs on the GLib main loop once the download
        finishes.  Returns the destination path immediately.
        """
        if not url or is_placeholder_url(url):
            return None
        path = self.path_for(url, width, height)
        key = str(path)
        with self._inflight_lock:
            callbacks = self._inflight.get(key)
            if callbacks is not None:
                callbacks.append(callback)
                return path
            self._inflight[key] = [callback]

        def _task() -> None:
            result = (
                path if self._download_to(url, path, width, height) else None
            )
            GLib.idle_add(self._finish, key, result)

        self._pool.submit(_task)
        return path

    def _finish(self, key: str, result: Path | None) -> bool:
        with self._inflight_lock:
            callbacks = self._inflight.pop(key, [])
        for callback in callbacks:
            try:
                callback(result)
            except Exception:
                logger.exception("Image cache callback failed")
        return GLib.SOURCE_REMOVE

    # ── Textures ─────────────────────────────────────────────

    def _mtime(self, path: Path) -> int:
        return Path(path).stat().st_mtime_ns

    def _texture_get(self, key: tuple) -> Gdk.Texture | None:
        with self._texture_lock:
            texture = self._textures.get(key)
            if texture is not None:
                self._textures.move_to_end(key)
            return texture

    def _texture_set(self, key: tuple, texture: Gdk.Texture) -> None:
        with self._texture_lock:
            self._textures[key] = texture
            self._textures.move_to_end(key)
            while len(self._textures) > self._texture_entries:
                self._textures.popitem(last=False)

    def load_texture(self, path: Path) -> Gdk.Texture:
        """Return a cached GdkTexture for *path*."""
        path = Path(path)
        mtime = self._mtime(path)
        key = ("raw", str(path), mtime)
        cached = self._texture_get(key)
        if cached is not None:
            return cached
        texture = Gdk.Texture.new_from_filename(str(path))
        if texture is None:
            raise ValueError(f"could not load image: {path}")
        self._texture_set(key, texture)
        return texture

    def load_cropped_texture(
        self, path: Path, aspect_width: int, aspect_height: int
    ) -> Gdk.Texture:
        """Return a cached texture cropped to the given aspect ratio."""
        path = Path(path)
        mtime = self._mtime(path)
        key = ("crop", str(path), mtime, aspect_width, aspect_height)
        cached = self._texture_get(key)
        if cached is not None:
            return cached
        pixbuf = crop_to_aspect(path, aspect_width, aspect_height)
        texture = Gdk.Texture.new_for_pixbuf(pixbuf)
        self._texture_set(key, texture)
        return texture

    def clear_memory(self) -> None:
        with self._texture_lock:
            self._textures.clear()

    # ── Maintenance ──────────────────────────────────────────

    def prune(
        self,
        *,
        max_bytes: int = IMAGE_CACHE_MAX_BYTES,
        max_age_seconds: float | None = IMAGE_CACHE_MAX_AGE_SECONDS,
    ) -> int:
        """Delete stale or least-recently-used cached images."""
        directory = paths.images_dir()
        if not directory.exists():
            return 0
        now = time()
        files: list[tuple[float, int, Path]] = []
        total = 0
        removed = 0
        for entry in directory.iterdir():
            if not entry.is_file():
                continue
            try:
                stat = entry.stat()
            except OSError:
                continue
            if max_age_seconds is not None and now - stat.st_mtime > max_age_seconds:
                try:
                    entry.unlink()
                    removed += 1
                    continue
                except OSError:
                    pass
            files.append((stat.st_mtime, stat.st_size, entry))
            total += stat.st_size

        if total > max_bytes:
            for _mtime, size, entry in sorted(files):
                if total <= max_bytes:
                    break
                try:
                    entry.unlink()
                    removed += 1
                    total -= size
                except OSError:
                    pass
        if removed:
            logger.debug("Pruned %s cached image(s)", removed)
        return removed


image_cache = ImageCache()
