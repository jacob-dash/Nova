"""Nova moves a NewsMap work-board card between columns and changes its title,
details or due date (newsmap_notes actions 'move' and 'edit'). She reads the
board with GET /api/board and writes only through POST /api/board/tasks/<id>/edit,
with only the fields asked for; she never deletes or uses the full edit, and
nothing is sent unless exactly one card matches."""
import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import newsmap, taint

KEY = "ab" * 32
COLUMNS = [{"id": "backlog", "name": "Backlog"}, {"id": "todo", "name": "To Do"},
           {"id": "inprogress", "name": "In Progress"}, {"id": "done", "name": "Done"}]


def card(i, title, column, body="", due=None):
    return {"id": f"c{i}", "title": title, "body": body, "column": column, "due": due, "rank": i,
            "doneAt": None, "noteId": None}


class FakeNewsMap(BaseHTTPRequestHandler):
    tasks = []
    seen = []

    def log_message(self, *args):
        pass

    def _reply(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _any(self):
        length = int(self.headers.get("Content-Length") or 0)
        sent = json.loads(self.rfile.read(length)) if length else None
        FakeNewsMap.seen.append({"method": self.command, "path": self.path, "body": sent,
                                 "auth": self.headers.get("Authorization")})
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._reply(401, {"error": "login required"})
        if self.command == "GET" and self.path == "/api/board":
            return self._reply(200, {"columns": COLUMNS, "tasks": FakeNewsMap.tasks})
        if self.command == "POST" and self.path.startswith("/api/board/tasks/") and self.path.endswith("/edit"):
            cid = self.path.split("/")[4]
            c = next((t for t in FakeNewsMap.tasks if t["id"] == cid), None)
            if not c:
                return self._reply(404, {"error": "That card no longer exists"})
            if sent.get("due") not in (None, "") and sent["due"] == "2027-02-30":
                return self._reply(400, {"error": "due must be a date as YYYY-MM-DD, or empty"})
            for k in ("title", "body", "column"):
                if k in sent:
                    c[k] = sent[k]
            if "due" in sent:
                c["due"] = sent["due"] or None
            return self._reply(200, c)
        self._reply(404, {"error": "not found"})

    do_GET = do_POST = do_PUT = do_DELETE = _any


class BoardWriteTest(unittest.TestCase):
    def setUp(self):
        FakeNewsMap.seen = []
        FakeNewsMap.tasks = [
            card(1, "Pause Hotkey", "todo", "a hotkey"),
            card(2, "Translation Tool", "todo"),
            card(3, "Hytale + MC", "todo"),
            card(4, "Hytale map export", "backlog"),
            card(5, "Taxes", "done", "filed", "2027-04-15"),
        ]
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeNewsMap)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        port = self.server.server_address[1]
        (self.folder / ".env").write_text(
            f"PORT={port}\nBIND_HOST=127.0.0.1\nPUBLIC_URL=http://localhost:3000\nSESSION_SECRET=do-not-send\n",
            encoding="utf-8")
        (self.folder / "data").mkdir()
        (self.folder / "data" / "notes-api.key").write_text(KEY + "\n", encoding="utf-8")
        self.cfg = {"newsmap_dir": str(self.folder)}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def run_tool(self, action, query="", **kw):
        return asyncio.run(newsmap.notes(self.cfg, action=action, query=query, **kw))

    def writes(self):
        return [r for r in FakeNewsMap.seen if r["method"] != "GET"]

    def test_move_a_card_by_title(self):
        out = self.run_tool("move", "pause hotkey", column="In Progress")
        self.assertIn("'Pause Hotkey': moved from To Do to In Progress", out)
        self.assertEqual(self.writes(), [{"method": "POST", "path": "/api/board/tasks/c1/edit",
                                          "body": {"column": "inprogress"}, "auth": f"Bearer {KEY}"}])

    def test_move_takes_column_names_loosely(self):
        self.assertIn("to Backlog", self.run_tool("move", "Translation Tool", column="backlog"))
        self.assertIn("to Done", self.run_tool("move", "Translation Tool", column="finished"))

    def test_an_exact_title_wins_over_a_wider_match(self):
        out = self.run_tool("move", "Hytale + MC", column="doing")
        self.assertIn("moved from To Do to In Progress", out)
        self.assertEqual(self.writes()[0]["path"], "/api/board/tasks/c3/edit")

    def test_several_matches_change_nothing(self):
        out = self.run_tool("move", "hytale", column="done")
        self.assertIn("2 cards match 'hytale', so nothing was changed", out)
        self.assertIn("(id c3)", out)
        self.assertEqual(self.writes(), [])

    def test_no_match_unknown_column_or_same_column_change_nothing(self):
        self.assertIn("No card on the work board matches", self.run_tool("move", "dentist", column="done"))
        self.assertIn("Which column?", self.run_tool("move", "Taxes", column="someday"))
        self.assertIn("already in Done", self.run_tool("move", "Taxes", column="Done"))
        self.assertIn("Say which card", self.run_tool("move", "", column="Done"))
        self.assertEqual(self.writes(), [])

    def test_edit_sends_only_what_was_given(self):
        out = self.run_tool("edit", "Taxes", title="Taxes 2026", body="file by April", due="2027-04-01")
        self.assertIn("renamed to 'Taxes 2026'", out)
        self.assertIn("due 2027-04-01", out)
        self.assertEqual(self.writes()[0]["body"], {"title": "Taxes 2026", "body": "file by April", "due": "2027-04-01"})
        self.run_tool("edit", "Taxes 2026", due="none")
        self.assertEqual(self.writes()[1]["body"], {"due": ""})

    def test_an_empty_edit_sends_nothing(self):
        self.assertIn("Nothing to change", self.run_tool("edit", "Taxes"))
        self.assertEqual(self.writes(), [])

    def test_newsmap_refusal_is_reported(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 400: due must be"):
            self.run_tool("edit", "Taxes", due="2027-02-30")

    def test_never_deletes_or_uses_the_full_edit(self):
        self.run_tool("move", "Pause Hotkey", column="In Progress")
        self.run_tool("edit", "Translation Tool", title="Translator")
        self.run_tool("move", "hytale", column="done")
        for r in FakeNewsMap.seen:
            self.assertIn(r["method"], ("GET", "POST"))
            self.assertTrue(r["path"] == "/api/board" or r["path"].endswith("/edit"), r["path"])
            self.assertNotIn(KEY, json.dumps(r["body"] or {}))

    def test_move_and_edit_count_as_changing_things(self):
        self.assertTrue(taint.acts("newsmap_notes", {"action": "move"}))
        self.assertTrue(taint.acts("newsmap_notes", {"action": "edit"}))
        self.assertFalse(taint.acts("newsmap_notes", {"action": "board"}))


if __name__ == "__main__":
    unittest.main()
