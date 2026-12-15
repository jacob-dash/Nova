"""Answering T3 Code agents over its socket (app/t3_live.py), against a fake socket."""
import asyncio
import contextlib
import unittest
from unittest.mock import patch

from app import t3_live

APPROVAL_ID = "runtime-request:approval-1"
QUESTION_ID = "runtime-request:question-1"


def shell_thread(tid, request_id, kind, **more):
    return {"id": tid, "projectId": "p1", "title": f"job {tid}", "activeRunId": f"run-{tid}", "latestRunId": f"run-{tid}",
            "lineage": {}, "pendingRuntimeRequest": {"id": request_id, "kind": kind, "createdAt": "2026-12-09T10:00:00Z"},
            "latestVisibleMessage": {"text": "I need to run the tests."}, **more}


APPROVAL_ITEM = {"type": "approval_request", "requestId": APPROVAL_ID, "requestKind": "command",
                 "prompt": "npm test", "reason": "to check the change",
                 "options": [{"decision": "accept", "label": "Yes"}, {"decision": "acceptForSession", "label": "Yes, this session"},
                             {"decision": "decline", "label": "No"}]}
QUESTION_ITEM = {"type": "user_input_request", "requestId": QUESTION_ID, "questions": [
    {"id": "q1", "header": "Database", "question": "Which database should it use?",
     "options": [{"label": "SQLite", "description": "a file"}, {"label": "Postgres", "description": "a server"}]}]}


class FakeSocket:
    def __init__(self, threads, items):
        self.threads, self.items, self.sent = threads, items, []

    async def call(self, tag, payload):
        if tag == "orchestration.subscribeShell":
            return [{"kind": "snapshot", "snapshot": {"threads": self.threads, "projects": [{"id": "p1", "title": "Flights"}]}}]
        if tag == "orchestration.getThreadProjection":
            return {"turnItems": self.items.get(payload["threadId"], [])}
        raise AssertionError(tag)

    async def dispatch(self, type_, **fields):
        self.sent.append((type_, fields))
        return {"sequence": 1}


def fake_connect(sock):
    @contextlib.asynccontextmanager
    async def connect():
        yield sock
    return connect


def run(coro):
    return asyncio.run(coro)


class DescribeTests(unittest.TestCase):
    def test_approval_and_question(self):
        a = t3_live.describe_request(shell_thread("t1", APPROVAL_ID, "command"), {"turnItems": [APPROVAL_ITEM]}, "Flights")
        self.assertEqual((a["kind"], a["prompt"], a["project"]), ("approval", "npm test", "Flights"))
        self.assertEqual(a["ref"], t3_live.ref_of(APPROVAL_ID))
        self.assertEqual(len(a["ref"]), 6)
        text = t3_live.describe(a)
        self.assertIn("wants to run a command: npm test", text)
        self.assertIn("Choices: approve, approve for the session, decline", text)
        self.assertIn(a["ref"], text)
        self.assertNotIn(a["ref"], t3_live.describe(a, refs=False))

        q = t3_live.describe_request(shell_thread("t2", QUESTION_ID, "user_input"), {"turnItems": [QUESTION_ITEM]})
        self.assertEqual(q["kind"], "question")
        self.assertIn("Which database should it use? (choices: 1. SQLite, 2. Postgres)", t3_live.describe(q))

    def test_no_projection_still_describes(self):
        a = t3_live.describe_request(shell_thread("t1", APPROVAL_ID, "command"), None)
        self.assertIn("wants to run a command.", t3_live.describe(a))
        self.assertIsNone(t3_live.describe_request({"id": "x", "pendingRuntimeRequest": None}, None))

    def test_decision_words(self):
        for word, want in [("approve", "accept"), ("Approve for session", "acceptForSession"), ("approve_session", "acceptForSession"),
                           ("deny", "decline"), ("cancel", "cancel"), ("maybe", None)]:
            self.assertEqual(t3_live._decision(word), want, word)


class RespondTests(unittest.TestCase):
    def setUp(self):
        self.sock = FakeSocket(
            [shell_thread("t1", APPROVAL_ID, "command"), shell_thread("t2", QUESTION_ID, "user_input"),
             shell_thread("gone", "r3", "command", archivedAt="2026-12-09T00:00:00Z"),
             {"id": "t9", "title": "busy", "activeRunId": "run-9", "lineage": {}, "pendingRuntimeRequest": None}],
            {"t1": [APPROVAL_ITEM], "t2": [QUESTION_ITEM]})
        patcher = patch.object(t3_live, "connect", fake_connect(self.sock))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_waiting_lists_listed_threads_only(self):
        found = run(t3_live.waiting())
        self.assertEqual([w["thread"] for w in found], ["t1", "t2"])

    def test_approve(self):
        said = run(t3_live.respond("t1", decision="approve", ref=t3_live.ref_of(APPROVAL_ID)))
        self.assertIn("Approved", said)
        self.assertEqual(self.sock.sent, [("runtime-request.respond", {"threadId": "t1", "requestId": APPROVAL_ID, "decision": "accept"})])

    def test_decline_with_feedback(self):
        run(t3_live.respond("t1", decision="decline", feedback="use the fixture instead"))
        self.assertEqual(self.sock.sent[0][1]["feedback"], "use the fixture instead")

    def test_stale_ref_is_refused(self):
        with self.assertRaises(t3_live.Refused) as e:
            run(t3_live.respond("t1", decision="approve", ref="abcdef"))
        self.assertIn("npm test", str(e.exception))   # it says what it waits on now
        self.assertEqual(self.sock.sent, [])

    def test_choice_not_offered(self):
        with self.assertRaises(t3_live.Refused):
            run(t3_live.respond("t1", decision="approve_always"))

    def test_answer_question_matches_option(self):
        run(t3_live.respond("t2", answer="sqlite"))
        self.assertEqual(self.sock.sent, [("runtime-request.respond", {"threadId": "t2", "requestId": QUESTION_ID, "answers": {"q1": "SQLite"}})])

    def test_answer_as_json_by_header(self):
        run(t3_live.respond("t2", answer='{"Database": "a JSON file"}'))
        self.assertEqual(self.sock.sent[0][1]["answers"], {"q1": "a JSON file"})

    def test_dismiss_question(self):
        run(t3_live.respond("t2", decision="decline"))
        self.assertEqual(self.sock.sent[0][0], "thread.user-input.dismiss")

    def test_not_waiting(self):
        with self.assertRaises(t3_live.Refused):
            run(t3_live.respond("t9", decision="approve"))

    def test_bad_thread_id(self):
        with self.assertRaises(ValueError):
            run(t3_live.respond("--help", decision="approve"))

    def test_stop(self):
        said = run(t3_live.stop("t9"))
        self.assertIn("Stopped", said)
        self.assertEqual(self.sock.sent[0], ("run.interrupt", {"threadId": "t9", "runId": "run-9", "reason": "Stopped from Nova", "holdQueue": False}))

    def test_stop_idle(self):
        self.sock.threads.append({"id": "idle", "title": "idle one", "activeRunId": None, "lineage": {}})
        self.assertIn("not running", run(t3_live.stop("idle")))
        self.assertEqual(self.sock.sent, [])


if __name__ == "__main__":
    unittest.main()
