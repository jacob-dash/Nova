"""Run with python -m unittest tests.test_hytale_signin. Needs no Orbi: a fake answers in a temp folder."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from app import discord_outbox, hytale_signin as signin, taint
from plugins import hytale_nova as plugin


def account(state="ok", since=None, **more):
    return {"key": "acc/uuid", "username": "Miner", "state": state, "since": since,
            "instances": ["bot1", "bot2"], "game_here": False, "login": None, "last": None, **more}


class Changes(unittest.TestCase):
    def test_one_dm_per_problem_and_one_when_fixed(self):
        notes = {}
        msgs, notes = signin.changes({"accounts": [account()]}, notes)
        self.assertEqual(msgs, [])
        msgs, notes = signin.changes({"accounts": [account("refused", 100)]}, notes)
        self.assertEqual(len(msgs), 1)
        self.assertIn("**Hytale session refused**", msgs[0])
        self.assertIn('renew Miner', msgs[0])
        self.assertIn("bot1, bot2", msgs[0])
        # the same episode again: nothing new
        msgs, notes = signin.changes({"accounts": [account("refused", 100)]}, notes)
        self.assertEqual(msgs, [])
        # worse now: told again
        msgs, notes = signin.changes({"accounts": [account("signed_out", 160)]}, notes)
        self.assertEqual(len(msgs), 1)
        self.assertIn("**Hytale sign-in needed**", msgs[0])
        self.assertIn('sign in Miner', msgs[0])
        msgs, notes = signin.changes({"accounts": [account("ok", last={"at": 1, "text": "1 bot(s) got a new session"})]}, notes)
        self.assertEqual(len(msgs), 1)
        self.assertIn("**Hytale sign-in fixed**", msgs[0])
        self.assertIn("1 bot(s) got a new session", msgs[0])
        self.assertEqual(notes, {"told": {}})

    def test_messages_have_no_emoji_ports_or_paths(self):
        for text in (signin.problem_text(account("refused", 1, game_here=True)), signin.problem_text(account("signed_out", 1)),
                     signin.fixed_text(account())):
            self.assertTrue(all(ord(c) < 0x2000 for c in text), text)
            self.assertNotIn(":\\", text)
            self.assertNotIn("127.0.0.1", text)

    def test_no_nagging_while_a_sign_in_the_owner_asked_for_waits(self):
        msgs, notes = signin.changes({"accounts": [account("signed_out", 9, login={"id": "x", "url": "https://sign.in"})]}, {})
        self.assertEqual(msgs, [])
        msgs, _ = signin.changes({"accounts": [account("ok")]}, notes)
        self.assertEqual(len(msgs), 1)

    def test_an_account_no_bot_uses_is_forgotten(self):
        _, notes = signin.changes({"accounts": [account("refused", 5)]}, {})
        msgs, notes = signin.changes({"accounts": []}, notes)
        self.assertEqual((msgs, notes), ([], {"told": {}}))

    def test_stale_or_broken_status_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            self.assertIsNone(signin.read_status(folder))
            (folder / "status.json").write_text("{not json", encoding="utf-8")
            self.assertIsNone(signin.read_status(folder))
            (folder / "status.json").write_text(json.dumps({"at": time.time() - 1000, "accounts": []}), encoding="utf-8")
            self.assertIsNone(signin.read_status(folder))
            (folder / "status.json").write_text(json.dumps({"at": time.time(), "accounts": [account()]}), encoding="utf-8")
            self.assertEqual(signin.read_status(folder)["accounts"][0]["username"], "Miner")


async def fake_orbi(folder: Path, answers: dict, seen: list, stop: asyncio.Event):
    """Answers requests the way Orbi's src/signin.rs does."""
    while not stop.is_set():
        for f in sorted((folder / "requests").glob("*.json")):
            req = json.loads(f.read_text(encoding="utf-8"))
            f.unlink()
            seen.append(req)
            (folder / "replies").mkdir(exist_ok=True)
            (folder / "replies" / f"{req['id']}.json").write_text(json.dumps({"id": req["id"], **answers[req["op"]]}), encoding="utf-8")
        await asyncio.sleep(0.05)


class Tool(unittest.TestCase):
    def run_tool(self, args, answers, status_accounts):
        with tempfile.TemporaryDirectory() as d:
            orbi = Path(d) / "orbi"
            folder = orbi / "signin"
            (folder / "requests").mkdir(parents=True)
            (folder / "status.json").write_text(json.dumps({"at": time.time(), "accounts": status_accounts}), encoding="utf-8")
            ctx = SimpleNamespace(cfg={"hytale_orbi_data": str(orbi)}, data_dir=Path(d))
            seen = []

            async def go():
                stop = asyncio.Event()
                task = asyncio.create_task(fake_orbi(folder, answers, seen, stop))
                try:
                    return await plugin.hytale_signin(args, ctx)
                finally:
                    stop.set()
                    await task
            out = asyncio.run(go())
            leftovers = list((folder / "requests").glob("*")) + list((folder / "replies").glob("*"))
            return out, seen, leftovers

    def test_renew_names_the_only_account_in_trouble(self):
        out, seen, left = self.run_tool({"step": "renew"}, {"renew": {"ok": True, "text": "2 bot(s) got a new session, 0 started again"}},
                                        [account("refused", 5)])
        self.assertEqual(seen[0]["op"], "renew")
        self.assertEqual(seen[0]["username"], "Miner")
        self.assertTrue(out.startswith("Done: 2 bot(s)"))
        self.assertEqual(left, [])

    def test_a_refused_renewal_hands_over_the_link(self):
        out, _, _ = self.run_tool({"step": "renew", "account": "Miner"},
                                  {"renew": {"ok": False, "text": "Miner has to sign in again", "login": {"id": "x", "url": "https://sign.in/here"}}},
                                  [account("signed_out", 5)])
        self.assertIn("Not done: Miner has to sign in again", out)
        self.assertIn("https://sign.in/here", out)
        self.assertIn("copy that page's address", out)

    def test_finish_passes_the_pasted_address(self):
        url = "http://127.0.0.1:59713/?code=abc&state=def"
        out, seen, _ = self.run_tool({"step": "finish", "url": url}, {"finish": {"ok": True, "text": "signed in as Miner"}}, [account("signed_out", 5)])
        self.assertEqual(seen[0]["url"], url)
        self.assertIn("signed in as Miner", out)

    def test_finish_without_an_address_asks_for_it(self):
        out, seen, _ = self.run_tool({"step": "finish", "url": "the code"}, {}, [account("signed_out", 5)])
        self.assertEqual(seen, [])
        self.assertIn("whole address", out)

    def test_status_needs_no_orbi_answer(self):
        out, seen, _ = self.run_tool({}, {}, [account("refused", 5)])
        self.assertEqual(seen, [])
        self.assertIn("Miner: session refused", out)


class Watcher(unittest.TestCase):
    def test_the_watcher_posts_to_the_outbox(self):
        with tempfile.TemporaryDirectory() as d:
            orbi = Path(d) / "orbi"
            (orbi / "signin").mkdir(parents=True)
            (orbi / "signin" / "status.json").write_text(json.dumps({"at": time.time(), "accounts": [account("refused", 7)]}), encoding="utf-8")
            ctx = SimpleNamespace(cfg={"hytale_orbi_data": str(orbi)}, data_dir=Path(d))

            async def one_look():
                task = asyncio.create_task(plugin.watch_hytale_signins(ctx))
                await asyncio.sleep(0.3)
                task.cancel()
            asyncio.run(one_look())
            waiting = discord_outbox.waiting(data_dir=Path(d))
            self.assertEqual(len(waiting), 1)
            self.assertIn("Hytale session refused", waiting[0]["text"])


class Sorting(unittest.TestCase):
    def test_the_tool_is_sorted_for_taint(self):
        self.assertIn("hytale_signin", taint.OWN_RESULTS)
        self.assertEqual(taint.ACTING_WHEN["hytale_signin"][0], "step")


if __name__ == "__main__":
    unittest.main()
