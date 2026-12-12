"""The Claude usage watcher (app/usage_watch.py): reading the limits without a
model call, when it trips, and what it resumes on the other model."""
import json
import tempfile
import unittest
from datetime import datetime, UTC
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from app import plan_usage, t3, usage_watch as watch

NOW = 1_800_000_000.0
OPUS = {"provider": "claudeAgent", "label": "Claude", "slug": "claude-opus-5-5", "name": "Claude Opus 5.5"}
CFG = {"t3_provider": "claudeAgent"}


def answer(fable=71, everything=41, active="fable"):
    """Anthropic's usage answer, cut down to what is read."""
    return {
        "five_hour": None,
        "seven_day": {"utilization": float(everything), "resets_at": "2026-12-07T13:00:00+00:00"},
        "limits": [
            {"kind": "weekly_all", "group": "weekly", "percent": everything, "resets_at": "2026-12-07T13:00:00+00:00",
             "scope": None, "is_active": active == "all"},
            {"kind": "weekly_scoped", "group": "weekly", "percent": fable, "resets_at": "2026-12-07T13:00:00+00:00",
             "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}, "is_active": active == "fable"},
        ],
    }


def usage(**how):
    data = answer(**how)
    return dict(ok=True, plan="max", windows=plan_usage.parse(data), limits=plan_usage.limits(data), note="")


def iso(seconds_ago):
    return datetime.fromtimestamp(NOW - seconds_ago, UTC).isoformat().replace("+00:00", "Z")


def thread(tid, status="failed", model="claude-fable-5-2", ago=60):
    return {"threadId": tid, "title": f"job {tid}", "status": status, "project": "nova", "model": model,
            "updatedAt": iso(ago)}


def fresh():
    return watch.load(Path("nowhere") / "usage_watch.json")


def texts(state):
    return [item["text"] for item in state["news"]]


class LimitsTests(unittest.TestCase):
    def test_limits_are_read_with_model_and_the_one_in_use(self):
        found = plan_usage.limits(answer())
        self.assertEqual([(l["name"], l["model"], l["percent"], l["active"]) for l in found],
                         [("weekly", "", 41.0, False), ("Fable weekly", "Fable", 71.0, True)])
        self.assertEqual(watch.in_use(found)["name"], "Fable weekly")

    def test_an_answer_without_the_list_falls_back_to_the_windows(self):
        found = plan_usage.limits({"five_hour": {"utilization": 100.0, "resets_at": "x"},
                                   "seven_day_opus": {"utilization": 30.0, "resets_at": "y"}})
        self.assertEqual([(l["name"], l["model"], l["active"]) for l in found],
                         [("5-hour", "", False), ("weekly Opus", "Opus", False)])
        self.assertEqual(watch.in_use(found)["name"], "5-hour")     # unmarked: the fullest one
        self.assertIsNone(watch.in_use([]))


class PollingTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_look_is_one_get_to_the_usage_endpoint_and_no_model_call(self):
        plan_usage.forget()
        self.addCleanup(plan_usage.forget)
        reply = MagicMock(status_code=200)
        reply.json.return_value = answer()
        with tempfile.TemporaryDirectory() as folder:
            credentials = Path(folder) / ".credentials.json"
            credentials.write_text(json.dumps({"claudeAiOauth": {"accessToken": "t", "subscriptionType": "max"}}))
            with patch.object(plan_usage, "CREDENTIALS", credentials), patch("httpx.AsyncClient") as client, \
                    patch.object(t3, "_t3", AsyncMock()) as cli, patch.object(t3, "continue_on_model", AsyncMock()) as sent:
                get = client.return_value.__aenter__.return_value.get = AsyncMock(return_value=reply)
                client.return_value.__aenter__.return_value.post = AsyncMock()
                state = fresh()
                with patch.object(plan_usage.time, "time", return_value=NOW):
                    await watch.look(state, CFG, NOW)
                with patch.object(plan_usage.time, "time", return_value=NOW + 120):
                    await watch.look(state, CFG, NOW + 120)
        self.assertEqual(get.await_count, 2)                        # asked again each look, not from the 5-minute cache
        self.assertEqual({call.args[0] for call in get.await_args_list}, {plan_usage.URL})
        client.return_value.__aenter__.return_value.post.assert_not_awaited()
        cli.assert_not_awaited()                                    # T3 Code is left alone until a trip
        sent.assert_not_awaited()
        self.assertEqual(state["in_use"], {"name": "Fable weekly", "percent": 71.0})
        self.assertIsNone(state["trip"])
        self.assertEqual(state["news"], [])

    async def test_a_failed_look_never_trips_and_never_clears(self):
        state = fresh()
        with patch.object(plan_usage, "claude", AsyncMock(return_value=usage(fable=100))), \
                patch.object(watch, "resume", AsyncMock()):
            await watch.look(state, CFG, NOW)
        failed = dict(ok=False, plan="max", windows=[], note="Could not reach Anthropic (ConnectError).")
        with patch.object(plan_usage, "claude", AsyncMock(return_value=failed)), \
                patch.object(watch, "resume", AsyncMock()) as resume:
            await watch.look(state, CFG, NOW + 120)
            unknown = fresh()
            await watch.look(unknown, CFG, NOW)
        self.assertIsNotNone(state["trip"])
        self.assertIn("Could not reach", state["problem"])
        resume.assert_not_awaited()
        self.assertIsNone(unknown["trip"])


class TriggerTests(unittest.TestCase):
    def test_it_trips_at_zero_left_and_only_once(self):
        state = fresh()
        self.assertIsNone(watch.trigger(state, usage(fable=99)["limits"], NOW))
        trip = watch.trigger(state, usage(fable=100)["limits"], NOW)
        self.assertEqual((trip["name"], trip["model"], trip["at"]), ("Fable weekly", "Fable", NOW))
        self.assertIsNone(watch.trigger(state, usage(fable=100)["limits"], NOW + 120))
        self.assertIsNone(watch.trigger(state, usage(fable=104)["limits"], NOW + 240))

    def test_only_the_limit_in_use_trips(self):
        state = fresh()
        self.assertIsNone(watch.trigger(state, usage(fable=100, everything=41, active="all")["limits"], NOW))
        self.assertEqual(watch.trigger(state, usage(fable=50, everything=100, active="all")["limits"], NOW)["model"], "")

    def test_it_is_armed_again_once_the_limit_is_counted_below_full(self):
        state = fresh()
        watch.trigger(state, usage(fable=100)["limits"], NOW)
        self.assertFalse(watch.cleared(state, usage(fable=100)["limits"]))
        self.assertTrue(watch.cleared(state, usage(fable=3)["limits"]))
        self.assertIsNotNone(watch.trigger(state, usage(fable=100)["limits"], NOW + 9000))
        self.assertTrue(watch.cleared(state, []))                   # a limit no longer listed has reset

    def test_a_second_limit_running_out_replaces_the_trip(self):
        state = fresh()
        watch.trigger(state, usage(fable=100)["limits"], NOW)
        other = watch.trigger(state, usage(fable=100, everything=100, active="all")["limits"], NOW + 60)
        self.assertEqual(other["name"], "weekly")

    def test_the_other_model_is_blocked_by_its_own_limit_or_one_for_every_model(self):
        self.assertEqual(watch.blocked(usage(fable=100)["limits"], "opus 5.5"), "")
        self.assertIn("weekly limit", watch.blocked(usage(everything=100)["limits"], "opus 5.5"))
        self.assertIn("Fable weekly", watch.blocked(usage(fable=100)["limits"], "Claude Fable 5.2"))
        opus_out = plan_usage.limits({"seven_day_opus": {"utilization": 100.0, "resets_at": ""}})
        self.assertIn("weekly Opus", watch.blocked(opus_out, "opus 5.5"))


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.state = fresh()
        self.trip = watch.trigger(self.state, usage(fable=100)["limits"], NOW)

    def test_which_threads_count_as_interrupted(self):
        threads = [
            thread("failed"), thread("stopped", "interrupted"), thread("ended", "completed"),
            thread("working", "running"), thread("cancelled", "cancelled"),
            thread("old", ago=watch.GRACE_SECONDS + 60), thread("just-before", ago=watch.GRACE_SECONDS - 60),
            thread("sonnet", model="claude-sonnet-5-5"), thread("opus", model="claude-opus-5-5"),
            thread("gpt", model="gpt-6-astra"), thread("done-already"), thread("gave-up"),
        ]
        self.trip["resumed"]["done-already"] = {}
        self.trip["tries"]["gave-up"] = watch.MAX_TRIES
        sure, maybe = watch.candidates(threads, self.trip, "claude-opus-5-5")
        self.assertEqual([t["threadId"] for t in sure], ["failed", "just-before"])
        self.assertEqual([t["threadId"] for t in maybe], ["stopped", "ended"])

    def test_a_limit_for_every_model_covers_every_claude_thread_but_the_other_model(self):
        trip = watch.trigger(self.state, usage(everything=100, active="all")["limits"], NOW)
        threads = [thread("fable"), thread("sonnet", model="claude-sonnet-5-5"),
                   thread("opus", model="claude-opus-5-5"), thread("gpt", model="gpt-6-astra")]
        sure, _ = watch.candidates(threads, trip, "claude-opus-5-5")
        self.assertEqual([t["threadId"] for t in sure], ["fable", "sonnet"])

    def test_a_limit_notice_is_told_from_an_answer(self):
        said = lambda text, error=None: {"error": error, "messages": [{"role": "user", "text": "rate limit?"},   # noqa: E731
                                                                      {"role": "assistant", "text": text}]}
        self.assertTrue(watch.looks_limited(said("You've hit your limit. It resets Monday 13:00.")))
        self.assertTrue(watch.looks_limited(said("", {"message": "Claude usage limit reached"})))
        self.assertFalse(watch.looks_limited(said("Done: the tests pass.")))
        self.assertFalse(watch.looks_limited(said("I raised the rate limit of the API. " + "x" * watch.NOTICE_CHARS)))
        self.assertFalse(watch.looks_limited({"messages": []}))


class ResumeTests(unittest.IsolatedAsyncioTestCase):
    def patched(self, limits_usage, threads, detail=None, send=None):
        self.send = send or AsyncMock()
        self.shown = AsyncMock(return_value=detail or {"messages": []})
        return (
            patch.object(plan_usage, "claude", AsyncMock(return_value=limits_usage)),
            patch.object(t3, "pick_model", MagicMock(return_value=OPUS)),
            patch.object(t3, "all_threads", AsyncMock(return_value=(threads, []))),
            patch.object(t3, "thread_detail", self.shown),
            patch.object(t3, "continue_on_model", self.send),
        )

    async def look(self, state, *args, now=NOW, **more):
        targets = self.patched(*args, **more)
        for target in targets:
            target.start()
        try:
            await watch.look(state, CFG, now)
        finally:
            for target in targets:
                target.stop()

    async def test_trip_then_the_same_thread_continues_on_opus(self):
        state = fresh()
        await self.look(state, usage(fable=100), [thread("a"), thread("b", "running"), thread("c", model="claude-opus-5-5")])
        self.send.assert_awaited_once()
        tid, provider, model, message = self.send.await_args.args
        self.assertEqual((tid, provider, model), ("a", "claudeAgent", "claude-opus-5-5"))   # the thread itself, not a new one
        self.assertIn("Continue the unfinished task", message)
        self.assertIn("do not start over", message)
        self.assertIn("Fable weekly limit", message)
        told = texts(state)
        self.assertEqual(len(told), 2)
        self.assertIn("tripped: the Claude Fable weekly limit is at 0% left", told[0])
        self.assertIn("continue on opus 5.5", told[0])
        self.assertIn('Work resumed: "job a" in the nova project continues on Claude Opus 5.5', told[1])
        self.assertTrue(all(text.isascii() for text in told))
        self.assertEqual(list(state["trip"]["resumed"]), ["a"])

    async def test_a_thread_is_resumed_once_and_later_stops_are_picked_up(self):
        state = fresh()
        await self.look(state, usage(fable=100), [thread("a"), thread("b", "running")])
        await self.look(state, usage(fable=100), [thread("a"), thread("b", "failed", ago=-100)], now=NOW + 120)
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[0], "b")
        self.assertEqual(list(state["trip"]["resumed"]), ["a", "b"])
        self.assertEqual(sum("tripped" in text for text in texts(state)), 1)

    async def test_an_ended_turn_is_resumed_only_when_it_ended_on_a_limit_notice(self):
        state = fresh()
        await self.look(state, usage(fable=100), [thread("a", "completed")],
                        detail={"messages": [{"role": "assistant", "text": "All done, tests pass."}]})
        self.send.assert_not_awaited()
        await self.look(state, usage(fable=100), [thread("a", "completed")], now=NOW + 120,
                        detail={"messages": [{"role": "assistant", "text": "You've hit your limit."}]})
        self.send.assert_awaited_once()

    async def test_nothing_is_sent_while_the_other_model_is_out_too(self):
        state = fresh()
        await self.look(state, usage(everything=100, active="all"), [thread("a")])
        self.send.assert_not_awaited()
        await self.look(state, usage(everything=100, active="all"), [thread("a")], now=NOW + 120)
        self.send.assert_not_awaited()
        self.assertEqual(sum("Nothing is resumed on opus 5.5 yet" in text for text in texts(state)), 1)
        await self.look(state, usage(everything=2, active="all"), [thread("a")], now=NOW + 240)   # the week turned over
        self.send.assert_awaited_once()
        self.assertIsNone(state["trip"])
        self.assertEqual(list(state["last_trip"]["resumed"]), ["a"])

    async def test_no_sign_in_is_said_once_and_tried_again(self):
        state = fresh()
        refused = AsyncMock(side_effect=t3.NotSignedIn())
        await self.look(state, usage(fable=100), [thread("a"), thread("b")], send=refused)
        await self.look(state, usage(fable=100), [thread("a"), thread("b")], send=refused, now=NOW + 120)
        self.assertEqual(sum("has not approved Nova" in text for text in texts(state)), 1)
        self.assertEqual(state["trip"]["tries"], {})
        await self.look(state, usage(fable=100), [thread("a"), thread("b")], now=NOW + 240)
        self.assertEqual(self.send.await_count, 2)

    async def test_a_thread_that_will_not_take_it_is_given_up_after_three_tries(self):
        state = fresh()
        broken = AsyncMock(side_effect=RuntimeError("thread is busy"))
        for turn in range(5):
            await self.look(state, usage(fable=100), [thread("a")], send=broken, now=NOW + 120 * turn)
        self.assertEqual(broken.await_count, watch.MAX_TRIES)
        self.assertEqual(state["trip"]["tries"], {"a": watch.MAX_TRIES})
        self.assertEqual(sum('Could not resume "job a"' in text for text in texts(state)), 1)

    async def test_an_unknown_model_name_is_said_once_and_nothing_is_sent(self):
        state = fresh()
        with patch.object(plan_usage, "claude", AsyncMock(return_value=usage(fable=100))), \
                patch.object(t3, "models", return_value=[OPUS]), \
                patch.object(t3, "all_threads", AsyncMock()) as listed, \
                patch.object(t3, "continue_on_model", AsyncMock()) as sent:
            await watch.look(state, {**CFG, "usage_watch_model": "gemini ultra"}, NOW)
            await watch.look(state, {**CFG, "usage_watch_model": "gemini ultra"}, NOW + 120)
        listed.assert_not_awaited()
        sent.assert_not_awaited()
        self.assertEqual(sum("cannot resume work" in text for text in texts(state)), 1)


class ContinueTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_model_is_set_on_the_thread_and_then_the_message_is_sent(self):
        calls = []

        class Mcp:
            def __init__(self, http, origin, token):
                calls.append(("token", token))

            async def open(self):
                calls.append(("open",))

            async def call(self, tool, **args):
                calls.append((tool, args))

        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "t3-mcp.key"
            with patch.object(t3, "MCP_TOKEN", key), patch.object(t3, "_origin", return_value="http://127.0.0.1:1"), \
                    patch.object(t3, "_Mcp", Mcp):
                with self.assertRaises(t3.NotSignedIn):
                    await t3.continue_on_model("a", "claudeAgent", "claude-opus-5-5", "go on")
                self.assertEqual(calls, [])
                key.write_text("secret\n", encoding="utf-8")
                await t3.continue_on_model("a", "claudeAgent", "claude-opus-5-5", "go on")
                with self.assertRaises(ValueError):
                    await t3.continue_on_model("--help", "claudeAgent", "claude-opus-5-5", "go on")
        self.assertEqual(calls, [
            ("token", "secret"), ("open",),
            ("t3_thread_configure", {"threadId": "a", "modelSelection": {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}}),
            ("t3_thread_send", {"threadId": "a", "message": "go on", "mode": "auto"}),
        ])


class StateTests(unittest.TestCase):
    def test_state_is_kept_on_disk_and_status_is_plain(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage_watch.json"
            state = watch.load(path)
            self.assertIn("has not tripped yet", watch.status(state, CFG))
            trip = watch.trigger(state, usage(fable=100)["limits"], NOW)
            trip["resumed"]["a"] = {"title": "job a", "project": "nova", "model": "Claude Opus 5.5", "at": NOW}
            watch._news(state, "one", NOW)
            watch.save(path, state)
            again = watch.load(path)
        self.assertEqual(again, state)
        text = watch.status(again, CFG)
        self.assertIn("Tripped on the Fable weekly limit", text)
        self.assertIn("- resumed on Claude Opus 5.5: job a [nova]", text)
        self.assertTrue(text.isascii())
        self.assertIn("switched off", watch.status(again, {"usage_watch": False}))


if __name__ == "__main__":
    unittest.main()
