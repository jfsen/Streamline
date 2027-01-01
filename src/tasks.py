# tasks.py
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

"""Background task helper.

Runs a callable on a daemon thread and delivers its result (or exception)
back on the GTK main loop via ``GLib.idle_add``.  Callbacks may safely
touch widgets; the worker function must not.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from gi.repository import GLib

logger = logging.getLogger(__name__)


def run_in_background(
    fn: Callable[[], Any],
    on_done: Callable[[Any], None] | None = None,
    on_error: Callable[[BaseException], None] | None = None,
    name: str | None = None,
) -> threading.Thread:
    """Run *fn* on a daemon thread and invoke callbacks on the main loop."""

    def _deliver(callback: Callable[[Any], None], arg: Any) -> bool:
        try:
            callback(arg)
        except Exception:
            logger.exception("Background task callback failed")
        return GLib.SOURCE_REMOVE

    def _runner() -> None:
        try:
            result = fn()
        except BaseException as exc:  # reported to the caller
            if on_error is not None:
                GLib.idle_add(_deliver, on_error, exc)
            else:
                logger.exception("Background task %s failed", name or "")
        else:
            if on_done is not None:
                GLib.idle_add(_deliver, on_done, result)

    thread = threading.Thread(target=_runner, daemon=True, name=name or "streamline")
    thread.start()
    return thread
