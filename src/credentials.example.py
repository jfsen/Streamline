"""Twitch API credentials for Streamline — never commit this file.

Copy this file to credentials.py and fill in your Client ID and Client
Secret.  credentials.py is gitignored and automatically picked up by
both Meson and Flatpak builds:

    $ cp src/credentials.example.py src/credentials.py
    $ $EDITOR src/credentials.py
"""

# ── Twitch API ──────────────────────────────────────────────
# Get your credentials from https://dev.twitch.tv/console/apps
# Create an application there and copy the Client ID and Client
# Secret into the variables below.

TWITCH_CLIENT_ID = ""
TWITCH_CLIENT_SECRET = ""
