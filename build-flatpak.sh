#!/usr/bin/env bash
# Build a distributable Flatpak bundle for Streamline.
#
# Usage:
#   ./build-flatpak.sh
#
# The resulting org.jfsen.Streamline.flatpak is written next to this script.
# Local credentials in src/credentials.py (gitignored) are picked up by the
# Flatpak build automatically.

set -euo pipefail

cd "$(dirname "$0")"

APP_ID="org.jfsen.Streamline"
MANIFEST="${APP_ID}.json"
BUNDLE="${APP_ID}.flatpak"
BUILD_DIR="build-flatpak"
REPO_DIR="build-flatpak-repo"

if ! command -v flatpak-builder >/dev/null 2>&1; then
    echo "error: flatpak-builder is not installed." >&2
    echo "Install it first, e.g.: sudo pacman -S flatpak-builder" >&2
    exit 1
fi

if [[ ! -f src/credentials.py ]]; then
    echo "warning: src/credentials.py not found; the Flatpak will have no Twitch API credentials." >&2
fi

rm -rf "$REPO_DIR"

flatpak-builder \
    --force-clean \
    --repo="$REPO_DIR" \
    --install-deps-from=flathub \
    "$BUILD_DIR" \
    "$MANIFEST"

flatpak build-bundle "$REPO_DIR" "$BUNDLE" "$APP_ID"
rm -rf "$REPO_DIR"

APP_VERSION=$(sed -n "s/^VERSION = '\(.*\)'/\1/p" "$BUILD_DIR/files/bin/streamline")
RUNTIME=$(sed -n 's/^runtime=//p' "$BUILD_DIR/metadata")
CREDENTIALS_FILE="$BUILD_DIR/files/share/streamline/streamline/credentials.py"
if [[ -f "$CREDENTIALS_FILE" ]] \
    && grep -qE '^TWITCH_CLIENT_ID = "[^"]+"' "$CREDENTIALS_FILE" \
    && grep -qE '^TWITCH_CLIENT_SECRET = "[^"]+"' "$CREDENTIALS_FILE"; then
    CREDENTIALS_STATUS="bundled"
    echo "note: bundling src/credentials.py; anyone with this Flatpak can extract the client secret." >&2
else
    CREDENTIALS_STATUS="MISSING or empty"
    echo "warning: API credentials are not bundled; the app will have no Twitch API access." >&2
fi

echo "Built $BUNDLE (Streamline ${APP_VERSION:-unknown}, runtime ${RUNTIME:-unknown}, credentials: $CREDENTIALS_STATUS)"
