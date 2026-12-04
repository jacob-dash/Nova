"""Offline checks for !transcript (app/lookups/transcript.py)."""
import asyncio
import unittest
from unittest.mock import patch

from app.lookups import transcript
from app.lookups.common import LONG_LIMIT


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


def found(snippets, generated=False):
    return {"language": "English", "code": "en", "generated": generated, "snippets": snippets}


class TranscriptNotFound(Exception):
    pass


TranscriptNotFound.__name__ = "TranscriptsDisabled"


class TranscriptTest(unittest.TestCase):
    def test_video_ids(self):
        for text in ("dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10s", "youtu.be/dQw4w9WgXcQ",
                     "https://youtube.com/shorts/dQw4w9WgXcQ", "https://www.youtube.com/embed/dQw4w9WgXcQ",
                     "https://m.youtube.com/live/dQw4w9WgXcQ?feature=share", "<https://youtu.be/dQw4w9WgXcQ>"):
            self.assertEqual(transcript.parse(text), ("dQw4w9WgXcQ", ""), text)
        self.assertEqual(transcript.parse("dQw4w9WgXcQ pt-BR"), ("dQw4w9WgXcQ", "pt-BR"))

    def test_refuses_bad_input_without_network(self):
        with patch.object(transcript, "fetch") as called:
            for text in ("", "https://example.com/watch?v=dQw4w9WgXcQ", "short", "dQw4w9WgXcQ english!",
                         "dQw4w9WgXcQ en extra", "https://vimeo.com/123"):
                self.assertIn("!transcript", asyncio.run(transcript.report(text)))
            called.assert_not_called()

    def test_report_with_markers(self):
        snippets = [(i * 5.0, f"line {i}") for i in range(40)] + [(200.0, "[\u266a]"), (201.0, "the end")]
        with patch.object(transcript, "fetch", return_value=found(snippets, generated=True)) as called:
            text = asyncio.run(transcript.report("https://youtu.be/dQw4w9WgXcQ en"))
        called.assert_called_once_with("dQw4w9WgXcQ", "en")
        lines = text.splitlines()
        self.assertEqual(lines[0], "Transcript of dQw4w9WgXcQ (English, auto-generated)")
        self.assertTrue(lines[1].startswith("[00:00] line 0 line 1"))
        self.assertTrue(lines[2].startswith("[01:00] line 12"))
        self.assertIn("[03:00] line 36 line 37 line 38 line 39 the end", text)
        self.assertNotIn("[]", text)
        self.assertEqual(lines[-1], "Source: YouTube captions for https://youtu.be/dQw4w9WgXcQ")
        self.assertTrue(plain(text))

    def test_long_transcript_is_cut_and_keeps_source(self):
        snippets = [(i * 2.0, "word " * 30) for i in range(3000)]
        with patch.object(transcript, "fetch", return_value=found(snippets)):
            text = asyncio.run(transcript.report("dQw4w9WgXcQ"))
        self.assertLessEqual(len(text), LONG_LIMIT)
        self.assertIn("(cut short)", text)
        self.assertTrue(text.endswith("Source: YouTube captions for https://youtu.be/dQw4w9WgXcQ"))
        self.assertIn("[1:00:00]", transcript.stamp(3600))

    def test_no_captions_is_one_line(self):
        with patch.object(transcript, "fetch", side_effect=TranscriptNotFound("long library text")):
            self.assertEqual(asyncio.run(transcript.report("dQw4w9WgXcQ")),
                             "Captions are turned off for this video.")

    def test_failure_is_one_line(self):
        with patch.object(transcript, "fetch", side_effect=OSError("network down")):
            self.assertEqual(asyncio.run(transcript.report("dQw4w9WgXcQ")),
                             "The transcript lookup failed: network down. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
