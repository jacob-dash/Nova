"""Offline checks for !gravatar (app/lookups/gravatar.py)."""
import asyncio
import hashlib
import unittest
from unittest.mock import AsyncMock, patch

from app.lookups import gravatar

HASH = hashlib.sha256(b"someone@example.com").hexdigest()
PROFILE = {"hash": HASH, "display_name": "Some One", "profile_url": "https://gravatar.com/someone",
           "avatar_url": f"https://1.gravatar.com/avatar/{HASH}", "location": "Lisbon", "description": "Writes code.",
           "job_title": "Engineer", "company": "Example Co", "pronouns": "they/them",
           "verified_accounts": [{"service_type": "github", "service_label": "GitHub", "url": "https://github.com/someone",
                                  "is_hidden": False},
                                 {"service_type": "x", "service_label": "X", "url": "https://x.com/hidden", "is_hidden": True}]}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class GravatarTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(gravatar, "get_json", AsyncMock()) as called:
            for text in ("", "nobody", "a@b", "one@example.com two@example.com"):
                self.assertIn("!gravatar", asyncio.run(gravatar.report(text)))
            called.assert_not_called()

    def test_report_asks_by_hash_only(self):
        with patch.object(gravatar, "key", return_value=""), \
                patch.object(gravatar, "get_json", AsyncMock(return_value=PROFILE)) as called:
            text = asyncio.run(gravatar.report("  SomeOne@Example.com "))
        url = called.call_args.args[0]
        self.assertTrue(url.endswith(HASH))
        self.assertNotIn("example.com", url.lower())
        self.assertIsNone(called.call_args.kwargs.get("headers"))
        self.assertIn("Gravatar profile: Some One", text)
        self.assertIn("Job: Engineer at Example Co", text)
        self.assertIn("Pronouns: they/them", text)
        self.assertIn("- GitHub: https://github.com/someone", text)
        self.assertNotIn("x.com/hidden", text)
        self.assertIn(f"Hash (SHA-256): {HASH}", text)
        self.assertTrue(text.splitlines()[-1].startswith("Source:"))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_key_is_sent_but_never_shown(self):
        with patch.object(gravatar, "key", return_value="SECRETKEY123"), \
                patch.object(gravatar, "get_json", AsyncMock(return_value=PROFILE)) as called:
            text = asyncio.run(gravatar.report("someone@example.com"))
        self.assertEqual(called.call_args.kwargs["headers"], {"Authorization": "Bearer SECRETKEY123"})
        self.assertNotIn("SECRETKEY123", text)

    def test_no_profile(self):
        with patch.object(gravatar, "key", return_value=""), \
                patch.object(gravatar, "get_json", AsyncMock(return_value=None)):
            text = asyncio.run(gravatar.report("someone@example.com"))
        self.assertIn("No public Gravatar profile", text)
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_service_failure_is_one_line(self):
        with patch.object(gravatar, "key", return_value=""), \
                patch.object(gravatar, "get_json", AsyncMock(side_effect=TimeoutError())):
            self.assertEqual(asyncio.run(gravatar.report("someone@example.com")),
                             "The Gravatar lookup timed out. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
