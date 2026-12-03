"""Nova's notes bridge to NewsMap: it sends the notes key NewsMap made
(data/notes-api.key) and nothing derived from NewsMap's .env secrets."""
import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import newsmap

KEY = "ab" * 32


class FakeNewsMap(BaseHTTPRequestHandler):
    notes = []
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

    def _allowed(self):
        FakeNewsMap.seen.append({"auth": self.headers.get("Authorization"), "cookie": self.headers.get("Cookie"),
                                 "host": self.headers.get("Host")})
        return self.headers.get("Authorization") == f"Bearer {KEY}"

    def do_GET(self):
        if self.path != "/api/notes":
            return self._reply(404, {"error": "not found"})
        if not self._allowed():
            return self._reply(401, {"error": "login required"})
        self._reply(200, {"notes": FakeNewsMap.notes})

    def do_POST(self):
        if self.path != "/api/notes":
            return self._reply(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if not self._allowed():
            return self._reply(401, {"error": "login required"})
        note = {"id": "n1", "title": body.get("title", ""), "body": body.get("body", ""),
                "pinned": False, "updatedAt": "2026-12-03T00:00:00.000Z"}
        FakeNewsMap.notes.insert(0, note)
        self._reply(201, note)


class NotesBridgeTest(unittest.TestCase):
    def setUp(self):
        FakeNewsMap.notes, FakeNewsMap.seen = [], []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeNewsMap)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        port = self.server.server_address[1]
        # Secrets in .env that the old bridge signed sessions with: they must not be needed or sent.
        (self.folder / ".env").write_text(
            f"PORT={port}\nBIND_HOST=127.0.0.1\nPUBLIC_URL=http://localhost:3000\n"
            "SESSION_SECRET=do-not-send\nADMIN_PASSWORD_HASH=scrypt$00$00\n", encoding="utf-8")
        (self.folder / "data").mkdir()
        self.cfg = {"newsmap_dir": str(self.folder)}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def run_notes(self, **kwargs):
        return asyncio.run(newsmap.notes(self.cfg, **kwargs))

    def test_add_and_list_with_the_notes_key(self):
        (self.folder / "data" / "notes-api.key").write_text(KEY + "\n", encoding="utf-8")
        self.assertIn("Saved the note 'Groceries'", self.run_notes(action="add", title="Groceries", body="milk"))
        self.assertIn("Groceries", self.run_notes(action="list"))
        self.assertIn("milk", self.run_notes(action="list", query="groceries"))
        for request in FakeNewsMap.seen:
            self.assertEqual(request["auth"], f"Bearer {KEY}")
            self.assertIsNone(request["cookie"], "no session cookie is forged any more")
            self.assertEqual(request["host"], "localhost:3000")

    def test_no_key_file_says_how_to_fix_it_and_sends_nothing(self):
        with self.assertRaisesRegex(RuntimeError, "notes key"):
            self.run_notes(action="list")
        self.assertEqual(FakeNewsMap.seen, [])

    def test_a_malformed_key_file_is_not_sent(self):
        (self.folder / "data" / "notes-api.key").write_text("not-a-key", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "notes key"):
            self.run_notes(action="list")
        self.assertEqual(FakeNewsMap.seen, [])

    def test_a_refused_key_is_reported(self):
        (self.folder / "data" / "notes-api.key").write_text("cd" * 32, encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "did not accept Nova's notes key"):
            self.run_notes(action="add", title="x", body="y")


if __name__ == "__main__":
    unittest.main()
