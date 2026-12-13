"""Nova adds a card to the NewsMap work board and removes one (newsmap_notes
actions 'add_card' and 'remove_card'). Both go through NewsMap's own routes with
the notes key: POST /api/board/tasks, and POST /api/board/tasks/<id>/remove,
which carries the card's title. A removal needs the card's id or its exact
title, and nothing is sent when that names no card or more than one."""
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


def card(i, title, column, body="", due=None, note=None):
    return {"id": f"c{i}", "title": title, "body": body, "column": column, "due": due, "rank": i,
            "doneAt": None, "noteId": note}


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
        FakeNewsMap.seen.append({"method": self.command, "path": self.path, "body": sent})
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._reply(401, {"error": "login required"})
        if self.command == "GET" and self.path == "/api/board":
            return self._reply(200, {"columns": COLUMNS, "tasks": FakeNewsMap.tasks})
        if self.command == "POST" and self.path == "/api/board/tasks":
            if sent.get("due") == "2027-02-30":
                return self._reply(400, {"error": "due must be a date as YYYY-MM-DD, or empty"})
            new = card(len(FakeNewsMap.tasks) + 1, sent["title"], sent.get("column") or "todo", sent.get("body") or "",
                       sent.get("due") or None)
            FakeNewsMap.tasks.append(new)
            return self._reply(201, new)
        if self.command == "POST" and self.path.startswith("/api/board/tasks/") and self.path.endswith("/remove"):
            c = next((t for t in FakeNewsMap.tasks if t["id"] == self.path.split("/")[4]), None)
            if not c:
                return self._reply(404, {"error": "That card no longer exists"})
            if sent.get("title") != c["title"]:
                return self._reply(409, {"error": "title must be the card's current title; read the board again"})
            FakeNewsMap.tasks.remove(c)
            return self._reply(200, c)
        self._reply(404, {"error": "not found"})

    do_GET = do_POST = do_PUT = do_DELETE = _any


class BoardCardsTest(unittest.TestCase):
    def setUp(self):
        FakeNewsMap.seen = []
        FakeNewsMap.tasks = [
            card(1, "Pause Hotkey", "todo", "a hotkey"),
            card(2, "Hytale + MC", "todo"),
            card(3, "Hytale map export", "backlog"),
            card(4, "Call the bank", "todo", "about the fee", "2027-01-10"),
            card(5, "Call the bank", "done"),
            card(6, "Groceries", "backlog", "milk", note="n1"),
        ]
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeNewsMap)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        (folder / ".env").write_text(
            f"PORT={self.server.server_address[1]}\nBIND_HOST=127.0.0.1\nPUBLIC_URL=http://localhost:3000\n",
            encoding="utf-8")
        (folder / "data").mkdir()
        (folder / "data" / "notes-api.key").write_text(KEY + "\n", encoding="utf-8")
        self.cfg = {"newsmap_dir": str(folder)}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def run_tool(self, action, query="", **kw):
        return asyncio.run(newsmap.notes(self.cfg, action=action, query=query, **kw))

    def writes(self):
        return [r for r in FakeNewsMap.seen if r["method"] != "GET"]

    def titles(self):
        return [t["title"] for t in FakeNewsMap.tasks]

    # ---- add_card ----
    def test_add_a_card_with_everything(self):
        out = self.run_tool("add_card", title="Renew passport", body="needs two photos", column="In Progress",
                            due="2027-01-10")
        self.assertIn("Added the card 'Renew passport' to the work board in In Progress, due 2027-01-10", out)
        self.assertIn("(id c7)", out)
        self.assertEqual(self.writes(), [{"method": "POST", "path": "/api/board/tasks", "body": {
            "title": "Renew passport", "body": "needs two photos", "column": "inprogress", "due": "2027-01-10"}}])

    def test_add_with_only_a_title_goes_to_to_do(self):
        out = self.run_tool("add_card", title="  Water the plants ")
        self.assertIn("'Water the plants' to the work board in To Do", out)
        self.assertEqual(self.writes()[0]["body"], {"title": "Water the plants"})

    def test_add_needs_a_title_and_a_real_column(self):
        self.assertIn("needs a title", self.run_tool("add_card", body="no title here"))
        self.assertIn("Which column?", self.run_tool("add_card", title="x", column="someday"))
        self.assertEqual(self.writes(), [])
        self.assertEqual(len(FakeNewsMap.tasks), 6)

    def test_add_reports_newsmaps_refusal(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 400: due must be"):
            self.run_tool("add_card", title="x", due="2027-02-30")

    # ---- remove_card ----
    def test_remove_by_exact_title(self):
        out = self.run_tool("remove_card", "pause  hotkey")
        self.assertIn("Removed the card 'Pause Hotkey' [To Do] from the work board", out)
        self.assertEqual(self.writes(), [{"method": "POST", "path": "/api/board/tasks/c1/remove",
                                          "body": {"title": "Pause Hotkey"}}])
        self.assertNotIn("Pause Hotkey", self.titles())

    def test_remove_by_id(self):
        out = self.run_tool("remove_card", "c5")
        self.assertIn("Removed the card 'Call the bank' [Done]", out)
        self.assertEqual([t["id"] for t in FakeNewsMap.tasks if t["title"] == "Call the bank"], ["c4"])

    def test_an_ambiguous_title_removes_nothing(self):
        out = self.run_tool("remove_card", "Call the bank")
        self.assertIn("2 cards have the title 'Call the bank', so nothing was removed", out)
        self.assertIn("(id c4)", out)
        self.assertIn("(id c5)", out)
        self.assertEqual(self.writes(), [])
        self.assertEqual(len(FakeNewsMap.tasks), 6)

    def test_words_from_a_title_are_not_enough(self):
        """Move and edit take words; a removal does not, even when only one card has them."""
        for words in ("pause", "hytale", "map export"):
            out = self.run_tool("remove_card", words)
            self.assertIn("Nothing was removed", out, words)
        self.assertIn("Hytale map export [Backlog] (id c3)", self.run_tool("remove_card", "hytale"))
        self.assertEqual(self.writes(), [])
        self.assertEqual(len(FakeNewsMap.tasks), 6)

    def test_no_card_or_no_name_removes_nothing(self):
        self.assertIn("No card on the work board has the id or exact title 'dentist'", self.run_tool("remove_card", "dentist"))
        self.assertIn("Say which card", self.run_tool("remove_card", ""))
        self.assertIn("Say which card", self.run_tool("remove_card", "", title="Pause Hotkey"))
        self.assertEqual(self.writes(), [])

    def test_removing_a_card_from_a_note_says_the_note_stays(self):
        self.assertIn("The note it was made from is kept", self.run_tool("remove_card", "Groceries"))

    def test_a_card_renamed_since_the_read_is_not_removed(self):
        real = newsmap._request

        async def renamed_in_between(cfg, method, path, **kw):
            if method == "POST":
                FakeNewsMap.tasks[0]["title"] = "Pause key"
            return await real(cfg, method, path, **kw)

        newsmap._request = renamed_in_between
        try:
            with self.assertRaisesRegex(RuntimeError, "HTTP 409"):
                self.run_tool("remove_card", "Pause Hotkey")
        finally:
            newsmap._request = real
        self.assertEqual(len(FakeNewsMap.tasks), 6)

    def test_only_the_boards_own_routes_are_used(self):
        self.run_tool("add_card", title="One more")
        self.run_tool("remove_card", "One more")
        self.run_tool("remove_card", "Call the bank")
        for r in FakeNewsMap.seen:
            self.assertIn(r["method"], ("GET", "POST"))
            self.assertTrue(r["path"] in ("/api/board", "/api/board/tasks") or r["path"].endswith("/remove"), r["path"])
            self.assertNotIn(KEY, json.dumps(r["body"] or {}))

    # ---- the outside-text guard ----
    def test_both_count_as_changing_things(self):
        self.assertTrue(taint.acts("newsmap_notes", {"action": "add_card"}))
        self.assertTrue(taint.acts("newsmap_notes", {"action": "remove_card"}))

    def test_a_removal_has_no_leeway_unless_the_owner_asked_to_remove(self):
        remove, add = {"action": "remove_card", "query": "c1"}, {"action": "add_card", "title": "x"}
        board_read = ["newsmap_notes"]
        # Reading his own board lets her add or move a card, but never delete one on her own.
        self.assertIsNone(taint.refusal("newsmap_notes", add, sources=board_read))
        self.assertEqual(taint.refusal("newsmap_notes", remove, sources=board_read), taint.HELD)
        # Mentioning the board is not asking for a removal.
        self.assertEqual(taint.refusal("newsmap_notes", remove, sources=board_read, said="what is on the board?"), taint.HELD)
        self.assertEqual(taint.caution("newsmap_notes", remove, sources=["read_web_page"], said="add a card for that page"),
                         taint.CAUTION)
        for said in ("remove the Pause Hotkey card", "delete that card from the board", "take Taxes off the board",
                     "get rid of the old hytale cards"):
            self.assertIsNone(taint.refusal("newsmap_notes", remove, sources=["read_web_page"], said=said), said)

    def test_the_tool_offers_both(self):
        from app import tools
        spec = next(t for t in tools.OFFERED if t["function"]["name"] == "newsmap_notes")["function"]
        for word in ("add_card", "remove_card"):
            self.assertIn(word, spec["description"])
            self.assertIn(word, spec["parameters"]["properties"]["action"]["description"])


if __name__ == "__main__":
    unittest.main()
