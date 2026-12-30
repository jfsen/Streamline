# credentials_loader.py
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

"""Load Twitch API credentials from the optional local credentials file.

``src/credentials.py`` is user-created, gitignored and copied from
``credentials.example.py``.  Both Meson and Flatpak builds pick it up
when present; when absent the API is simply disabled.
"""

from __future__ import annotations


def _local_credentials() -> tuple[str, str]:
    """Return credentials from the optional gitignored ``credentials.py``."""
    try:
        from . import credentials as local  # type: ignore[import-untyped]
    except ImportError:
        return "", ""

    client_id = getattr(local, "TWITCH_CLIENT_ID", "")
    client_secret = getattr(local, "TWITCH_CLIENT_SECRET", "")
    return (
        client_id.strip() if isinstance(client_id, str) else "",
        client_secret.strip() if isinstance(client_secret, str) else "",
    )


def load_twitch_credentials() -> tuple[str, str]:
    """Return ``(client_id, client_secret)``, or empty strings if unset."""
    return _local_credentials()
