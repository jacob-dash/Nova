"""Run with python -m unittest tests.test_thread_tracker."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from plugins import thread_tracker as tt

TOKEN = "tracker-token"
TRACKED = {"id": "buyfags", "board": "a", "query": "buyfag", "name": "buyfags", "thread": 292661049,
           "subject": "Buyfag Thread", "state": "live", "relayed": 6, "error": None}


class ThreadTrackerCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.down = False
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        key = Path(folder.name) / "admin-token.txt"
        key.write_text(TOKEN + "\n", encoding="utf-8")
        self.ctx = SimpleNamespace(cfg={"thread_tracker_key_file": str(key)}, origin="Discord", web=False)

        def answer(request):
            self.requests.append(request)
            if self.down:
                raise httpx.ConnectError("refused")
            path = request.url.path
            if path == "/api/trackers":
                return httpx.Response(200, json={"trackers": [TRACKED]})
            if path == "/api/find":
                return httpx.Response(200, json={"threads": [{"no": 5, "subject": "Buyfag Thread", "replies": 9,
                                                              "bumplimit": False, "url": "https://x/5"}]})
            if path == "/api/track":
                body = json.loads(request.content)
                if body.get("name") == "taken":
                    return httpx.Response(400, json={"error": "taken is already being tracked"})
                return httpx.Response(200, json=dict(TRACKED, channel_created=True, replies=9, url="https://x/5"))
            if path == "/api/untrack":
                return httpx.Response(200, json={"id": "buyfags", "channel_deleted": False})
            return httpx.Response(404, json={"error": "not found"})

        real = httpx.AsyncClient
        patcher = patch.object(tt.httpx, "AsyncClient",
                               lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_list_and_find(self):
        self.assertIn("#buyfags", await tt.thread_tracker({}, self.ctx))
        found = await tt.thread_tracker({"board": "/a/", "words": "buyfag"}, self.ctx)
        self.assertIn("No.5", found)
        self.assertNotIn("x-admin-token", self.requests[0].headers)

    async def test_track_sends_token_and_words(self):
        out = await tt.thread_track({"board": "/a/", "words": "buyfag", "name": "buyfags"}, self.ctx)
        self.assertIn("#buyfags", out)
        self.assertIn("made the channel", out)
        sent = self.requests[-1]
        self.assertEqual(sent.headers["x-admin-token"], TOKEN)
        self.assertEqual(json.loads(sent.content), {"board": "/a/", "query": "buyfag", "name": "buyfags"})

    async def test_errors_are_words(self):
        self.assertIn("already being tracked", await tt.thread_track({"board": "a", "name": "taken"}, self.ctx))
        self.down = True
        self.assertIn("not running", await tt.thread_tracker({}, self.ctx))

    async def test_refused_over_the_internet(self):
        web = SimpleNamespace(cfg=self.ctx.cfg, origin=None, web=True)
        self.assertIn("Not started", await tt.thread_track({"board": "a", "words": "x"}, web))
        self.assertIn("Not stopped", await tt.thread_untrack({"name": "buyfags"}, web))
        self.assertEqual(self.requests, [])

    async def test_url_must_be_local(self):
        bad = SimpleNamespace(cfg={"thread_tracker_url": "http://example.com"}, web=False)
        with self.assertRaises(tt.SetupError):
            tt._base(bad)


if __name__ == "__main__":
    unittest.main()
