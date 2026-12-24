# main.py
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

"""Application entry point and CLI/GUI dispatch.

CLI commands are handled before importing GTK/Adw so they work on
headless systems.  With no arguments (or only ``--debug``), the GUI is
launched.
"""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

logger = logging.getLogger(__name__)

_file_handler_installed = False


def _extract_debug(argv):
    """Strip ``--debug``/``-d`` from *argv*; also honour STREAMLINE_DEBUG."""
    debug = os.environ.get("STREAMLINE_DEBUG", "") == "1"
    clean = [argv[0]]
    for arg in argv[1:]:
        if arg in ("--debug", "-d"):
            debug = True
        else:
            clean.append(arg)
    return debug, clean


def _configure_logging(debug):
    # Keep noisy third-party loggers quiet even in debug mode.
    for name in ("urllib3", "urllib3.connectionpool", "PIL"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if debug:
        logging.getLogger().setLevel(logging.DEBUG)
    _setup_file_logging()


def _setup_file_logging():
    """Install a rotating file handler capturing every run to disk.

    The log lives under the XDG cache directory, capped at ~1 MiB, at
    DEBUG level regardless of the console level.  Idempotent.
    """
    global _file_handler_installed
    if _file_handler_installed:
        return
    _file_handler_installed = True

    from .paths import log_file

    path = log_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            path,
            maxBytes=512 * 1024,
            backupCount=1,
            encoding="utf-8",
        )
    except OSError as exc:
        logger.debug("File logging unavailable: %s", exc)
        return
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logging.getLogger().addHandler(handler)


def main(version):
    """The application's entry point.

    Args:
        version: Version string from the build system (meson @VERSION@).
    """
    debug, clean_argv = _extract_debug(sys.argv)
    _configure_logging(debug)

    # GApplication's service flag is passed by the installed D-Bus service
    # (``Exec=streamline --gapplication-service``).  It must reach the GUI
    # application, not argparse.
    gui_flags = {"--gapplication-service"}
    cli_argv = [clean_argv[0]] + [
        arg for arg in clean_argv[1:] if arg not in gui_flags
    ]

    if len(cli_argv) > 1:
        from .cli import CliHandler

        result = CliHandler(version).parse_and_handle(cli_argv)
        if result is not None:
            return result

    from .app import StreamlineApplication

    app = StreamlineApplication(version)
    return app.run(clean_argv)
