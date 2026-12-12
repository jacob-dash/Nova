"""How app/plan_usage.py asks Anthropic: not too often, waiting out a 429, and
giving the last answer it read (with its age) when nothing newer can be read.
No network: httpx is replaced, and the sign-in is a made-up file."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from app import plan_usage, usage_watch as watch

ANSWER = {
    "five_hour": {"utilization": 12.0, "resets_at": "2099-01-01T13:00:00+00:00"},
    "seven_day": {"utilization": 82.0, "resets_at": "2099-01-03T13:00:00+00:00"},
    "limits": [
        {"kind": "session", "group": "session", "percent": 12, "resets_at": "2099-01-01T13:00:00+00:00",
         "scope": None, "is_active": False},
        {"kind": "weekly_all", "group": "weekly", "percent": 82, "resets_at": "2099-01-03T13:00:00+00:00",
         "scope": None, "is_active": False},
        {"kind": "weekly_scoped", "group": "weekly", "percent": 90, "resets_at": "2099-01-03T13:00:00+00:00",
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}, "is_active": True},
    ],
}
SECRET = "sk-not-a-real-sign-in"


def answered(status=200, data=None, headers=None):
    response = MagicMock(status_code=status, headers=headers or {})
    response.json.return_value = ANSWER if data is None else data
    return response


class Asking(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        plan_usage.forget()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(plan_usage.forget)
        credentials = Path(self.folder.name) / ".credentials.json"
        credentials.write_text(json.dumps({"claudeAiOauth": {
            "accessToken": SECRET, "subscriptionType": "max", "expiresAt": 1_900_000_000_000}}), encoding="utf-8")
        self.clock = 1_800_000_000.0
        self.get = AsyncMock(return_value=answered())
        client = MagicMock()
        client.return_value.__aenter__ = AsyncMock(return_value=MagicMock(get=self.get))
        client.return_value.__aexit__ = AsyncMock(return_value=False)
        for patcher in (patch.object(plan_usage, "CREDENTIALS", credentials), patch("httpx.AsyncClient", client),
                        patch.object(plan_usage.time, "time", lambda: self.clock), patch("builtins.print")):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_all_three_kinds_are_read(self):
        usage = await plan_usage.claude(fresh=True)
        self.assertTrue(usage["ok"])
        self.assertFalse(usage["stale"])
        lines = plan_usage.describe(usage, now=self.clock).splitlines()
        self.assertEqual(lines[0], "Claude plan usage (max plan):")
        for start in ("- 5-hour: 12% used, 88% left, resets ", "- weekly: 82% used, 18% left, resets ",
                      "- weekly Fable: 90% used, 10% left, resets "):
            self.assertTrue(any(line.startswith(start) for line in lines), start)

    async def test_fresh_callers_share_one_request_a_minute(self):
        for _ in range(5):
            self.assertTrue((await plan_usage.claude(fresh=True))["ok"])
            self.clock += 10
        self.assertEqual(self.get.await_count, 1)
        self.clock += plan_usage.MIN_GAP
        await plan_usage.claude(fresh=True)
        self.assertEqual(self.get.await_count, 2)
        await plan_usage.claude()             # not fresh: five minutes will do
        self.clock += plan_usage.KEEP - 30
        await plan_usage.claude()
        self.assertEqual(self.get.await_count, 2)

    async def test_a_429_gives_the_last_answer_with_its_age_and_waits_retry_after(self):
        await plan_usage.claude(fresh=True)
        self.get.return_value = answered(429, headers={"retry-after": "900"})
        self.clock += 600
        usage = await plan_usage.claude(fresh=True)
        self.assertTrue(usage["ok"] and usage["stale"])
        text = plan_usage.describe(usage, now=self.clock)
        self.assertIn("as last read 10 minutes ago", text)
        self.assertIn("- weekly Fable: 90% used, 10% left", text)
        self.assertIn("rate limiting", text)
        self.assertIn("asked again in about 15 minutes", text)
        self.assertNotIn("unknown", text)
        self.clock += 890                      # still inside Retry-After: Anthropic is left alone
        self.assertTrue((await plan_usage.claude(fresh=True))["stale"])
        self.assertEqual(self.get.await_count, 2)
        self.get.return_value = answered()
        self.clock += 20
        usage = await plan_usage.claude(fresh=True)
        self.assertFalse(usage["stale"])
        self.assertEqual(self.get.await_count, 3)

    async def test_without_retry_after_the_wait_doubles_and_ends_on_success(self):
        self.get.return_value = answered(429)
        waits = []
        for _ in range(6):
            await plan_usage.claude(fresh=True)
            waits.append(plan_usage._cache["wait_until"] - self.clock)
            self.clock = plan_usage._cache["wait_until"] + 1
        self.assertEqual(waits, [300, 600, 1200, 2400, 3600, 3600])
        self.get.return_value = answered()
        self.assertTrue((await plan_usage.claude(fresh=True))["ok"])
        self.assertEqual(plan_usage._cache["fails"], 0)

    def test_retry_after_may_be_a_date_and_is_kept_in_bounds(self):
        self.assertEqual(plan_usage._retry_after("Fri, 15 Jan 2027 08:01:40 GMT", 1_800_000_000.0), 100)
        self.assertEqual(plan_usage._retry_after("1", 0), plan_usage.MIN_GAP)
        self.assertEqual(plan_usage._retry_after("999999", 0), plan_usage.MAX_WAIT)
        self.assertIsNone(plan_usage._retry_after("soon", 0))
        self.assertIsNone(plan_usage._retry_after(None, 0))

    async def test_never_read_and_rate_limited_is_unknown_with_the_reason(self):
        self.get.return_value = answered(429)
        usage = await plan_usage.claude(fresh=True)
        self.assertFalse(usage["ok"])
        text = plan_usage.describe(usage)
        self.assertTrue(text.startswith("Claude plan usage: unknown. Anthropic is rate limiting"))
        self.assertIn("asked again in about 5 minutes", text)

    async def test_other_failures_also_keep_the_last_answer(self):
        await plan_usage.claude(fresh=True)
        for failure in (answered(503), answered(401), answered(200, data=["not", "an", "object"])):
            self.get.return_value = failure
            self.clock = max(self.clock, plan_usage._cache.get("wait_until", 0)) + 61
            usage = await plan_usage.claude(fresh=True)
            self.assertTrue(usage["ok"] and usage["stale"], failure.status_code)
            self.assertEqual(len(usage["windows"]), 3)

    async def test_a_limit_that_reset_since_is_not_shown_as_still_used(self):
        data = json.loads(json.dumps(ANSWER))
        data["five_hour"]["resets_at"] = "2027-01-15T09:00:00+00:00"     # 1,800,003,600: an hour after the first read
        self.get.return_value = answered(data=data)
        await plan_usage.claude(fresh=True)
        self.get.return_value = answered(429)
        self.clock += 2 * 3600
        text = plan_usage.describe(await plan_usage.claude(fresh=True), now=self.clock)
        self.assertIn("- 5-hour: was 12% used; it has reset since", text)
        self.assertIn("- weekly: 82% used", text)

    async def test_the_answer_is_shared_through_the_file_without_the_sign_in(self):
        store = str(Path(self.folder.name) / "plan_usage.json")
        with patch.object(plan_usage, "STORE", store):
            await plan_usage.claude(fresh=True)
            self.get.return_value = answered(429, headers={"retry-after": "600"})
            self.clock += 120
            await plan_usage.claude(fresh=True)
            kept = Path(store).read_text(encoding="utf-8")
            self.assertNotIn(SECRET, kept)
            self.assertNotIn("Bearer", kept)
            plan_usage.forget()                # another process: nothing in memory
            self.clock += 60
            usage = await plan_usage.claude(fresh=True)
        self.assertEqual(self.get.await_count, 2)          # it saw the other one's 429 and did not ask
        self.assertTrue(usage["ok"] and usage["stale"])
        self.assertEqual(usage["at"], 1_800_000_000.0)

    async def test_the_sign_in_is_never_printed_or_returned(self):
        self.get.return_value = answered(429)
        with patch("builtins.print") as printed:
            usage = await plan_usage.claude(fresh=True)
        self.assertNotIn(SECRET, json.dumps(usage) + repr(printed.call_args_list))

    async def test_the_watcher_decides_nothing_on_an_old_answer(self):
        data = json.loads(json.dumps(ANSWER))
        data["limits"][2]["percent"] = 100
        self.get.return_value = answered(data=data)
        await plan_usage.claude(fresh=True)
        self.get.return_value = answered(429)
        self.clock += 400
        state = watch.load(Path(self.folder.name) / "usage_watch.json")
        usage = await watch.look(state, {}, now=self.clock)
        self.assertTrue(usage["stale"])
        self.assertIsNone(state["trip"])
        self.assertIn("rate limiting", state["problem"])


if __name__ == "__main__":
    unittest.main()
