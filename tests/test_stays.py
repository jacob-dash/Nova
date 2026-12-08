"""Hotels and rental cars through Flights (plugins/stays.py). Flights' answers are faked."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app import llm, toolkit, tools  # noqa: F401 (llm loads the plugins in order)

g = toolkit.registry["hotels"].handler.__globals__
CTX = SimpleNamespace(cfg={"flights_page": "https://flights.example"})

HOTELS = {
    "place": "Philadelphia", "checkin": "2026-12-11", "checkout": "2026-12-13", "nights": 2, "adults": 2,
    "link": "https://www.google.com/travel/hotels?q=philadelphia",
    "hotels": [
        {"name": "Apple Hostels", "total": 128, "nightly": 64, "rating": 4.3, "reviews": 900},
        {"name": "Budget Inn", "total": 150, "nightly": 75, "stars": 2, "rating": 3.6, "reviews": 210},
        {"name": "The Grand", "total": 610, "nightly": 305, "stars": 5, "rating": 4.8, "reviews": 2400, "deal": "22% less than usual"},
    ],
}
CARS = {
    "place": "MCO", "pickup": "2026-12-12", "dropoff": "2026-12-13", "pickupHour": 10, "dropoffHour": 10, "days": 1,
    "count": 2, "complete": False, "link": "https://www.kayak.com/cars/MCO",
    "classes": [{"class": "Economy", "from": 38}, {"class": "SUV", "from": 61}],
    "cars": [
        {"car": "Kia Rio", "class": "Economy", "total": 38, "perDay": 38, "agency": "Budget", "site": "Priceline",
         "freeCancellation": True},
        {"car": "Toyota RAV4", "class": "SUV", "total": 61, "perDay": 61, "agency": "Alamo", "automatic": True},
    ],
}


def call(name, args, ask=None, trip=None):
    patches = [patch.dict(g, _ask=ask or AsyncMock(return_value=(200, HOTELS)))]
    if trip is not None:
        patches.append(patch.dict(g, _trip=AsyncMock(return_value=trip)))
    for p in patches:
        p.start()
    try:
        return asyncio.run(toolkit.registry[name].handler(args, CTX)), patches[0]
    finally:
        for p in patches:
            p.stop()


class HotelTests(unittest.TestCase):
    def test_cheapest_first_with_totals_and_marks_untrusted(self):
        ask = AsyncMock(return_value=(200, HOTELS))
        out, _ = call("hotels", {"place": "Philadelphia", "check_in": "2026-12-11", "check_out": "2026-12-13"}, ask)
        self.assertIn("Hotels in Philadelphia, Fri 11 Dec 2026 to Sun 13 Dec 2026, 2 nights", out)
        self.assertIn("Apple Hostels: $128 total ($64 a night)", out)
        self.assertLess(out.index("Apple Hostels"), out.index("The Grand"))
        self.assertIn("untrusted", out)
        self.assertIn("https://flights.example/#stays", out)
        self.assertEqual(ask.await_args.args[1:], ("/api/hotels", {"place": "Philadelphia", "checkin": "2026-12-11",
                                                                    "checkout": "2026-12-13", "adults": None}))

    def test_sort_by_rating(self):
        out, _ = call("hotels", {"place": "x", "check_in": "2026-12-11", "check_out": "2026-12-13", "sort": "rating"})
        self.assertLess(out.index("The Grand"), out.index("Apple Hostels"))

    def test_dates_from_the_cheapest_trip(self):
        from datetime import datetime
        ask = AsyncMock(return_value=(200, HOTELS))
        out, _ = call("hotels", {}, ask, trip=("TBS", datetime(2026, 12, 11, 15), datetime(2026, 12, 18, 9)))
        self.assertIn("taken from the cheapest round trip", out)
        self.assertEqual(ask.await_args.args[2]["place"], "TBS")
        self.assertEqual(ask.await_args.args[2]["checkout"], "2026-12-18")

    def test_without_trip_or_dates_it_asks(self):
        out, _ = call("hotels", {"place": "Rome"}, trip=False)   # Flights has no confirmed trip
        self.assertIn("Say where and the dates", out)

    def test_bad_input_is_not_searched(self):
        ask = AsyncMock()
        for args in ({"place": "x", "check_in": "Friday", "check_out": "2026-12-13"},
                     {"place": "x", "check_in": "2026-12-11", "check_out": "2026-12-13", "adults": 9}):
            out, _ = call("hotels", args, ask)
            self.assertTrue(out.startswith("Not searched"), out)
        ask.assert_not_awaited()

    def test_flights_down_or_failing(self):
        out, _ = call("hotels", {"place": "x", "check_in": "2026-12-11", "check_out": "2026-12-13"},
                      AsyncMock(side_effect=httpx.ConnectError("refused")))
        self.assertEqual(out, g["NOT_RUNNING"])
        out, _ = call("hotels", {"place": "x", "check_in": "2026-12-11", "check_out": "2026-12-13"},
                      AsyncMock(return_value=(502, {"error": "Google changed its page", "link": "https://g.example"})))
        self.assertIn("The hotel search failed: Google changed its page", out)
        self.assertIn("https://g.example", out)

    def test_only_a_local_flights_server(self):
        bad = SimpleNamespace(cfg={"flights_url": "https://evil.example"})
        with self.assertRaises(g["SetupError"]):
            g["_base"](bad)
        self.assertEqual(g["_base"](SimpleNamespace(cfg={})), "http://127.0.0.1:8840")


class CarTests(unittest.TestCase):
    def test_offers_by_price_and_size(self):
        ask = AsyncMock(return_value=(200, CARS))
        out, _ = call("car_rental", {"place": "MCO", "pick_up": "2026-12-12", "drop_off": "2026-12-13",
                                     "pick_up_time": "10:00"}, ask)
        self.assertIn("Cheapest by size: Economy $38, SUV $61", out)
        self.assertIn("Kia Rio (Economy): $38 total ($38 a day), Budget via Priceline, free cancellation", out)
        self.assertIn("still searching", out)
        params = ask.await_args.args[2]
        self.assertEqual((params["pickupHour"], params["dropoffHour"]), (10, 10))   # same hour, no extra day

    def test_times_from_the_cheapest_trip(self):
        from datetime import datetime
        ask = AsyncMock(return_value=(200, CARS))
        call("car_rental", {}, ask, trip=("MCO", datetime(2026, 12, 12, 9, 30), datetime(2026, 12, 13, 18)))
        params = ask.await_args.args[2]
        self.assertEqual((params["pickupHour"], params["dropoffHour"]), (10, 16))

    def test_bad_hour(self):
        out, _ = call("car_rental", {"place": "MCO", "pick_up": "2026-12-12", "drop_off": "2026-12-13",
                                     "pick_up_time": "25"}, AsyncMock())
        self.assertIn("hour from 0 to 23", out)


class FoundOnDemandTests(unittest.TestCase):
    def test_hotels_and_cars_are_found_by_find_tools(self):
        self.assertIn("hotels", tools._search("cheap hotel in philadelphia"))
        self.assertIn("car_rental", tools._search("rental car orlando"))
        self.assertIn("hotels", tools.ON_DEMAND)


if __name__ == "__main__":
    unittest.main()
