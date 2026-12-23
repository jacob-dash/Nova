"""Discord polls for what T3 Code threads wait on (app/t3_polls.py): which polls a request
becomes, that none is asked twice, and that the owner's choice reaches the request by its
ref. T3 Code is a fake socket; the bridge's part (posting, reactions) is discord/src/polls.rs,
played here by writing the answer files it would leave."""
import asyncio
import contextlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import discord_outbox, discord_polls, t3_live, t3_polls

APPROVAL_ID = "runtime-request:approval-1"
QUESTIONS_ID = "runtime-request:questions-1"
APPROVAL_ITEM = {"type": "approval_request", "requestId": APPROVAL_ID, "requestKind": "command",
                 "prompt": "npm test", "reason": "to check the change",
                 "options": [{"decision": "accept", "label": "Yes"}, {"decision": "acceptForSession", "label": "Yes, this session"},
                             {"decision": "decline", "label": "No"}]}
# The shape of the request that got no poll on 2026-12-14: three questions, the first with several allowed.
QUESTIONS_ITEM = {"type": "user_input_request", "requestId": QUESTIONS_ID, "questions": [
    {"id": "q-checks", "header": "Checks", "question": "Which checks should the card show?", "multiSelect": True,
     "options": [{"label": "Uptime"}, {"label": "Latency"}, {"label": "Certificates"}]},
    {"id": "q-place", "header": "Placement", "question": "Where does the card go?",
     "options": [{"label": "Top row"}, {"label": "Bottom row"}]},
    {"id": "q-refresh", "header": "Refresh", "question": "How often should it refresh?",
     "options": [{"label": "Every minute"}, {"label": "Every five minutes"}]}]}


def shell_thread(tid, request_id, kind, **more):
    return {"id": tid, "projectId": "p1", "title": f"job {tid}", "activeRunId": f"run-{tid}", "latestRunId": f"run-{tid}",
            "lineage": {}, "pendingRuntimeRequest": {"id": request_id, "kind": kind, "createdAt": "2026-12-14T19:10:00Z", **more}}


class FakeSocket:
    def __init__(self, threads, items):
        self.threads, self.items, self.sent, self.down = threads, items, [], False

    async def call(self, tag, payload):
        if self.down:
            raise OSError("T3 Code is closed")
        if tag == "orchestration.subscribeShell":
            return [{"kind": "snapshot", "snapshot": {"threads": self.threads, "projects": [{"id": "p1", "title": "NewsMap"}]}}]
        if tag == "orchestration.getThreadProjection":
            if payload["threadId"] not in self.items:
                raise OSError("no projection")
            return {"turnItems": self.items[payload["threadId"]]}
        raise AssertionError(tag)

    async def dispatch(self, type_, **fields):
        self.sent.append((type_, fields))
        # Answered: T3 Code no longer lists the request.
        self.threads[:] = [t for t in self.threads if t["id"] != fields["threadId"]]
        return {"sequence": 1}


class PollTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="nova-t3-polls-"))
        self.addCleanup(shutil.rmtree, self.data, ignore_errors=True)
        self.sock = FakeSocket([], {})

        @contextlib.asynccontextmanager
        async def connect():
            yield self.sock
        patcher = patch.object(t3_live, "connect", connect)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_(self, coro):
        return asyncio.run(coro)

    def waits(self, tid, request_id, kind, item, **more):
        self.sock.threads.append(shell_thread(tid, request_id, kind, **more))
        if item:
            self.sock.items[tid] = [item]
        return t3_live.ref_of(request_id)

    def polls(self):
        files = sorted(discord_polls.folder(self.data).glob("poll-*.json"))
        return [json.loads(f.read_text(encoding="utf-8")) | {"file": f} for f in files]

    def react(self, poll, picks, how="reaction"):
        """What the bridge leaves once the owner reacted (polls.rs hand_over): the answer, and the poll cleared."""
        box = discord_polls.folder(self.data) / "answers"
        box.mkdir(parents=True, exist_ok=True)
        number = poll["file"].stem[5:]
        (box / f"answer-{number}.json").write_text(json.dumps({
            "poll": poll["id"], "ref": poll["ref"], "key": poll["key"], "thread": poll["thread"], "picks": picks,
            "options": [poll["options"][n - 1] for n in picks], "how": how, "at": 1}), encoding="utf-8")
        poll["file"].unlink(missing_ok=True)

    def posts(self):
        return [m["text"] for m in discord_outbox.waiting(self.data)]

    # ------------------------------------------------------------ asking ----
    def test_three_questions_one_with_several_allowed_become_three_polls(self):
        ref = self.waits("mcp:98565df4", QUESTIONS_ID, "user_input", QUESTIONS_ITEM)
        did = self.run_(t3_polls.look(self.data))
        self.assertEqual(did["asked"], [ref])
        polls = self.polls()
        self.assertEqual([(p["key"], p["options"], p.get("multi", False)) for p in polls], [
            ("q1", ["Uptime", "Latency", "Certificates"], True),
            ("q2", ["Top row", "Bottom row"], False),
            ("q3", ["Every minute", "Every five minutes"], False)])
        for p in polls:
            self.assertEqual((p["ref"], p["thread"], p["default"]), (ref, "mcp:98565df4", 0))
            self.assertNotIn("minutes", p)   # no time limit: nothing is answered for the owner
        self.assertEqual(polls[0]["question"], "Which checks should the card show?")
        self.assertEqual(polls[1]["context"], '"job mcp:98565df4" in NewsMap asks (question 2 of 3): Placement')

    def test_an_approval_becomes_one_poll_of_the_choices_offered(self):
        ref = self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        (poll,) = self.polls()
        self.assertEqual(poll["options"], ["Approve", "Approve for the session", "Decline"])
        self.assertEqual((poll["ref"], poll["key"], poll["default"]), (ref, "decision", 0))
        self.assertEqual(poll["question"], '"job t1" in NewsMap wants to run a command. Allow it?')
        self.assertEqual(poll["context"], "npm test\nReason given: to check the change")

    def test_a_request_is_never_asked_twice_and_one_that_waited_before_is_asked(self):
        # Both wait before the first look ever (Nova was not running when they started).
        self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.waits("t2", QUESTIONS_ID, "user_input", QUESTIONS_ITEM)
        self.assertEqual(len(self.run_(t3_polls.look(self.data))["asked"]), 2)
        self.assertEqual(len(self.polls()), 4)
        for _ in range(3):
            self.assertEqual(self.run_(t3_polls.look(self.data)), {"asked": [], "withdrawn": [], "posts": 0})
        self.assertEqual(len(self.polls()), 4)
        # The state is on disk: a restart (nothing kept in memory) asks nothing again either.
        self.assertEqual(set(t3_polls.load(self.data)["requests"]), {t3_live.ref_of(APPROVAL_ID), t3_live.ref_of(QUESTIONS_ID)})

    def test_nothing_new_is_asked_at_the_desk_when_polls_are_for_away(self):
        self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.assertEqual(self.run_(t3_polls.look(self.data, new=False))["asked"], [])
        self.assertEqual(self.polls(), [])
        self.assertEqual(len(self.run_(t3_polls.look(self.data, new=True))["asked"]), 1, "asked once the owner has left")

    def test_a_request_whose_card_could_not_be_read_waits_for_the_next_look(self):
        ref = self.waits("t1", QUESTIONS_ID, "user_input", None)
        self.assertEqual(self.run_(t3_polls.look(self.data))["asked"], [])
        self.assertEqual(t3_polls.load(self.data)["requests"], {})
        self.sock.items["t1"] = [QUESTIONS_ITEM]
        self.assertEqual(self.run_(t3_polls.look(self.data))["asked"], [ref])

    def test_only_the_user_requests_get_neither_poll_nor_post(self):
        self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM, userOnly=True)
        with patch.object(t3_polls, "REPLY_GRACE", 0):
            self.run_(t3_polls.look(self.data))
            self.run_(t3_polls.look(self.data))
        self.assertEqual((self.polls(), self.posts()), ([], []))

    def test_t3_code_not_answering_touches_nothing(self):
        self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        self.sock.down = True
        with self.assertRaises(OSError):
            self.run_(t3_polls.look(self.data))
        self.assertEqual(len(self.polls()), 1)
        self.assertFalse(list(discord_polls.folder(self.data).glob("*.withdrawn")), "not being able to look is not 'gone'")

    # --------------------------------------------------------- answering ----
    def test_a_vote_on_an_approval_goes_to_that_request(self):
        ref = self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        self.react(self.polls()[0], [2])
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [ref])
        self.assertEqual(self.sock.sent, [("runtime-request.respond",
                                           {"threadId": "t1", "requestId": APPROVAL_ID, "decision": "acceptForSession"})])
        self.assertEqual(self.posts(), ["**Answered:** job t1\nApprove for the session"])
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [], "once")
        self.assertEqual(len(self.sock.sent), 1)
        self.run_(t3_polls.look(self.data))
        self.assertEqual(t3_polls.load(self.data)["requests"], {}, "forgotten once T3 Code no longer lists it")

    def test_several_questions_are_answered_together_when_the_last_poll_has_its_choice(self):
        ref = self.waits("mcp:98565df4", QUESTIONS_ID, "user_input", QUESTIONS_ITEM)
        self.run_(t3_polls.look(self.data))
        checks, place, refresh = self.polls()
        self.react(place, [2])
        self.react(checks, [1, 3])
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [])
        self.assertEqual((self.sock.sent, self.posts()), ([], []), "two of three: nothing is sent yet")
        self.react(refresh, [1])
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [ref])
        self.assertEqual(self.sock.sent, [("runtime-request.respond", {
            "threadId": "mcp:98565df4", "requestId": QUESTIONS_ID,
            "answers": {"q-checks": ["Uptime", "Certificates"], "q-place": "Bottom row", "q-refresh": "Every minute"}})])
        self.assertEqual(self.posts(), ["**Answered:** job mcp:98565df4\n- Checks: Uptime, Certificates\n"
                                        "- Placement: Bottom row\n- Refresh: Every minute"])

    def test_a_choice_for_a_request_the_thread_has_moved_on_from_is_refused_not_misplaced(self):
        self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        poll = self.polls()[0]
        # The thread now waits on another request; no look has run in between.
        self.sock.threads[0]["pendingRuntimeRequest"]["id"] = "runtime-request:approval-2"
        self.sock.items["t1"] = [{**APPROVAL_ITEM, "requestId": "runtime-request:approval-2", "prompt": "rm -rf build"}]
        self.react(poll, [1])
        self.run_(t3_polls.answer(self.data))
        self.assertEqual(self.sock.sent, [], "approve never lands on a request the poll did not show")
        self.assertTrue(self.posts()[0].startswith("**Not answered:** job t1\nThat thread is now waiting on something else"))

    def test_a_request_answered_elsewhere_has_its_polls_withdrawn(self):
        self.waits("t2", QUESTIONS_ID, "user_input", QUESTIONS_ITEM)
        self.run_(t3_polls.look(self.data))
        checks, place, refresh = self.polls()
        self.react(place, [1])
        self.run_(t3_polls.answer(self.data))
        self.sock.threads.clear()   # answered in T3 Code itself
        did = self.run_(t3_polls.look(self.data))
        self.assertEqual(sorted(did["withdrawn"]), sorted([checks["id"], refresh["id"]]))
        self.assertTrue(checks["file"].with_suffix(".withdrawn").exists() and refresh["file"].with_suffix(".withdrawn").exists())
        self.assertEqual(t3_polls.load(self.data)["requests"], {})
        # A reaction the bridge had already taken for one of them says so instead of doing nothing.
        self.react(refresh, [2])
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [])
        self.assertEqual((self.sock.sent, len(self.posts())), ([], 1))
        self.assertIn("is not waiting any more", self.posts()[0])

    def test_what_does_not_match_a_poll_asked_is_dropped(self):
        self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        poll = self.polls()[0]
        for wrong in ({"picks": [9]}, {"picks": [1, 2]}, {"picks": []}, {"picks": ["1"]}, {"poll": "other1"}, {"how": "timeout"}, {"key": "q9"}):
            self.react(dict(poll), [1])
            file = next((discord_polls.folder(self.data) / "answers").glob("answer-*.json"))
            file.write_text(json.dumps(json.loads(file.read_text(encoding="utf-8")) | wrong), encoding="utf-8")
            self.assertEqual(self.run_(t3_polls.answer(self.data)), [], wrong)
            self.assertFalse(file.exists())
        self.assertEqual(self.sock.sent, [])

    def test_t3_code_closed_when_the_choice_comes_is_tried_again(self):
        ref = self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        self.react(self.polls()[0], [3])
        self.sock.down = True
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [])
        self.assertEqual(self.posts(), [])
        self.sock.down = False
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [ref])
        self.assertEqual(self.sock.sent[0][1]["decision"], "decline")

    def test_a_question_id_as_long_as_the_question_itself_still_gets_its_answer(self):
        # T3 Code's question ids are often the whole question text (seen 2026-12-14), longer than a poll's key may be.
        long_id = "Which of the tunnel sites that are missing from the page should get a row entry of their own? " * 4
        item = {"type": "user_input_request", "requestId": QUESTIONS_ID, "questions": [
            {"id": long_id, "header": "Sites", "question": long_id, "options": [{"label": "All"}, {"label": "None"}]},
            {"id": long_id + " (second)", "header": "Order", "question": "In which order?", "options": [{"label": "By name"}, {"label": "By age"}]}]}
        ref = self.waits("t1", QUESTIONS_ID, "user_input", item)
        self.run_(t3_polls.look(self.data))
        first, second = self.polls()
        self.assertLessEqual(max(len(first["key"]), len(second["key"])), 20)
        self.react(first, [1])
        self.react(second, [2])
        self.assertEqual(self.run_(t3_polls.answer(self.data)), [ref])
        self.assertEqual(self.sock.sent[0][1]["answers"], {long_id: "All", long_id + " (second)": "By age"})

    # ---------------------------------------------------------- fallback ----
    def test_too_many_choices_or_none_goes_out_as_a_numbered_post_to_reply_to(self):
        many = {"type": "user_input_request", "requestId": QUESTIONS_ID, "questions": [
            {"id": "q1", "header": "Region", "question": "Which region?", "options": [{"label": f"Region {n}"} for n in range(1, 12)]},
            {"id": "q2", "header": "Name", "question": "What should it be called?", "options": []}]}
        ref = self.waits("t1", QUESTIONS_ID, "user_input", many)
        self.run_(t3_polls.look(self.data))
        self.assertEqual((self.polls(), self.posts()), ([], []), "the agent watcher's own post gets a moment to come first")
        with patch.object(t3_polls, "REPLY_GRACE", 0):
            self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 1)
            self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 0, "once")
        (post,) = self.posts()
        self.assertTrue(post.startswith('**Needs you:** job t1\n"job t1" in NewsMap asks:\n> Question 1: Which region?\n> 1. Region 1\n'))
        self.assertIn("> 11. Region 11\n> Question 2: What should it be called?\nReply to this message with an answer for each question", post)
        self.assertTrue(post.endswith(f"(thread `t1`, ref `{ref}`)"))
        self.assertFalse(any(ord(c) > 0x2000 for c in post), "plain text")

    def test_polls_the_bridge_refused_are_asked_as_a_post_instead(self):
        # A bridge from before these polls sets them aside ("its default is not one of its options").
        self.waits("t2", QUESTIONS_ID, "user_input", QUESTIONS_ITEM)
        self.run_(t3_polls.look(self.data))
        first = self.polls()[0]["file"]
        (first.parent / "failed").mkdir()
        first.rename(first.parent / "failed" / first.name)
        self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 1)
        self.assertEqual(len(list(first.parent.glob("*.withdrawn"))), 2, "the polls that were posted are taken back")
        self.assertIn("> Question 3: How often should it refresh?\n> 1. Every minute\n> 2. Every five minutes\nReply to this message",
                      self.posts()[0])
        self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 0)

    def test_polls_no_bridge_posts_are_asked_as_a_post_instead(self):
        # 2026-12-19: the Rust bridge was gone and bridge.mjs, which has no polls, ran for days; the
        # requests were asked nowhere.
        self.waits("t2", QUESTIONS_ID, "user_input", QUESTIONS_ITEM)
        self.run_(t3_polls.look(self.data))
        self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 0, "the bridge gets a moment to post them")
        with patch.object(t3_polls, "POST_WAIT", 0):
            self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 1)
            self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 0)
        self.assertEqual(len(list(discord_polls.folder(self.data).glob("*.withdrawn"))), 3, "a later bridge must not ask it too")
        self.assertIn("Reply to this message", self.posts()[0])

    def test_polls_that_were_posted_wait_for_their_choice(self):
        self.waits("t1", APPROVAL_ID, "approval", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        file = self.polls()[0]["file"]
        file.write_text(json.dumps(json.loads(file.read_text(encoding="utf-8")) | {"posted": 1, "message": "900"}), encoding="utf-8")
        with patch.object(t3_polls, "POST_WAIT", 0):
            self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 0)
            file.unlink()   # chosen: the bridge cleared it, and Nova has yet to take the answer
            self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 0)

    def test_no_second_post_when_the_agent_watcher_posted_its_needs_you(self):
        free = {"type": "user_input_request", "requestId": QUESTIONS_ID, "questions": [
            {"id": "q1", "header": "Name", "question": "What should it be called?", "options": []}]}
        ref = self.waits("t1", QUESTIONS_ID, "user_input", free)
        self.run_(t3_polls.look(self.data))
        t3_polls.noted(self.data, ref)
        with patch.object(t3_polls, "REPLY_GRACE", 0):
            self.assertEqual(self.run_(t3_polls.look(self.data))["posts"], 0)
        self.assertEqual(self.posts(), [])

    def test_a_numbered_reply_names_its_choice(self):
        w = t3_live.describe_request(shell_thread("t1", QUESTIONS_ID, "user_input"), {"turnItems": [QUESTIONS_ITEM]}, "NewsMap")
        self.assertIn("(choices: 1. Uptime, 2. Latency, 3. Certificates; several allowed)", t3_live.describe(w))
        self.assertEqual(t3_live._answers(w, {"1": "1 and 3", "Placement": "2", "q-refresh": "every five minutes"}),
                         {"q-checks": ["Uptime", "Certificates"], "q-place": "Bottom row", "q-refresh": "Every five minutes"})
        self.assertEqual(t3_live._answers(w, {"2": "7", "3": "something else"}), {"q-place": "7", "q-refresh": "something else"},
                         "a number that is no choice, and free words, go as written")

    def test_looks_are_skipped_while_nothing_waits(self):
        t3_polls.hint([{"threadId": "a", "pendingRequestCount": 0}])
        self.assertFalse(t3_polls.due(self.data))
        t3_polls.hint([{"threadId": "a", "pendingRequestCount": 0}, {"threadId": "b", "pendingRequestCount": 1}])
        self.assertTrue(t3_polls.due(self.data))
        t3_polls.hint([{"threadId": "a"}])   # a listing that cannot say
        self.assertTrue(t3_polls.due(self.data))
        self.waits("t1", APPROVAL_ID, "command", APPROVAL_ITEM)
        self.run_(t3_polls.look(self.data))
        t3_polls.hint([{"threadId": "a", "pendingRequestCount": 0}])
        self.assertTrue(t3_polls.due(self.data), "something asked is still open: look, so it can be withdrawn")


class RequestFileTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="nova-t3-polls-"))
        self.addCleanup(shutil.rmtree, self.data, ignore_errors=True)

    def test_only_a_poll_with_a_ref_may_go_without_a_default(self):
        with self.assertRaises(ValueError):
            discord_polls.ask("Q?", ["a", "b"], default=0, data_dir=self.data)
        with self.assertRaises(ValueError):
            discord_polls.ask("Q?", ["a", "b"], default=0, ref="../x", data_dir=self.data)
        made = discord_polls.ask("Q?", ["a", "b"], default=0, ref="dd390e", key="q1", multi=True, data_dir=self.data)
        poll = json.loads(made["file"].read_text(encoding="utf-8"))
        self.assertEqual((poll["ref"], poll["key"], poll["multi"], poll["default"]), ("dd390e", "q1", True, 0))
        self.assertTrue(discord_polls.withdraw(made["file"]))
        self.assertTrue(made["file"].with_suffix(".withdrawn").exists())
        self.assertFalse(discord_polls.withdraw(self.data / "poll-1.json"))


if __name__ == "__main__":
    unittest.main()
