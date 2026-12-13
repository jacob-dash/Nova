"""Nova reads the NewsMap work board through GET /api/board with her notes key,
and only reads: no other method or route is ever sent (app/newsmap.py board)."""
import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import newsmap

KEY = "ab" * 32
COLUMNS = [{"id": "backlog", "name": "Backlog"}, {"id": "todo", "name": "To Do"},
           {"id": "inprogress", "name": "In Progress"}, {"id": "done", "name": "Done"}]


def card(i, title, column, body="", due=None, rank=1):
    return {"id": f"c{i}", "title": title, "body": body, "column": column, "due": due, "rank": rank,
            "doneAt": None, "noteId": None, "createdAt": "2026-12-01T00:00:00.000Z",
            "updatedAt": "2026-12-01T00:00:00.000Z", "claude": {"model": "x"}}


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
        FakeNewsMap.seen.append({"method": self.command, "path": self.path,
                                 "auth": self.headers.get("Authorization"), "host": self.headers.get("Host")})
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._reply(401, {"error": "login required"})
        if self.command == "GET" and self.path == "/api/board":
            return self._reply(200, {"columns": COLUMNS, "tasks": FakeNewsMap.tasks})
        self._reply(404, {"error": "not found"})

    do_GET = do_POST = do_PUT = do_DELETE = _any


class BoardBridgeTest(unittest.TestCase):
    def setUp(self):
        FakeNewsMap.seen = []
        FakeNewsMap.tasks = [
            card(1, "Renew passport", "inprogress", "Photos at the pharmacy\nForm DS-82", "2027-01-10"),
            card(2, "Call the bank", "todo", "ask about the card fee"),
            card(3, "Old idea", "backlog", "x" * 300),
            card(4, "Taxes", "done", "filed"),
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
        self.cfg = {"newsmap_dir": str(self.folder)}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def with_key(self, key=KEY):
        (self.folder / "data" / "notes-api.key").write_text(key + "\n", encoding="utf-8")

    def read(self, query=""):
        return asyncio.run(newsmap.notes(self.cfg, action="board", query=query))

    def test_lists_every_card_with_column_due_date_and_details(self):
        self.with_key()
        out = self.read()
        self.assertIn("4 cards", out)
        self.assertIn("Renew passport [In Progress, due 2027-01-10]: Photos at the pharmacy Form DS-82", out)
        self.assertIn("Call the bank [To Do]: ask about the card fee", out)
        self.assertIn("Taxes [Done]", out)
        self.assertLess(out.index("Call the bank"), out.index("Renew passport"), "To Do comes first")
        self.assertLess(out.index("Renew passport"), out.index("Old idea"))
        self.assertIn("...", out, "a long card is cut in the overview")
        self.assertNotIn(KEY, out)

    def test_a_query_gives_the_matching_cards_in_full(self):
        self.with_key()
        out = self.read("passport")
        self.assertIn("## Renew passport [In Progress, due 2027-01-10]\nPhotos at the pharmacy\nForm DS-82", out)
        self.assertNotIn("Call the bank", out)
        self.assertIn("x" * 300, self.read("old idea"), "the full details, not the preview")
        self.assertIn("No card mentioning 'dentist'", self.read("dentist"))

    def test_a_query_naming_a_column_gives_that_column(self):
        self.with_key()
        out = self.read("to do")
        self.assertIn("Board cards in To Do", out)
        self.assertIn("Call the bank", out)
        self.assertNotIn("Renew passport", out)
        self.assertIn("Renew passport", self.read("doing"))

    def test_an_empty_board(self):
        self.with_key()
        FakeNewsMap.tasks = []
        self.assertEqual(self.read(), "The NewsMap work board has no cards.")

    def test_only_reads_with_the_notes_key(self):
        self.with_key()
        for q in ("", "passport", "done", "nothing"):
            self.read(q)
        self.assertTrue(FakeNewsMap.seen)
        for request in FakeNewsMap.seen:
            self.assertEqual((request["method"], request["path"]), ("GET", "/api/board"))
            self.assertEqual(request["auth"], f"Bearer {KEY}")
            self.assertEqual(request["host"], "localhost:3000")

    def test_no_key_sends_nothing(self):
        with self.assertRaisesRegex(RuntimeError, "notes key"):
            self.read()
        self.assertEqual(FakeNewsMap.seen, [])

    def test_a_refused_key_is_reported(self):
        self.with_key("cd" * 32)
        with self.assertRaisesRegex(RuntimeError, "did not accept Nova's notes key"):
            self.read()

    def test_the_tool_offers_the_board_action(self):
        from app import tools
        spec = next(t for t in tools.OFFERED if t["function"]["name"] == "newsmap_notes")
        self.assertIn("'board'", spec["function"]["description"])


if __name__ == "__main__":
    unittest.main()
