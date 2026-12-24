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
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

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
