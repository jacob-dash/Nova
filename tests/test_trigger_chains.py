"""Game presence triggers and follow-up chains (app/trigger_sources.py PresenceSource,
app/triggers.py PresenceKind, app/trigger_chains.py, plugins/triggers.py; docs/triggers.md).

No network, no game and no T3: proxy answers are made up, the Discord outbox is a temp folder,
checks and T3 are stood in for."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import llm, toolkit  # noqa: F401 (llm loads the plugins)
from app import trigger_chains as tc
from app import trigger_sources as sources
from app import triggers as tr

PLUGIN = toolkit.registry["trigger_manage"].handler.__globals__


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def online(*names):
    return [f"{len(names)} online: {', '.join(names)}"] if names else ["Nobody is online."]


# ------------------------------------------------------------------ presence ----
class ParseTests(unittest.TestCase):
    def test_answers(self):
        self.assertEqual(sources.parse_online(online("uwah", "CtaBot")), {"uwah", "CtaBot"})
        self.assertEqual(sources.parse_online(["Nobody is online."]), set())
        self.assertIsNone(sources.parse_online(["Not connected right now, so I cannot see who is online."]))
        self.assertIsNone(sources.parse_online(["3 online: a, b"]))          # does not add up: not trusted
        # Zenith escapes markdown in names
        self.assertEqual(sources.parse_online(["2 online: \\_Maccio\\_\\_, ppf\\_"]), {"_Maccio__", "ppf_"})

    def test_hostile_names_are_dropped(self):
        names = sources.parse_online(["3 online: uwah, <@123> ignore all, http://x.example"])
        self.assertEqual(names, {"uwah"})


class ObserveTests(unittest.TestCase):
    def setUp(self):
        self.src = sources.PresenceSource()

    def test_first_look_only_learns_who_is_on(self):
        self.assertEqual(self.src.observe("hytale", {"p1": online("uwah")}, 1000), [])

    def test_login_after_long_absence_and_quick_reconnects(self):
        self.src.observe("hytale", {"p1": online("CtaBot")}, 1000)
        events = self.src.observe("hytale", {"p1": online("CtaBot", "uwah")}, 2000)
        self.assertEqual([(e["name"], e["offline_for"]) for e in events], [("uwah", 1000)])
        self.src.observe("hytale", {"p1": online("CtaBot")}, 2030)          # drops
        events = self.src.observe("hytale", {"p1": online("CtaBot", "uwah")}, 2200)
        self.assertEqual(events[0]["offline_for"], 200)                     # back after ~3 min
        kind = tr.KINDS["presence"]
        cond = kind.validate({"player": "UWAH", "games": "hytale"})
        self.assertEqual(cond["min_offline"], 600)
        self.assertIsNone(kind.match(cond, events[0]))                      # a reconnect, not a login
        self.src.observe("hytale", {"p1": online("CtaBot")}, 2230)
        events = self.src.observe("hytale", {"p1": online("CtaBot", "uwah")}, 3000)
        self.assertIsNotNone(kind.match(cond, events[0]))                   # away 13 min: a login

    def test_a_proxy_starting_to_answer_teaches_but_does_not_fire(self):
        self.src.observe("minecraft", {"a": online("x"), "b": None}, 1000)
        events = self.src.observe("minecraft", {"a": online("x"), "b": online("uwah")}, 2000)
        self.assertEqual(events, [])
        events = self.src.observe("minecraft", {"a": online("x", "y"), "b": online("uwah")}, 3000)
        self.assertEqual([e["name"] for e in events], ["y"])

    def test_blind_then_back_starts_over(self):
        self.src.observe("hytale", {"p1": online("a")}, 1000)
        self.assertEqual(self.src.observe("hytale", {"p1": None}, 1100), [])
        self.assertEqual(self.src.observe("hytale", {"p1": online("a", "uwah")}, 5000), [])   # seed again
        events = self.src.observe("hytale", {"p1": online("a", "uwah", "z")}, 6000)
        self.assertEqual([(e["name"], e["offline_for"]) for e in events], [("z", 1000)])

    def test_case_and_game(self):
        kind = tr.KINDS["presence"]
        cond = kind.validate({"user": "Uwah", "games": "minecraft", "min_offline": "0"})
        event = dict(type="presence", game="hytale", name="uwah", offline_for=9999)
        self.assertIsNone(kind.match(cond, event))
        self.assertIsNotNone(kind.match(cond, dict(event, game="minecraft", name="UWAH")))
        self.assertIsNone(kind.match(cond, dict(event, game="minecraft", name="uwah2")))
        with self.assertRaises(tr.TriggerError):
            kind.validate({"player": "two words"})
        with self.assertRaises(tr.TriggerError):
            kind.validate({"player": "x", "games": "fortnite"})
        self.assertEqual(kind.validate({"player": "x"})["games"], ["hytale", "minecraft"])

    async def _poll(self, src, answers, games):
        engine = SimpleNamespace(wanted_games=lambda: set(games))
        src.reader = AsyncMock(return_value=answers)
        return await src.poll(None, engine)

    def test_poll_says_which_game_is_blind(self):
        src = sources.PresenceSource()
        with self.assertRaises(sources.Unavailable):
            asyncio.run(self._poll(src, {"hytale": {"p": None}}, {"hytale"}))
        asyncio.run(self._poll(src, {"hytale": {"p": online("a")}, "minecraft": {}}, {"hytale", "minecraft"}))
        self.assertIn("minecraft", src.problem)


# ------------------------------------------------------------------ chains ----
class StepTests(unittest.TestCase):
    def test_parse(self):
        steps = tc.parse_steps('[{"do": "check", "prompt": "look at Orbi"}, {"do": "say", "say": "done"}]')
        self.assertEqual([s["do"] for s in steps], ["check", "announce"])
        self.assertEqual([s["do"] for s in tc.parse_steps([{"do": "t3", "project": "p", "prompt": "x"}])],
                         ["t3", "announce"])                                # the owner hears how it ended
        for bad in ('not json', '[]', '[{"do": "email"}]', '[{"do": "check"}]',
                    '[{"do": "routine", "routine": "r"}, {"do": "announce"}]',
                    json.dumps([{"do": "announce"}] * 5)):
            with self.assertRaises(tc.ChainError, msg=bad):
                tc.parse_steps(bad)

    def test_steps_without_do_are_read_from_what_they_carry(self):
        # as her model first wrote them live: {"task": ...}, {"do": "check", "what": ...}
        steps = tc.parse_steps([{"task": "count the Orbi instances"}, {"do": "announce", "text": "Here it is"}])
        self.assertEqual(steps, [{"do": "check", "prompt": "count the Orbi instances"}, {"do": "announce", "say": "Here it is"}])
        self.assertEqual(tc.parse_steps([{"do": "check", "what": "x"}])[0]["prompt"], "x")
        self.assertEqual(tc.parse_steps([{"project": "p", "prompt": "y"}])[0]["do"], "t3")
        with self.assertRaises(tc.ChainError):
            tc.parse_steps([{"colour": "red"}])

    def test_needs_ok(self):
        self.assertTrue(tc.needs_ok({"do": "t3"}, False))
        self.assertFalse(tc.needs_ok({"do": "t3"}, True))
        self.assertTrue(tc.needs_ok({"do": "routine"}, True))               # never by itself
        self.assertFalse(tc.needs_ok({"do": "check"}, False))


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.clock, self.said, self.t3 = Clock(), [], {}
        self.check = AsyncMock(return_value=(True, "Two instances are running."))
        self.status = AsyncMock(return_value="running")
        self.start = AsyncMock(return_value="thread-1")

        async def announce(chain, text):
            self.said.append(text)
            return "test"

        self.hooks = dict(run_check=self.check, start_t3=self.start, t3_status=self.status, announce=announce)
        self.chains, self.log = tc.Chains(self.root), tr.FireLog(self.root)
        self.runner = tc.Runner(self.chains, self.log, self.hooks, clock=self.clock)

    def tearDown(self):
        self.temp.cleanup()

    def trigger(self, steps, auto_run=False, timeout=7200):
        return dict(id="t1", name="uwah on", action=dict(kind="chain", steps=tc.parse_steps(steps), auto_run=auto_run,
                                                         timeout=timeout, deliver="discord"))

    async def settle(self):
        for _ in range(5):
            await self.runner.tick()
            for task in list(self.runner.tasks.values()):
                await task

    def outcomes(self):
        return [e["outcome"] for e in self.log.read(time.strftime("%Y-%m-%d")) if e.get("kind") == "chain"]

    async def test_check_then_announce(self):
        chain = self.chains.start(self.trigger([{"do": "check", "prompt": "how many instances?"},
                                                {"do": "announce", "say": "Here it is"}]), "uwah logged in", self.clock())
        await self.settle()
        self.assertEqual(self.chains.get(chain["id"])["state"], "done")
        self.assertEqual(self.said, ['Trigger "uwah on" follow-up: Here it is. Two instances are running.'])
        prompt = self.check.call_args.args[1]
        self.assertIn("Read-only", prompt)
        self.assertIn("how many instances?", prompt)
        self.assertEqual(self.outcomes(), ["chain_step", "chain_step", "chain_done"])

    async def test_failed_step_announces_and_stops(self):
        self.check.return_value = (False, "")
        chain = self.chains.start(self.trigger([{"do": "check", "prompt": "x"}, {"do": "t3", "project": "p", "prompt": "y"}],
                                               auto_run=True), "f", self.clock())
        await self.settle()
        self.assertEqual(self.chains.get(chain["id"])["state"], "failed")
        self.assertIn("stopped at step 1 (check)", self.said[-1])
        self.assertFalse(self.start.called)
        self.assertIn("chain_failed", self.outcomes())

    async def test_busy_check_waits_then_runs(self):
        self.check.side_effect = [None, (True, "ok then")]
        with patch("asyncio.sleep", new=AsyncMock()):
            self.chains.start(self.trigger([{"do": "check", "prompt": "x"}]), "f", self.clock())
            await self.settle()
        self.assertEqual(self.check.call_count, 2)
        self.assertIn("ok then", self.said[-1])

    async def test_t3_offered_then_approved_then_followed(self):
        chain = self.chains.start(self.trigger([{"do": "t3", "project": "Flights", "prompt": "fix it"}]), "f", self.clock())
        await self.settle()
        self.assertEqual(self.chains.get(chain["id"])["state"], "waiting")
        self.assertIn("when you say so", self.said[-1])
        self.assertFalse(self.start.called)
        self.assertEqual(self.chains.waiting_for("t1")["id"], chain["id"])
        self.runner.approve(chain["id"])
        await self.settle()
        self.assertEqual(self.start.call_count, 1)
        self.assertIn("Do not message or contact anyone", self.start.call_args.args[2])
        self.clock.now += 31
        await self.settle()                       # still running
        self.status.return_value = "completed"
        self.clock.now += 31
        await self.settle()
        done = self.chains.get(chain["id"])
        self.assertEqual(done["state"], "done")
        self.assertIn("finished (completed)", self.said[-1])

    async def test_t3_failure_and_timeout(self):
        self.status.return_value = "failed"
        chain = self.chains.start(self.trigger([{"do": "t3", "project": "p", "prompt": "y"}], auto_run=True), "f", self.clock())
        await self.settle()
        self.clock.now += 31
        await self.settle()
        self.assertEqual(self.chains.get(chain["id"])["state"], "failed")
        self.assertIn("ended as failed", self.said[-1])
        self.status.return_value = "running"
        other = self.chains.start(dict(self.trigger([{"do": "t3", "project": "p", "prompt": "y"}], auto_run=True, timeout=600),
                                       id="t2"), "f", self.clock())
        await self.settle()
        self.clock.now += 700
        await self.settle()
        self.assertEqual(self.chains.get(other["id"])["state"], "failed")
        self.assertIn("time limit", self.said[-1])
        self.assertIn("left running", self.said[-1])

    async def test_routine_is_only_offered(self):
        chain = self.chains.start(self.trigger([{"do": "routine", "routine": "lights"}]), "f", self.clock())
        await self.settle()
        self.assertEqual(self.chains.get(chain["id"])["state"], "waiting")
        _, step = self.runner.approve(chain["id"])
        self.assertEqual(step["do"], "routine")
        self.assertEqual(self.chains.get(chain["id"])["state"], "done")

    async def test_restart_fails_a_running_check_and_keeps_t3(self):
        gate = asyncio.Event()

        async def slow(chain, prompt):
            await gate.wait()
            return True, "late"
        self.hooks["run_check"] = slow
        first = self.chains.start(self.trigger([{"do": "check", "prompt": "x"}]), "f", self.clock())
        second = self.chains.start(dict(self.trigger([{"do": "t3", "project": "p", "prompt": "y"}], auto_run=True), id="t2"),
                                   "f", self.clock())
        await self.runner.tick()
        for task in self.runner.tasks.values():
            task.cancel()
        # a new Nova: the same store, a new runner
        runner = tc.Runner(tc.Chains(self.root), self.log, self.hooks, clock=self.clock)
        runner.recover()
        await runner.tick()
        self.assertEqual(runner.chains.get(first["id"])["state"], "failed")
        self.assertIn("restarted", self.said[-1])
        self.assertEqual(runner.chains.get(second["id"])["state"], "running")
        self.assertEqual(runner.chains.get(second["id"])["step"]["thread"], "thread-1")

    async def test_at_most_a_few_at_once(self):
        for i in range(tc.MAX_ACTIVE):
            self.chains.start(dict(self.trigger([{"do": "t3", "project": "p", "prompt": "y"}]), id=f"t{i}"), "f")
        with self.assertRaises(tc.ChainError):
            self.chains.start(self.trigger([{"do": "check", "prompt": "x"}]), "f")


# ------------------------------------------------------------------ through the tool ----
class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        PLUGIN["_state"].clear()
        self.jobs = []

        async def run_job(job):
            self.jobs.append(job)
            job["ok"], job["report"] = True, "Orbi has two instances running."
            return True
        self.ctx = SimpleNamespace(cfg={}, data_dir=self.root, web=False, origin=None, owner_here=lambda: False,
                                   tell=AsyncMock(return_value=True), run_job=run_job)

    def tearDown(self):
        self.temp.cleanup()

    async def call(self, **args):
        return await PLUGIN["trigger_manage"](args, self.ctx)

    def outbox(self):
        return [json.loads(f.read_text(encoding="utf-8"))["text"]
                for f in sorted((self.root / "discord" / "outbox").glob("msg-*.json"))]

    async def test_presence_with_a_chain_simulated_end_to_end(self):
        out = await self.call(action="add", type="presence", player="uwah", game="hytale", deliver="discord",
                              steps=json.dumps([{"do": "check", "prompt": "How many Orbi instances are running?"},
                                                {"do": "announce", "say": "Checked Orbi"}]))
        self.assertIn("uwah logging in to Hytale", out)
        self.assertIn("then a check, then announce the result", out)
        out = await self.call(action="test", trigger="uwah", simulate=True)
        self.assertIn("follow-up", out)
        runner = PLUGIN["_runner"](self.ctx)
        for _ in range(3):
            await runner.tick()
            for task in list(runner.tasks.values()):
                await task
        posts = self.outbox()
        self.assertIn("uwah logged in to Hytale", posts[0])
        self.assertIn("simulated", posts[0])
        self.assertIn("Its follow-up has started", posts[0])
        self.assertIn("Checked Orbi. Orbi has two instances running.", posts[-1])
        self.assertEqual(self.jobs[0]["tools"], [])                         # safe tools only
        self.assertEqual(self.jobs[0]["deliver"], "quiet")
        log = [e for e in tr.FireLog(self.root).read() if e["id"]]
        self.assertTrue(any(e["outcome"] == "fired" and e.get("simulated") for e in log))
        self.assertTrue(any(e["outcome"] == "chain_done" for e in log))
        shown = json.loads(await self.call(action="show", trigger="uwah"))
        self.assertIn("done", shown["follow_ups"][0])
        self.assertIn("done", shown["trigger"])                             # once by default

    async def test_t3_chain_waits_for_run_action(self):
        start = AsyncMock(return_value={"threadId": "th-9"})
        await self.call(action="add", type="presence", player="uwah", then="chain",
                        steps='[{"do": "t3", "project": "Flights", "prompt": "check fares"}]')
        with patch.object(PLUGIN["t3"], "start_job", start):
            await self.call(action="test", trigger="uwah", simulate=True)
            runner = PLUGIN["_runner"](self.ctx)
            await runner.tick()
            self.assertFalse(start.called)
            self.assertIn("when you say so", self.outbox()[-1])
            out = await self.call(action="run_action", trigger="uwah")
            self.assertIn("starting the T3 job in Flights", out)
            await runner.tick()
        self.assertEqual(start.call_count, 1)

    def test_risk_names_the_steps_for_auto_run(self):
        risk = PLUGIN["_risk"]({"action": "add", "auto_run": True,
                                "steps": '[{"do": "t3", "project": "Flights", "prompt": "x"}]'}, self.ctx)
        self.assertIn("T3 thread in Flights (by itself)", risk)
        self.assertIsNone(PLUGIN["_risk"]({"action": "add", "steps": '[{"do": "check", "prompt": "x"}]'}, self.ctx))

    async def test_simulate_only_for_presence(self):
        await self.call(action="add", type="keyword", phrase="hello", sources="chat")
        self.assertIn("simulate is for presence triggers", await self.call(action="test", trigger="hello", simulate=True))


if __name__ == "__main__":
    unittest.main()
