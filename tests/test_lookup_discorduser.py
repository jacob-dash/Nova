"""Offline checks for !discorduser (app/lookups/discorduser.py). The token
reader is always patched: the real discord.env is never read here."""
import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from app.lookups import discorduser

ID = 80351110224678912
USER = {"id": str(ID), "username": "nelly", "global_name": "Nelly", "avatar": "a_" + "1" * 32,
        "banner": "2" * 32, "accent_color": 16711680, "public_flags": (1 << 0) | (1 << 9) | (1 << 22)}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class DiscordUserTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(discorduser, "bot_token", return_value="TOKEN"), \
                patch.object(discorduser, "get_json", AsyncMock()) as called:
            for text in ("", "123", "abc", "803511102246789121234", f"{ID} {ID}", "<#80351110224678912>"):
                self.assertIn("!discorduser", asyncio.run(discorduser.report(text)), text)
            called.assert_not_called()

    def test_creation_time(self):
        when, age = discorduser.created(ID, now=datetime(2026, 12, 3, tzinfo=timezone.utc))
        self.assertEqual(when.strftime("%Y-%m-%d %H:%M:%S"), "2015-08-10 17:26:37")
        self.assertTrue(age.startswith("11 years"))

    def test_without_token(self):
        with patch.object(discorduser, "bot_token", return_value=""), \
                patch.object(discorduser, "get_json", AsyncMock()) as called:
            text = asyncio.run(discorduser.report(f"<@!{ID}>"))
        called.assert_not_called()
        self.assertIn("Created: 2015-08-10 17:26:37 UTC", text)
        self.assertIn("needs the Discord bot token", text)
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_profile(self):
        with patch.object(discorduser, "bot_token", return_value="SECRET.TOKEN"), \
                patch.object(discorduser, "get_json", AsyncMock(return_value=USER)) as called:
            text = asyncio.run(discorduser.report(f"<@{ID}>"))
        self.assertEqual(called.call_args.args[0], f"https://discord.com/api/v10/users/{ID}")
        self.assertEqual(called.call_args.kwargs["headers"], {"Authorization": "Bot SECRET.TOKEN"})
        self.assertNotIn("SECRET", text)
        self.assertIn("Username: nelly", text)
        self.assertIn("Display name: Nelly", text)
        self.assertIn("Bot: no", text)
        self.assertIn(f"Avatar: https://cdn.discordapp.com/avatars/{ID}/a_{'1' * 32}.gif", text)
        self.assertIn(f"Banner: https://cdn.discordapp.com/banners/{ID}/{'2' * 32}.png", text)
        self.assertIn("Accent color: #ff0000", text)
        self.assertIn("Badges: Staff, Early Supporter, Active Developer", text)
        self.assertTrue(text.splitlines()[-1].startswith("Source:"))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_unknown_user(self):
        with patch.object(discorduser, "bot_token", return_value="T"), \
                patch.object(discorduser, "get_json", AsyncMock(return_value=None)):
            text = asyncio.run(discorduser.report(str(ID)))
        self.assertIn("Created:", text)
        self.assertIn("no user with this ID", text)

    def test_service_failure_is_one_line(self):
        with patch.object(discorduser, "bot_token", return_value="T"), \
                patch.object(discorduser, "get_json", AsyncMock(side_effect=TimeoutError())):
            self.assertEqual(asyncio.run(discorduser.report(str(ID))),
                             "The Discord user lookup timed out. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
