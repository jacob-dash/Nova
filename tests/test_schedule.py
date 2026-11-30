import unittest
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, patch

from app import brief


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_calendar_nova_and_discord_share_one_timeline(self):
        first = date(2026, 12, 31)
        due = datetime(2026, 12, 31, 9).timestamp()
        reminders = [
            {"text": "Nova daily", "due": due, "via": "Nova", "repeat": "daily"},
            {"text": "Discord call", "due": due + 1800, "via": "Discord"},
        ]
        calendar = AsyncMock(return_value="- Thu Dec 31, 10:00 AM to 11:00 AM: Appointment (at Office) [Personal]\n- Thu Dec 31, all day: Holiday [Holidays]")
        with patch.object(brief, "_tool", calendar), patch.object(brief, "_all_reminders", return_value=reminders), patch.object(brief, "_since", side_effect=AssertionError("Must not mark the brief viewed")):
            result = await brief.schedule(first, 2)
        self.assertEqual(len(calendar.call_args_list), 2)
        self.assertEqual(calendar.call_args_list[1].args[1]["start"], "2027-01-01")
        rows = result["events"]
        self.assertEqual([r["at"] for r in rows], sorted(r["at"] for r in rows))
        self.assertTrue(any(r["source"] == "Discord" for r in rows))
        self.assertTrue(any(r.get("projected") and r["date"] == "2027-01-01" for r in rows))
        self.assertTrue(any(r["kind"] == "holiday" and r["allDay"] for r in rows))
        self.assertTrue(any(r.get("place") == "Office" for r in rows))

    async def test_calendar_failure_keeps_overdue_and_far_future_reminders(self):
        first = date.today()
        past = datetime.combine(first - timedelta(days=2), datetime.min.time()).timestamp()
        later = datetime.combine(first + timedelta(days=30), datetime.min.time()).timestamp()
        reminders = [{"text": "Held reminder", "due": past, "via": "Discord"}, {"text": "Next month", "due": later, "via": "Nova"}]
        with patch.object(brief, "_tool", AsyncMock(side_effect=brief.Skip("Calendar is switched off"))), patch.object(brief, "_all_reminders", return_value=reminders):
            result = await brief.schedule(first, 42)
        self.assertEqual(len(result["events"]), 2)
        self.assertTrue(result["events"][0]["late"])
        self.assertEqual(result["notes"], ["Calendar is switched off"])

    async def test_repeat_projection_stays_within_requested_range(self):
        first = date.today()
        old = datetime.combine(first - timedelta(days=100), datetime.min.time()).timestamp()
        with patch.object(brief, "_tool", AsyncMock(return_value="(nothing on the calendar)")), patch.object(brief, "_all_reminders", return_value=[{"text": "Hourly", "due": old, "via": "Nova", "repeat": "hourly"}]):
            result = await brief.schedule(first, 2)
        projected = [r for r in result["events"] if r.get("projected")]
        self.assertEqual(len(projected), 48)
        self.assertTrue(all(first.isoformat() <= r["date"] < (first + timedelta(days=2)).isoformat() for r in projected))


if __name__ == "__main__":
    unittest.main()
