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

    async def test_rows_carry_the_reminder_id_and_say_what_can_be_written(self):
        first = date.today()
        due = datetime.combine(first, datetime.min.time()).timestamp() + 3600
        reminders = [{"text": "Mine", "due": due, "via": "Nova", "repeat": "", "id": 7}, {"text": "Bridge", "due": due, "via": "Discord"}]
        with patch.object(brief, "_tool", AsyncMock(return_value="(nothing on the calendar)")), patch.object(brief, "_all_reminders", return_value=reminders):
            result = await brief.schedule(first, 1)
        self.assertEqual({r["title"]: r["id"] for r in result["events"]}, {"Mine": 7, "Bridge": None})
        self.assertIs(result["writes"]["calendar"], False)   # nothing can add a calendar event


class ReminderRouteTests(unittest.TestCase):
    """The add and cancel routes hand the work to her own reminder tools and pass their answer on."""

    def client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(brief.make_router())
        return TestClient(app)

    def test_add_goes_through_set_reminder(self):
        tool = AsyncMock(return_value="Reminder set. #3: Dentist (tomorrow at 9:00 AM)")
        with patch.object(brief, "_tool", tool):
            reply = self.client().post("/api/schedule/reminders", json={"text": "  Dentist \n", "at": "2099-01-02 09:00", "repeat": "weekly", "in_minutes": 1})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(tool.call_args.args, ("set_reminder", {"text": "Dentist", "at": "2099-01-02 09:00", "repeat": "weekly"}))

    def test_a_refused_reminder_is_an_error_not_a_success(self):
        with patch.object(brief, "_tool", AsyncMock(return_value="Error: 2020-01-01 09:00 has already passed.")):
            reply = self.client().post("/api/schedule/reminders", json={"text": "x", "at": "2020-01-01 09:00"})
        self.assertEqual((reply.status_code, reply.json()["error"]), (400, "2020-01-01 09:00 has already passed."))
        with patch.object(brief, "_tool", AsyncMock(side_effect=ValueError("could not read 'soon' as a time"))):
            self.assertEqual(self.client().post("/api/schedule/reminders", json={"text": "x", "at": "soon"}).status_code, 400)

    def test_cancel_by_id(self):
        tool = AsyncMock(return_value="Cancelled.")
        with patch.object(brief, "_tool", tool):
            self.assertEqual(self.client().delete("/api/schedule/reminders/3").status_code, 200)
        self.assertEqual(tool.call_args.args, ("cancel_reminder", {"reminder_id": 3}))
        with patch.object(brief, "_tool", AsyncMock(return_value="No reminder with that id.")):
            self.assertEqual(self.client().delete("/api/schedule/reminders/3").status_code, 404)
        self.assertEqual(self.client().delete("/api/schedule/reminders/abc").status_code, 422)


if __name__ == "__main__":
    unittest.main()
