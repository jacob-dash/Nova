"""The short Discord follow-up for a finished T3 Code thread (app/t3_digest.py,
plugins/agent_watch.py) and the "full report" reply, run against sample agent
reports. Offline: no T3 Code, no Discord, no model."""
import asyncio
import unittest
from unittest import mock

from app import t3, t3_digest

# Sample final messages in the styles agents here write.
HEADINGS = """Done. Summary of what changed and how it was tested.

## What changed
- `plugins/agent_watch.py`: completion posts are now **four plain lines** instead of the quoted report.
- New [app/t3_digest.py](/c/somewhere/waifu/app/t3_digest.py:1) reads the report with simple rules.

## How I tested it
- `python -m unittest tests.test_t3_digest` passes (12 tests).
- I did not restart Nova.

## What you need to do
1. Restart Nova (`scripts/stop-nova.ps1`) so the new posts go out.
2. Decide whether failed threads should still quote the error in full.
"""

PROSE = """Fixed the login loop on manga.spherein.space: the session cookie was set with the wrong path, so every \
page load looked signed out. I set the path to / and added a regression test that fails on the old code. \
All 48 tests pass.

The fix is committed on `main` but not deployed: it needs `apply-manga.sh` and a pod restart before it goes live."""

QUESTION = """I looked into the slow anime search. The query planner skips the trigram index because the column \
is cast to text in the WHERE clause.

There are two ways to fix it: drop the cast (small change, needs a migration) or add an expression index \
(no code change). Which one do you want?"""

NOTHING = """**Summary:** Renamed the old GitHub username in README badges and package metadata of 3 repos.

**Needs you:** nothing, all pushed.

**Files:** README.md, package.json, Cargo.toml"""

ONLY_DONE = "Done."

GUARDRAIL = """Updated the relay rules page so filters can be reordered by dragging. Tests pass.

I did not run apply-relays.sh: only the owner deploys, so the change is not live until you run it."""

CODE_HEAVY = """Here is the summary.

```rust
fn main() { println!("this should not be the summary"); }
```

Ported the CRM export to stream rows instead of building the whole CSV in memory, which cut peak RAM \
from 410 MB to 35 MB on the 200k-row sample.

| file | lines |
|---|---|
| src/export.rs | +80 -40 |
"""


def thread(**more):
    return {"threadId": "mcp:b4b8f372-dc28-435e-a7b3-c4d6c2a9ba03", "title": "Concise Discord follow-ups",
            "project": "waifu", "status": "completed", "link": "https://t3.example/thread/x", **more}


class DigestTests(unittest.TestCase):
    def test_headings_report(self):
        d = t3_digest.digest(HEADINGS)
        self.assertTrue(d["changed"].startswith("plugins/agent_watch.py: completion posts are now four plain lines"))
        self.assertNotIn("**", d["changed"])
        self.assertNotIn("/c/somewhere", d["changed"])   # link targets (paths on the PC) are dropped
        self.assertEqual(len(d["needs"]), 2)
        self.assertTrue(d["needs"][0].startswith("Restart Nova"))
        self.assertTrue(d["needs"][1].startswith("Decide whether failed threads"))

    def test_prose_report_with_pending_deploy(self):
        d = t3_digest.digest(PROSE)
        self.assertTrue(d["changed"].startswith("Fixed the login loop on manga.spherein.space"))
        self.assertLessEqual(len(d["changed"]), t3_digest.CHANGED_CHARS)
        self.assertEqual(len(d["needs"]), 1)
        self.assertIn("not deployed", d["needs"][0])

    def test_question_to_the_owner(self):
        d = t3_digest.digest(QUESTION)
        self.assertTrue(d["changed"].startswith("I looked into the slow anime search."))
        self.assertTrue(any(n.endswith("Which one do you want?") for n in d["needs"]), d["needs"])

    def test_needs_nothing(self):
        d = t3_digest.digest(NOTHING)
        self.assertTrue(d["changed"].startswith("Renamed the old GitHub username"))
        self.assertEqual(d["needs"], [])

    def test_a_bare_done(self):
        self.assertEqual(t3_digest.digest(ONLY_DONE), {"changed": "", "needs": [], "more_needs": 0})

    def test_change_not_live_until_owner_deploys(self):
        d = t3_digest.digest(GUARDRAIL)
        self.assertTrue(d["changed"].startswith("Updated the relay rules page"))
        self.assertEqual(len(d["needs"]), 1)
        self.assertIn("not live until you run it", d["needs"][0])

    def test_code_and_tables_are_skipped(self):
        d = t3_digest.digest(CODE_HEAVY)
        self.assertTrue(d["changed"].startswith("Ported the CRM export to stream rows"), d["changed"])
        self.assertNotIn("println", d["changed"])
        self.assertEqual(d["needs"], [])

    def test_long_items_are_shortened(self):
        d = t3_digest.digest("## What changed\n" + "word " * 200 + "\n## Next steps\n- " + "restart it now " * 40)
        self.assertLessEqual(len(d["changed"]), t3_digest.CHANGED_CHARS)
        self.assertLessEqual(len(d["needs"][0]), t3_digest.NEED_CHARS)
        self.assertTrue(d["needs"][0].endswith("..."))


class FollowupTests(unittest.TestCase):
    def setUp(self):
        from plugins import agent_watch
        self.watch = agent_watch

    def test_finished_post_is_short_and_plain(self):
        text = self.watch.followup_text("finished", thread(), {"request": "make it short", "sent": 1000},
                                        {"said": HEADINGS[:50], "pending": 0}, now=1000 + 840, report=HEADINGS)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Finished after 14m: waifu / Concise Discord follow-ups")
        self.assertTrue(lines[1].startswith("Changed: plugins/agent_watch.py"))
        self.assertTrue(lines[2].startswith("Needs you: Restart Nova"))
        self.assertIn('Reply "full report"', lines[3])
        self.assertIn("(thread mcp:b4b8f372-dc28-435e-a7b3-c4d6c2a9ba03)", lines[3])
        self.assertEqual(len(lines), 4)
        self.assertLess(len(text), 700)
        for mark in ("**", "`", "> ", "https://", "Asked:"):
            self.assertNotIn(mark, text)
        self.assertTrue(all(ord(c) < 0x2000 for c in text), "no emojis or symbols")

    def test_nothing_needed_and_no_report(self):
        text = self.watch.followup_text("finished", thread(), {}, {"said": NOTHING}, report=NOTHING)
        self.assertIn("Needs you: nothing flagged.", text)
        empty = self.watch.followup_text("finished", thread(), {}, {})
        self.assertIn("The agent left no report.", empty)
        self.assertNotIn("full report", empty)

    def test_failed_post(self):
        text = self.watch.followup_text("failed", thread(status="interrupted"), {},
                                        {"error": "Process exited with code 1\nat line 3", "said": ""})
        self.assertTrue(text.startswith("Failed (interrupted): waifu / Concise Discord follow-ups"))
        self.assertIn("Error: Process exited with code 1", text)
        self.assertNotIn("at line 3", text)

    def test_still_waiting_is_flagged(self):
        text = self.watch.followup_text("finished", thread(), {}, {"said": PROSE, "pending": 1}, report=PROSE)
        self.assertIn("Needs you: it is also waiting on you in T3 Code; ", text)


class FullReportTests(unittest.TestCase):
    def post(self, report=HEADINGS):
        from plugins import agent_watch
        return agent_watch.followup_text("finished", thread(), {}, {"said": report}, report=report)

    def test_reply_full_report_names_the_thread(self):
        for words in ("full report", "Full report.", "report", "full", "show me the full report"):
            self.assertEqual(t3_digest.report_request(words, self.post()), thread()["threadId"], words)

    def test_older_posts_work_too(self):
        old = "**Finished:** Fix login\nProject: auth\nReply to this message to send the agent more (thread `thr_1`)."
        self.assertEqual(t3_digest.report_request("full report", old), "thr_1")

    def test_other_replies_go_to_her(self):
        self.assertIsNone(t3_digest.report_request("tell it to also add tests", self.post()))
        self.assertIsNone(t3_digest.report_request("full report", None))
        self.assertIsNone(t3_digest.report_request("full report", "Ops watch: music is down (thread abcdef)"))

    def test_full_report_text_is_the_whole_message(self):
        detail = {"thread": {"title": "Concise Discord follow-ups"},
                  "messages": [{"role": "user", "text": "make it short"},
                               {"role": "assistant", "text": "Looking at it now."},
                               {"role": "assistant", "text": HEADINGS}]}
        text = t3_digest.full_report_text(detail)
        self.assertTrue(text.startswith("Full report: Concise Discord follow-ups\n\n"))
        self.assertIn("Decide whether failed threads should still quote the error in full.", text)
        self.assertIn("app/t3_digest.py", text)
        self.assertNotIn("/c/somewhere", text)
        self.assertNotIn("Looking at it now.", text)
        self.assertIn("left no report", t3_digest.full_report_text({"thread": {"title": "x"}, "messages": []}))

    def test_full_report_reads_t3_once(self):
        detail = {"thread": {"title": "t"}, "messages": [{"role": "assistant", "text": "All of it."}]}
        with mock.patch.object(t3, "thread_detail", mock.AsyncMock(return_value=detail)) as read:
            self.assertEqual(asyncio.run(t3_digest.full_report("thr_1")), "Full report: t\n\nAll of it.")
        read.assert_awaited_once_with("thr_1", messages=4)
        with mock.patch.object(t3, "thread_detail", mock.AsyncMock(side_effect=RuntimeError("closed"))):
            self.assertIn("Could not read", asyncio.run(t3_digest.full_report("thr_1")))


class ServerReplyTests(unittest.TestCase):
    def test_full_report_goes_out_as_one_reply_without_a_model(self):
        from app import server

        class Session:
            def __init__(self):
                self.sent = []

            async def send(self, **event):
                self.sent.append(event)
        session = Session()
        with mock.patch.object(t3_digest, "full_report", mock.AsyncMock(return_value="Full report: t\n\nAll of it.")), \
                mock.patch.object(server, "complete_once", side_effect=AssertionError("no model call")):
            asyncio.run(server._send_full_report(session, "thr_1"))
        self.assertEqual([e["type"] for e in session.sent], ["delta", "segment_end", "done"])
        self.assertEqual(session.sent[0]["text"], "Full report: t\n\nAll of it.")


if __name__ == "__main__":
    unittest.main()
