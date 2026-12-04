"""Offline checks for !steam (app/lookups/steam.py)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.lookups import steam
from app.lookups.common import LookupError_

SID = "76561197960287930"
XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><profile>
	<steamID64>76561197960287931</steamID64>
	<steamID><![CDATA[somebody]]></steamID>
	<privacyState>public</privacyState>
	<visibilityState>3</visibilityState>
	<avatarFull><![CDATA[https://avatars.fastly.steamstatic.com/abc_full.jpg]]></avatarFull>
	<vacBanned>0</vacBanned>
	<tradeBanState>None</tradeBanState>
	<isLimitedAccount>0</isLimitedAccount>
	<customURL><![CDATA[somebody]]></customURL>
	<memberSince>September 12, 2003</memberSince>
	<location><![CDATA[United States]]></location>
	<realname><![CDATA[Some Body]]></realname>
	<mostPlayedGames><mostPlayedGame><gameName><![CDATA[Half-Life 2]]></gameName>
	<hoursOnRecord>12.5</hoursOnRecord></mostPlayedGame></mostPlayedGames>
</profile>"""
MISSING_XML = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><response><error>'
               '<![CDATA[The specified profile could not be found.]]></error></response>')


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class SteamTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(steam, "key", return_value=""), patch.object(steam, "get_json", AsyncMock()) as called:
            for text in ("", "a", "123456", "two words", "https://steamcommunity.com/profiles/123", "bad!name"):
                self.assertIn("!steam", asyncio.run(steam.report(text)), text)
            called.assert_not_called()

    def test_input_kinds(self):
        self.assertEqual(steam.normalize(SID), ("id", SID))
        self.assertEqual(steam.normalize(f"https://steamcommunity.com/profiles/{SID}/"), ("id", SID))
        self.assertEqual(steam.normalize("steamcommunity.com/id/gaben"), ("name", "gaben"))
        self.assertEqual(steam.normalize("gaben"), ("name", "gaben"))

    def test_xml_report(self):
        with patch.object(steam, "key", return_value=""), \
                patch.object(steam, "get_json", AsyncMock(return_value=XML)) as called:
            text = asyncio.run(steam.report("somebody"))
        self.assertEqual(called.call_args.args[0], "https://steamcommunity.com/id/somebody/")
        self.assertTrue(called.call_args.kwargs["text"])
        self.assertIn("Steam profile: somebody", text)
        self.assertIn("SteamID64: 76561197960287931", text)
        self.assertIn("Real name: Some Body", text)
        self.assertIn("Created: September 12, 2003", text)
        self.assertIn("Bans: no VAC", text)
        self.assertIn("- Half-Life 2: 12.5 h on record", text)
        self.assertTrue(text.splitlines()[-1].startswith("Source:"))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_not_found_and_redirect(self):
        with patch.object(steam, "key", return_value=""), \
                patch.object(steam, "get_json", AsyncMock(return_value=MISSING_XML)):
            self.assertEqual(asyncio.run(steam.report("nobodyhere")), steam.NOT_FOUND)
        with patch.object(steam, "key", return_value=""), \
                patch.object(steam, "get_json", AsyncMock(side_effect=LookupError_("The service answered HTTP 302."))):
            self.assertEqual(asyncio.run(steam.report(SID)), steam.NOT_FOUND)

    def test_refuses_entity_tricks(self):
        evil = '<?xml version="1.0"?><!DOCTYPE p [<!ENTITY x "y">]><profile><steamID>&x;</steamID></profile>'
        with patch.object(steam, "key", return_value=""), \
                patch.object(steam, "get_json", AsyncMock(return_value=evil)):
            self.assertIn("will not read", asyncio.run(steam.report(SID)))

    def test_api_report(self):
        answers = {
            "ISteamUser/GetPlayerSummaries/v2/": {"response": {"players": [{
                "steamid": SID, "personaname": "Rabscuttle", "profileurl": f"https://steamcommunity.com/profiles/{SID}/",
                "communityvisibilitystate": 3, "timecreated": 1063407589, "loccountrycode": "US", "realname": "Gabe"}]}},
            "ISteamUser/ResolveVanityURL/v1/": {"response": {"success": 1, "steamid": SID}},
            "IPlayerService/GetSteamLevel/v1/": {"response": {"player_level": 42}},
            "ISteamUser/GetPlayerBans/v1/": {"players": [{"NumberOfVACBans": 1, "NumberOfGameBans": 0,
                                                          "DaysSinceLastBan": 100, "EconomyBan": "none"}]},
            "IPlayerService/GetOwnedGames/v1/": {"response": {"game_count": 3, "games": [
                {"appid": 1, "name": "Small", "playtime_forever": 60},
                {"appid": 2, "name": "Big", "playtime_forever": 6000},
                {"appid": 3, "name": "Mid", "playtime_forever": 600}]}},
        }

        async def fake(url, **kwargs):
            self.assertEqual(kwargs["params"]["key"], "SECRETKEY")
            return answers[url.removeprefix(steam.API + "/")]

        with patch.object(steam, "key", return_value="SECRETKEY"), patch.object(steam, "get_json", fake):
            text = asyncio.run(steam.report("gaben"))
        self.assertNotIn("SECRETKEY", text)
        self.assertIn("Steam profile: Rabscuttle", text)
        self.assertIn(f"SteamID64: {SID}", text)
        self.assertIn("Created: 2003-09-12", text)
        self.assertIn("Level: 42", text)
        self.assertIn("Bans: 1 VAC, no game bans, last 100 days ago", text)
        self.assertIn("Games owned: 3", text)
        self.assertLess(text.index("- Big"), text.index("- Mid"))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_service_failure_is_one_line(self):
        with patch.object(steam, "key", return_value=""), \
                patch.object(steam, "get_json", AsyncMock(side_effect=TimeoutError())):
            self.assertEqual(asyncio.run(steam.report(SID)), "The Steam lookup timed out. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
