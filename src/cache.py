# cache.py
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

"""Atomic, lock-protected file helpers for the disk caches.

Every cache in the application goes through this module so writes are
atomic (temp file + rename) and read-modify-write cycles are serialized
for a given path.  Corrupt or unreadable files are treated as absent.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Any

logger = logging.getLogger(__name__)

#: Increment when a persisted cache's schema changes incompatibly.
CACHE_SCHEMA_VERSION = 1

_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.abspath(str(path))
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _locks[key] = lock
        return lock


def _atomic_write(path: Path, write_fn: Callable[[Any], None], mode: str) -> bool:
    with _lock_for(path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
            )
            try:
                with os.fdopen(fd, mode, encoding=None if "b" in mode else "utf-8") as f:
                    write_fn(f)
                os.replace(tmp_name, path)
                return True
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("Failed to write %s: %s", path, exc)
            return False


class JsonFile:
    """A JSON file with atomic writes and in-process locking."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def read(self) -> Any | None:
        """Return the parsed JSON value, or None when missing/corrupt."""
        with _lock_for(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    return json.load(f)
            except FileNotFoundError:
                return None
            except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
                logger.debug("Could not read %s: %s", self.path, exc)
                return None

    def write(self, data: Any, indent: int = 2) -> bool:
        """Atomically write *data* as JSON. Returns True on success."""
        return _atomic_write(
            self.path, lambda f: json.dump(data, f, indent=indent), "w"
        )

    def update(self, fn: Callable[[Any], Any]) -> Any | None:
        """Atomically read-modify-write the file.

        ``fn`` receives the current parsed value (or None) and returns the
        new value to write, or None to leave the file untouched.
        """
        with _lock_for(self.path):
            new_data = fn(self.read())
            if new_data is not None:
                self.write(new_data)
            return new_data

    def delete(self) -> None:
        with _lock_for(self.path):
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass

    def exists(self) -> bool:
        return self.path.exists()

    def mtime(self) -> float | None:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None


def write_bytes_atomic(path: Path, data: bytes) -> bool:
    """Atomically write raw bytes to *path*. Returns True on success."""
    return _atomic_write(Path(path), lambda f: f.write(data), "wb")


def read_bytes(path: Path) -> bytes | None:
    """Read raw bytes, returning None when the file cannot be read."""
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


def clear_directory(directory: Path, *, keep: set[str] | None = None) -> None:
    """Remove everything inside *directory*, preserving *keep* names."""
    root = Path(directory)
    if not root.exists():
        return
    keep = keep or set()
    try:
        entries = list(root.iterdir())
    except OSError as exc:
        logger.warning("Could not read cache directory %s: %s", root, exc)
        return
    for entry in entries:
        if entry.name in keep:
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except OSError as exc:
            logger.warning("Could not remove cache entry %s: %s", entry, exc)


class MemoryTtlCache:
    """Bounded, thread-safe in-memory TTL cache with LRU eviction."""

    def __init__(self, ttl: float, max_entries: int = 64, clock=monotonic):
        self._ttl = float(ttl)
        self._max_entries = max(1, int(max_entries))
        self._clock = clock
        self._entries: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._lock = threading.RLock()

    def get(self, key: Any) -> Any | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if self._clock() >= expires_at:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return value

    def set(self, key: Any, value: Any, ttl: float | None = None) -> None:
        expires_at = self._clock() + (self._ttl if ttl is None else float(ttl))
        with self._lock:
            self._entries[key] = (expires_at, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def invalidate(self, key: Any) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class JsonTtlCache:
    """Schema-versioned JSON cache with a wall-clock TTL."""

    def __init__(
        self,
        path: Path,
        ttl: float,
        *,
        schema_version: int = CACHE_SCHEMA_VERSION,
    ):
        self.path = Path(path)
        self.ttl = float(ttl)
        self.schema_version = schema_version
        self._file = JsonFile(self.path)

    def _entry_age(self, data: Any) -> float | None:
        if not isinstance(data, dict) or data.get("schema") != self.schema_version:
            return None
        fetched_at = data.get("fetched_at")
        if not isinstance(fetched_at, str):
            return None
        try:
            fetched = datetime.fromisoformat(fetched_at)
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=UTC)
            return (datetime.now(UTC) - fetched).total_seconds()
        except (TypeError, ValueError):
            return None

    def get(self, *, allow_stale: bool = False) -> Any | None:
        data = self._file.read()
        if not isinstance(data, dict):
            return None
        age = self._entry_age(data)
        if age is None or (not allow_stale and age > self.ttl):
            return None
        return data.get("data")

    def age(self) -> float | None:
        """Return seconds since the entry was written, or None."""
        return self._entry_age(self._file.read())

    def set(self, data: Any) -> bool:
        return self._file.write(
            {
                "schema": self.schema_version,
                "fetched_at": datetime.now(UTC).isoformat(),
                "data": data,
            }
        )

    def invalidate(self) -> None:
        self._file.delete()
