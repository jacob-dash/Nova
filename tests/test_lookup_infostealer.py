"""Offline checks for !infostealer (app/lookups/infostealer.py). The samples
are trimmed copies of real Hudson Rock Cavalier answers (2026-12-03)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.lookups import infostealer
from app.lookups.common import LookupError_

FOUND = {
    "message": "This email address is associated with a computer that was infected by an info-stealer...",
    "stealers": [
        {"total_corporate_services": 8, "total_user_services": 141, "date_compromised": "2026-12-03T01:11:04.000Z",
         "stealer_family": "Generic Stealer", "computer_name": "PC (Admin)",
         "operating_system": "Windows 10 Pro 22H2 (Build 19045)",
         "malware_path": "C:\\Users\\Admin\\AppData\\Local\\Temp\\12818950101\\4BtqZz1.exe",
         "antiviruses": ["None"], "ip": "171.245.***.***",
         "top_passwords": ["T**********n", "1******@"], "top_logins": ["h*****@hotmail.com"]},
        {"total_corporate_services": 18, "total_user_services": 379, "date_compromised": "2026-11-28T11:45:20.000Z",
         "computer_name": "Not Found", "operating_system": "Not Found", "malware_path": "Not Found",
         "antiviruses": ["Windows Defender"], "ip": "Not Found",
         "top_passwords": ["S**********2"], "top_logins": ["v*************@gmail.com"],
         "password": "hunter2"},
    ],
    "total_corporate_services": 8, "total_user_services": 141}
NOT_FOUND = {"message": "This email address is not associated with a computer infected by an info-stealer.",
             "stealers": [], "total_corporate_services": 0, "total_user_services": 0}
DOMAIN = {"total": 32785, "totalStealers": 37514438, "employees": 571, "users": 31370, "third_parties": 844,
          "data": {"employees_urls": [{"occurrence": 261, "type": "Employee", "url": "https://sso.example.com/adfs/ls"}]},
          "totalUrls": 2997, "last_employee_compromised": "2026-11-24T23:56:00.000Z",
          "last_user_compromised": "2026-12-02T00:36:25.000Z",
          "antiviruses": {"total": 348, "list": [{"count": 2, "name": "Avast Antivirus"},
                                                 {"count": 4, "name": "Windows Defender"}]},
          "employeePasswords": {"totalPass": 751, "too_weak": {"qty": 207, "perc": 27.6}},
          "stealerFamilies": {"total": 30053, "Generic Stealer": 9994, "RedLine": 6918, "Lumma": 6008}}
EMPTY_DOMAIN = {"total": 0, "employees": 0, "users": 0, "third_parties": 0, "data": {"all_urls": []}}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class InfostealerTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(infostealer, "get_json", AsyncMock()) as called:
            for text in ("", "nodots", "a@b", "two words here", "username", "username a b", "not a domain"):
                self.assertIn("!infostealer", asyncio.run(infostealer.report(text)), text)
            called.assert_not_called()

    def test_kinds(self):
        self.assertEqual(infostealer.parse("Someone@Example.com"), ("email", "someone@example.com"))
        self.assertEqual(infostealer.parse("username admin"), ("username", "admin"))
        self.assertEqual(infostealer.parse("https://www.Example.com/path"), ("domain", "example.com"))

    def test_found_never_shows_credentials(self):
        with patch.object(infostealer, "get_json", AsyncMock(return_value=FOUND)) as called:
            text = asyncio.run(infostealer.report("someone@example.com"))
        self.assertTrue(called.call_args.args[0].endswith("search-by-email"))
        self.assertEqual(called.call_args.kwargs["params"], {"email": "someone@example.com"})
        self.assertIn("Infostealer record found", text)
        self.assertIn("2 infected machines", text)
        self.assertIn("Compromised: 2026-11-28 to 2026-12-03", text)
        self.assertIn("computer PC (Admin)", text)
        self.assertIn("malware Generic Stealer", text)
        self.assertIn("file 4BtqZz1.exe", text)
        self.assertIn("antivirus Windows Defender", text)
        self.assertNotIn("antivirus None", text)
        for secret in ("T**", "1***", "S***", "hotmail", "gmail", "hunter2", "171.245", "AppData"):
            self.assertNotIn(secret, text)
        self.assertIn("Hudson Rock", text.splitlines()[-1])
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_not_found(self):
        with patch.object(infostealer, "get_json", AsyncMock(return_value=NOT_FOUND)):
            text = asyncio.run(infostealer.report("username nobody"))
        self.assertTrue(text.startswith("No infostealer record found for that username."))

    def test_domain(self):
        with patch.object(infostealer, "get_json", AsyncMock(return_value=DOMAIN)) as called:
            text = asyncio.run(infostealer.report("example.com"))
        self.assertEqual(called.call_args.kwargs["params"], {"domain": "example.com"})
        self.assertIn("32,785 compromised machines", text)
        self.assertIn("Employees: 571", text)
        self.assertIn("Antivirus seen: Windows Defender (4), Avast Antivirus (2)", text)
        self.assertIn("Malware families: Generic Stealer 9,994, RedLine 6,918, Lumma 6,008", text)
        self.assertNotIn("sso.example.com", text)
        self.assertTrue(plain(text) and len(text) <= 1900)
        with patch.object(infostealer, "get_json", AsyncMock(return_value=EMPTY_DOMAIN)):
            self.assertIn("No infostealer record found for example.com",
                          asyncio.run(infostealer.report("example.com")))

    def test_service_failure_is_one_line(self):
        with patch.object(infostealer, "get_json", AsyncMock(side_effect=TimeoutError())):
            self.assertEqual(asyncio.run(infostealer.report("example.com")),
                             "The infostealer lookup timed out. Try again in a moment.")
        with patch.object(infostealer, "get_json", AsyncMock(side_effect=LookupError_("The service answered HTTP 400."))):
            self.assertIn("would not search", asyncio.run(infostealer.report("example.com")))


if __name__ == "__main__":
    unittest.main()
