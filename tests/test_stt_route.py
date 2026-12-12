"""POST /api/stt: a stuck recogniser is given up on with an error the page shows, and every clip
logs where its time went (added 2026-12-12 after a spoken line took about a minute)."""
import contextlib
import io
import threading
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from app import server
from tests.test_local_token import BASE, PORT, Scoped

CLIP = b"RIFF" + b"\0" * 40 + b"\0" * 32000   # header + one second of 16 kHz silence


class SttRouteTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(Scoped(server.app, PORT), base_url=BASE)
        self.headers = {"x-nova-token": server.LOCAL.value}

    def post(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            answer = self.client.post("/api/stt", content=CLIP, headers=self.headers)
        return answer, out.getvalue()

    def test_a_clip_logs_its_engine_and_times(self):
        def transcribe(audio, timings):
            timings.update(engine="gpu", fast_s=0.2)
            return "hello there"

        with mock.patch.object(server.voice, "transcribe", transcribe):
            answer, log = self.post()
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json()["text"], "hello there")
        self.assertIn("[voice] heard 1.0s clip in", log)
        self.assertIn("(gpu: fast 0.20s); 2 words", log)
        self.assertNotIn("hello", log)          # what was said stays out of the log

    def test_a_stuck_recogniser_answers_with_an_error_in_time(self):
        release = threading.Event()

        def transcribe(audio, timings):
            release.wait(5)
            return "too late"

        try:
            with mock.patch.object(server.voice, "transcribe", transcribe), \
                 mock.patch.dict(server.CFG, {"stt_timeout_seconds": 0.3}):
                answer, log = self.post()
        finally:
            release.set()
        self.assertEqual(answer.status_code, 504)
        self.assertIn("longer than", answer.json()["error"])
        self.assertIn("[voice] speech recognition gave up", log)

    def test_a_failure_is_reported_not_hung(self):
        def transcribe(audio, timings):
            raise RuntimeError("the speech model could not be loaded: disk")

        with mock.patch.object(server.voice, "transcribe", transcribe):
            answer, log = self.post()
        self.assertEqual(answer.status_code, 503)
        self.assertIn("could not be loaded", answer.json()["error"])
        self.assertIn("[voice] speech recognition failed", log)


if __name__ == "__main__":
    unittest.main()
