"""Unit tests for Twitch credential loading (no display required)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import credentials_loader


class CredentialLoaderTests(unittest.TestCase):
    def test_load_uses_local_credentials(self):
        with mock.patch.object(
            credentials_loader,
            "_local_credentials",
            return_value=("client-id", "client-secret"),
        ):
            self.assertEqual(
                credentials_loader.load_twitch_credentials(),
                ("client-id", "client-secret"),
            )

    def test_missing_credentials_return_empty_strings(self):
        with mock.patch.object(
            credentials_loader, "_local_credentials", return_value=("", "")
        ):
            self.assertEqual(
                credentials_loader.load_twitch_credentials(), ("", "")
            )

    def test_local_credentials_strip_strings(self):
        class _FakeLocal:
            TWITCH_CLIENT_ID = " client-id "
            TWITCH_CLIENT_SECRET = " client-secret "

        with mock.patch.dict(sys.modules, {"src.credentials": _FakeLocal()}):
            self.assertEqual(
                credentials_loader._local_credentials(),
                ("client-id", "client-secret"),
            )

    def test_local_credentials_sanitize_non_strings(self):
        class _FakeLocal:
            TWITCH_CLIENT_ID = None
            TWITCH_CLIENT_SECRET = 123

        with mock.patch.dict(
            sys.modules, {"src.credentials": _FakeLocal()}
        ):
            self.assertEqual(
                credentials_loader._local_credentials(), ("", "")
            )


if __name__ == "__main__":
    unittest.main()
