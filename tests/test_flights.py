"""Run with python -m unittest tests.test_flights."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app import brief, toolkit
from plugins import flights as fl

NOW = 1_796_546_500.0
MS = NOW * 1000
TOKEN = "admin-token-value"
WATCH = {"origin": "MYR", "dest": "TBS", "start": "2027-02-01", "end": "2027-03-31", "stayMin": 5, "stayMax": 21}
LINK = "https://www.google.com/travel/flights?hl=en&curr=USD&q=Flights%20from%20MYR%20to%20ATH"
SUMMARY = {
    "service": "flights", "watch": WATCH, "updated": MS,
    "roundTrip": {"singleTicket": 890, "best": {
        "price": 890, "route": "MYR > TBS", "tickets": 1, "leave": "2027-02-02T14:38", "arrive": "2027-02-03T17:50",
        "comeBack": "2027-02-17T06:40", "home": "2027-02-17T18:09", "stay": 15, "verifiedAt": MS - 600_000,
        "bookings": [{"from": "MYR", "to": "TBS", "price": 890, "kind": "rt", "links": [LINK],
                      "out": ["DL3182 MYR-ATL 2027-02-02T14:38"], "back": ["DL1093 ATL-MYR 2027-02-17T17:00"]}]}},
    "oneWay": {"singleTicket": 598, "best": {
        "price": 445, "route": "MYR > ATH > TBS", "tickets": 2, "leave": "2027-03-14T20:05", "arrive": "2027-03-17T01:05",
        "comeBack": None, "home": None, "stay": None, "verifiedAt": MS - 120_000,
        "bookings": [{"from": "MYR", "to": "ATH", "price": 352, "kind": "ow", "link": LINK, "flights": [["AA5248 MYR-CLT", "AA734 CLT-LHR"]]},
                     {"from": "ATH", "to": "TBS", "price": 93, "kind": "ow", "links": ["javascript:alert(1)"],
                      "out": ["PC1192 ATH-SAW"], "back": None}]}},
    "collector": {"phase": "collecting", "queued": 3656, "lastOk": MS - 60_000},
}
HISTORY = [
    {"t": MS - 30 * 3_600_000, "mode": "rt", "price": 940, "route": "MYR>IST>TBS"},
    {"t": MS - 26 * 3_600_000, "mode": "rt", "price": 890, "route": "MYR>TBS"},
    {"t": MS - 25 * 3_600_000, "mode": "ow", "price": 474, "route": "MYR>IST>TBS"},
    {"t": MS - 25 * 3_600_000, "mode": "ow", "price": 120, "route": "JFK>TBS"},   # an earlier watch
    {"t": MS - 2 * 3_600_000, "mode": "ow", "price": 445, "route": "MYR>ATH>TBS"},
    "junk",
]


class FlightsCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.down = False
        self.watch_reply = (200, {"ok": True, "watch": dict(WATCH, start="2027-04-01", end="2027-04-30")})
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        key = Path(folder.name) / "admin-token.txt"
        key.write_text(TOKEN + "\n", encoding="utf-8")
        self.ctx = SimpleNamespace(cfg={"flights_key_file": str(key)}, origin=None, web=False)

        def answer(request):
            self.requests.append(request)
            if self.down:
                raise httpx.ConnectError("refused")
            if request.method == "POST":
                return httpx.Response(self.watch_reply[0], json=self.watch_reply[1])
            return httpx.Response(200, json=SUMMARY if request.url.path == "/api/summary" else HISTORY)

        real = httpx.AsyncClient
        for target, value in ((fl.httpx, lambda **kw: real(transport=httpx.MockTransport(answer), **kw)),):
            patcher = patch.object(target, "AsyncClient", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        clock = patch.object(fl.time, "time", lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)


class ReadTests(FlightsCase):
    async def test_reports_both_trips_with_tickets_dates_and_links(self):
        text = await fl.flights({}, self.ctx)
        self.assertIn("watching MYR to TBS, leaving 2027-02-01 to 2027-03-31, round trips of 5 to 21 nights", text)
        self.assertIn("Best round trip: $890, MYR > TBS, 1 ticket. Leave Tue 2 Feb 2027 14:38", text)
        self.assertIn("come back Wed 17 Feb 2027 06:40, home Wed 17 Feb 2027 18:09; 15 nights", text)
        self.assertIn("Confirmed against real flights 10 minutes ago", text)
        self.assertIn("That is the cheapest single ticket too ($890)", text)
        self.assertIn("Best one way: $445, MYR > ATH > TBS, 2 separate tickets", text)
        self.assertIn("self-transfer on 2 separate tickets", text)
        self.assertIn("Ticket 2: ATH to TBS, $93 one way.", text)
        self.assertIn("Cheapest single ticket for comparison: $598, so the split trip saves $153.", text)
        self.assertEqual(text.count(f"Book: {LINK}"), 2)   # "links" and "link": both shapes Flights has sent
        self.assertIn("Out: DL3182 MYR-ATL 2027-02-02T14:38\n    Back: DL1093 ATL-MYR 2027-02-17T17:00", text)
        self.assertIn("Out: AA5248 MYR-CLT; AA734 CLT-LHR", text)
        self.assertNotIn("one way home", text)
        self.assertNotIn("javascript:", text)
        self.assertIn("3656 lookups queued, fare source last answered 1 minute ago.", text)
        self.assertNotIn("out of date", text)
        self.assertEqual([(r.method, r.url.path) for r in self.requests], [("GET", "/api/summary")])

    async def test_a_single_ticket_trip_is_never_called_a_self_transfer(self):
        text = "\n".join(fl._trip("round trip", SUMMARY["roundTrip"], NOW))
        self.assertNotIn("self-transfer", text)

    async def test_nothing_confirmed_yet_and_a_quiet_source(self):
        quiet = dict(SUMMARY, roundTrip={"best": None, "singleTicket": 910},
                     collector={"phase": "paused", "queued": 9, "lastOk": MS - 2 * 3_600_000})
        with patch.dict(SUMMARY, quiet, clear=True):
            text = await fl.flights({}, self.ctx)
        self.assertIn("Best round trip: nothing confirmed yet. The cheapest single ticket on the calendar is $910", text)
        self.assertIn("quiet for over an hour", text)

    async def test_the_way_home_is_reported_when_flights_sends_it(self):
        home = {"singleTicket": 835, "best": {
            "price": 507, "route": "TBS > ARN > MYR", "tickets": 2, "leave": "2027-02-01T06:05", "arrive": "2027-02-03T08:33",
            "verifiedAt": MS, "separateJourneys": True, "bookings": []}}
        with patch.dict(SUMMARY, {"oneWayHome": home}):
            text = await fl.flights({}, self.ctx)
        self.assertIn("Best one way home: $507, TBS > ARN > MYR, 2 separate tickets", text)
        self.assertIn("Confirmed against real flights under a minute ago", text)
        self.assertIn("separate journeys", text)
        self.assertEqual(text.count("self-transfer"), 2)

    async def test_not_running(self):
        self.down = True
        self.assertEqual(await fl.flights({}, self.ctx), fl.NOT_RUNNING)

    async def test_only_a_local_address_is_ever_asked(self):
        for url in ("https://flights.example.com", "http://127.0.0.1:8840/api", "http://user:pw@127.0.0.1:8840"):
            self.ctx.cfg["flights_url"] = url
            self.assertIn("has to be a local address", await fl.flights({}, self.ctx))
            self.assertIn("has to be a local address", await fl.flights_watch({"start": "2027-04-01"}, self.ctx))
        self.assertEqual(self.requests, [])

    async def test_the_page_address_is_given_when_set(self):
        self.ctx.cfg["flights_page"] = "https://flights.example.com"
        self.assertTrue((await fl.flights({}, self.ctx)).endswith("The page with every option: https://flights.example.com"))


class WatchTests(FlightsCase):
    async def test_sends_the_change_with_the_token_and_never_shows_it(self):
        text = await fl.flights_watch({"start": "2027-04-01", "end": "2027-04-30", "destination": "tbs", "max_nights": 14}, self.ctx)
        request = self.requests[-1]
        self.assertEqual((request.method, str(request.url)), ("POST", "http://127.0.0.1:8840/api/watch"))
        self.assertEqual(request.headers["x-admin-token"], TOKEN)
        self.assertEqual(json.loads(request.content), {"dest": "TBS", "start": "2027-04-01", "end": "2027-04-30", "stayMax": 14})
        self.assertIn("now watching MYR to TBS, leaving 2027-04-01 to 2027-04-30", text)
        self.assertNotIn(TOKEN, text)

    async def test_refused_from_the_page_over_the_internet(self):
        self.ctx.web = True
        text = await fl.flights_watch({"start": "2027-04-01"}, self.ctx)
        self.assertTrue(text.startswith("Not changed"))
        self.assertEqual(self.requests, [])

    async def test_bad_arguments_are_refused_before_anything_is_sent(self):
        for args, word in (({}, "Say what to change"), ({"origin": "Portland"}, "three-letter"),
                           ({"start": "April"}, "YYYY-MM-DD"), ({"start": "2027-04-01", "end": "2027-08-01"}, "at most 93 days"),
                           ({"start": "2027-04-10", "end": "2027-04-01"}, "end after it starts"),
                           ({"min_nights": 0}, "whole number"), ({"min_nights": 9, "max_nights": 3}, "cannot be more")):
            self.assertIn(word, await fl.flights_watch(args, self.ctx), args)
        self.assertEqual(self.requests, [])

    async def test_no_token_file_means_no_request(self):
        for cfg in ({}, {"flights_key_file": str(Path(tempfile.gettempdir()) / "no-such-flights-token.txt")}):
            self.ctx.cfg = cfg
            self.assertIn("Could not change the watch", await fl.flights_watch({"start": "2027-04-01"}, self.ctx))
        self.assertEqual(self.requests, [])

    async def test_what_flights_answers_is_passed_on(self):
        self.watch_reply = (400, {"error": "start and end must be dates 7 to 93 days apart"})
        self.assertIn("7 to 93 days apart", await fl.flights_watch({"start": "2027-04-01"}, self.ctx))
        self.watch_reply = (401, {"error": "admin token required"})
        text = await fl.flights_watch({"start": "2027-04-01"}, self.ctx)
        self.assertIn("did not accept the admin token", text)
        self.assertNotIn(TOKEN, text)
        self.down = True
        self.assertIn(fl.NOT_RUNNING, await fl.flights_watch({"start": "2027-04-01"}, self.ctx))

    def test_levels(self):
        self.assertEqual(toolkit.registry["flights"].approval, "safe")
        self.assertEqual(toolkit.registry["flights_watch"].approval, "ask")


class BriefTests(FlightsCase):
    def test_change_since_yesterday(self):
        fares = fl._fares(SUMMARY, HISTORY, NOW)
        self.assertEqual([(f["label"], f["price"], f["was"], f["tickets"]) for f in fares],
                         [("round trip", 890, 890, 1), ("one way", 445, 474, 2)])
        self.assertEqual(fl.fare_line(fares[0]), "round trip $890 (unchanged since yesterday)")
        self.assertEqual(fl.fare_line(fares[1]), "one way $445 on 2 separate tickets (down $29 since yesterday)")
        new = fl._fares(SUMMARY, HISTORY[-2:], NOW)
        self.assertEqual(fl.fare_line(new[0]), "round trip $890 (new since yesterday)")
        self.assertEqual(fl.fare_line(dict(fares[0], was=800)), "round trip $890 (up $90 since yesterday)")
        self.assertEqual(fl._fares({"watch": WATCH, "roundTrip": {"best": None}}, HISTORY, NOW), [])

    async def test_the_brief_gets_one_line(self):
        with patch.object(toolkit.ctx, "cfg", self.ctx.cfg), patch.object(brief.time, "time", lambda: NOW):
            section = await brief.flights(0)
            text = brief.as_text({"greeting": "Good morning", "date": "Sunday, December 6", "since_label": "8:00 AM",
                                  "sections": {"flights": {"title": "Flights", **section}}})
            self.assertTrue(text.endswith("Flights\nMYR to TBS: round trip $890 (unchanged since yesterday), "
                                          "one way $445 on 2 separate tickets (down $29 since yesterday)"))
            self.down = True
            with self.assertRaises(brief.Skip):
                await brief.flights(0)


if __name__ == "__main__":
    unittest.main()
