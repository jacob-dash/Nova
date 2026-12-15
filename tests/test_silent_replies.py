"""Silent replies: the setting under the gear is kept by /api/ui, and /api/reply-popup puts a reply
up as a note in the middle of the main screen (app/screen_overlay.py show_reply, faked here: no
window, no screen). The page's own wiring is in web/app.js (setUpSilent, popUpReply)."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import screen_overlay, server

PORT = int(server.CFG["port"])
BASE = f"http://127.0.0.1:{PORT}"
ROOT = Path(__file__).resolve().parent.parent


class Scoped:
    def __init__(self, app, port):
        self.app, self.port = app, port

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, server=("127.0.0.1", self.port))
        await self.app(scope, receive, send)


class SilentReplies(unittest.TestCase):
    def setUp(self):
        served = server.STATUS.wrap(server.app, local_ok=server._status_host_ok)
        self.client = TestClient(Scoped(served, PORT), base_url=BASE, headers={"X-Nova-Token": server.LOCAL.value})
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(server, "UI_FILE", Path(folder.name) / "ui.json")
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_choice_is_kept_and_off_by_default(self):
        self.assertNotIn("silent_replies", self.client.get("/api/ui").json())
        kept = self.client.put("/api/ui", json={"silent_replies": True, "silent_mode": "popup"}).json()
        self.assertEqual((kept["silent_replies"], kept["silent_mode"]), (True, "popup"))
        self.client.put("/api/ui", json={"silent_replies": "yes", "silent_mode": 3})    # wrong types are ignored
        again = self.client.get("/api/ui").json()
        self.assertEqual((again["silent_replies"], again["silent_mode"]), (True, "popup"))

    def test_a_reply_goes_up_as_a_note(self):
        with mock.patch.object(screen_overlay, "show_reply", return_value=True) as shown:
            answer = self.client.post("/api/reply-popup", json={"text": "Lunch is at one."})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json(), {"shown": True})
        shown.assert_called_once_with("Lunch is at one.")

    def test_bad_requests_and_failures(self):
        with mock.patch.object(screen_overlay, "show_reply", side_effect=AssertionError("not called")):
            self.assertEqual(self.client.post("/api/reply-popup", json={"words": "x"}).status_code, 400)
            self.assertEqual(self.client.post("/api/reply-popup", json=["x"]).status_code, 400)
        with mock.patch.object(screen_overlay, "show_reply", side_effect=ValueError("There is nothing to show")):
            self.assertEqual(self.client.post("/api/reply-popup", json={"text": " "}).status_code, 400)
        with mock.patch.object(screen_overlay, "show_reply", side_effect=RuntimeError("the window did not open")):
            failed = self.client.post("/api/reply-popup", json={"text": "x"})
        self.assertEqual(failed.status_code, 503)
        self.assertIn("did not open", failed.json()["error"])

    def test_it_needs_the_local_key(self):
        bare = TestClient(Scoped(server.STATUS.wrap(server.app, local_ok=server._status_host_ok), PORT), base_url=BASE)
        with mock.patch.object(screen_overlay, "show_reply", side_effect=AssertionError("not called")):
            self.assertEqual(bare.post("/api/reply-popup", json={"text": "x"}).status_code, 401)

    def test_the_page_has_the_box_unticked_with_both_choices(self):
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<input type="checkbox" id="opt-silent">', page)        # not "checked": voice stays on
        self.assertIn('<option value="popup">', page)
        self.assertIn('<option value="off">', page)
        script = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("&& !silent()", script)                                 # voiced() gives way to it
        self.assertIn("/api/reply-popup", script)


ASKS = [
    "talk", "Talk to me", "please talk", "speak", "can you talk?", "Could you say it out loud?",
    "say that aloud", "read it out loud please", "send me a voice message", "reply with a voice note",
    "answer with your voice", "answer by voice", "I want to hear you", "tell me out loud what time it is",
    "what's the weather, out loud", "speak up", "let's talk with me for a bit",
]
DOES_NOT_ASK = [
    "", "what's the weather?", "open the talk page", "don't talk, just show me", "do not say it out loud",
    "no voice please", "stop talking", "summarise the talk I watched", "can you talk about the build later",
    "write it quietly", "the voice volume is too loud", "check my messages",
]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AsksForVoice(unittest.TestCase):
    """web/voice-ask.js, run by node: which words ask for a spoken answer despite Silent replies."""

    def asks(self, texts):
        script = ("const v = require(process.argv[1]);"
                  "process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map(v.asks)))")
        out = subprocess.run(["node", "-e", script, str(ROOT / "web" / "voice-ask.js"), json.dumps(texts)],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        return dict(zip(texts, json.loads(out)))

    def test_asking_to_talk_is_heard(self):
        for text, asked in self.asks(ASKS).items():
            self.assertTrue(asked, text)

    def test_other_words_and_asking_not_to_are_not(self):
        for text, asked in self.asks(DOES_NOT_ASK).items():
            self.assertFalse(asked, text)


class OneReplyOnly(unittest.TestCase):
    """The page side: the ask covers that one reply, and the box is never changed by it."""

    def test_wiring(self):
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertLess(page.index('src="voice-ask.js"'), page.index('src="app.js"'))
        script = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("const silent = () => $('opt-silent').checked && !voiceAsks[0];", script)
        self.assertIn("voiceAsks.push(!!window.NovaVoiceAsk?.asks(text));", script)
        self.assertEqual(script.count("voiceAsks.shift();"), 2)           # at each reply's 'done', talked over or not
        self.assertNotIn("opt-silent').checked =", script)                  # the box itself is left alone


if __name__ == "__main__":
    unittest.main()
