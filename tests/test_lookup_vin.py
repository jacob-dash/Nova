"""Offline checks for !vin (app/lookups/vin.py)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.lookups import vin

CAR = {"ModelYear": "2003", "Make": "HONDA", "Model": "Accord", "Trim": "EX-V6", "BodyClass": "Coupe",
       "Manufacturer": "AMERICAN HONDA MOTOR CO., INC.", "DisplacementL": "3.0", "EngineCylinders": "6",
       "FuelTypePrimary": "Gasoline", "PlantCity": "MARYSVILLE", "PlantCountry": "UNITED STATES (USA)",
       "ErrorCode": "0", "Doors": "Not Applicable"}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class VinTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(vin, "get_json", AsyncMock()) as called:
            for text in ("", "ABC", "1HGCM82633A00435O", "1HGCM82633A004352 extra"):
                self.assertIn("!vin", asyncio.run(vin.report(text)))
            called.assert_not_called()

    def test_check_digit(self):
        self.assertTrue(vin.check_digit_ok("1HGCM82633A004352"))
        self.assertFalse(vin.check_digit_ok("1HGCM82643A004352"))

    def test_report(self):
        answers = AsyncMock(side_effect=[{"Results": [CAR]},
                                         {"results": [{"NHTSACampaignNumber": "04V176000", "ReportReceivedDate": "2004-04-01",
                                                       "Component": "AIR BAGS"}]}])
        with patch.object(vin, "get_json", answers):
            text = asyncio.run(vin.report("<1hgcm82633a004352>"))
        self.assertIn("VIN 1HGCM82633A004352: 2003 HONDA Accord EX-V6", text)
        self.assertIn("Engine: 3.0 L 6 cylinders Gasoline", text)
        self.assertIn("04V176000", text)
        self.assertNotIn("Doors", text)
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_service_failure_is_one_line(self):
        with patch.object(vin, "get_json", AsyncMock(side_effect=TimeoutError())):
            self.assertEqual(asyncio.run(vin.report("1HGCM82633A004352")),
                             "The VIN lookup timed out. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
