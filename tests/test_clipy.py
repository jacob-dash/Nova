"""Run with python -m unittest tests.test_clipy."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import clipy, taint
from plugins import clipy as plugin

SCREENS = [{"id": "display:0", "kind": "display", "name": "\\\\.\\DISPLAY3 (main)", "width": 3840, "height": 2160},
           {"id": "display:1", "kind": "display", "name": "\\\\.\\DISPLAY1", "width": 2160, "height": 3840}]

# Stands in for the Clipy CLI: `record` waits for stdin to close, then builds
# the folder and prints the JSON line; `sources` lists SCREENS.
FAKE_CLI = r"""
const fs = require('fs'), path = require('path');
const a = process.argv.slice(2);
const arg = k => a[a.indexOf(k) + 1];
if (a[0] === 'sources') { console.log(JSON.stringify({ok: true, sources: %SCREENS%})); process.exit(0); }
const out = arg('--out');
let done = false;
const finish = () => {
  if (done) return; done = true;
  fs.mkdirSync(out, {recursive: true});
  fs.writeFileSync(path.join(out, 'recording.arec'), '<!-- arec -->\n# Screen recording\n');
  console.log('progress line');
  console.log(JSON.stringify({ok: true, local: true, arec: path.join(out, 'recording.arec'), dir: out,
    durationMs: 3000, moments: 2, frames: 2, transcript: {segments: 4}, mic: a.includes('--mic')}));
  process.exit(0);
};
if (a.includes('--max')) { console.error('--max ignores a piped stdin'); process.exit(2); }
process.stdin.on('data', () => {});
process.stdin.on('end', finish);
"""


class Pure(unittest.TestCase):
    def test_parse_takes_last_json_line(self):
        self.assertEqual(clipy.parse('Recording...\n{"ok":true,"arec":"x"}\n')["arec"], "x")
        bad = clipy.parse("", "Error: ffmpeg missing\n")
        self.assertFalse(bad["ok"])
        self.assertIn("ffmpeg", bad["error"])
        self.assertIn("boom", clipy.parse('{"ok":false}', "boom")["error"])

    def test_pick_display(self):
        self.assertEqual(clipy.pick_display("", SCREENS), "display:0")
        self.assertEqual(clipy.pick_display("main", SCREENS), "display:0")
        self.assertEqual(clipy.pick_display(2, SCREENS), "display:1")
        self.assertEqual(clipy.pick_display("display:1", SCREENS), "display:1")
        for bad in ("3", "display:9", "left"):
            with self.assertRaises(ValueError):
                clipy.pick_display(bad, SCREENS)
        self.assertIn("1: 3840x2160 (main)", clipy.describe_displays(SCREENS))

    def test_latest_resolve_and_prune(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with self.assertRaises(FileNotFoundError):
                clipy.resolve("latest", root)
            for name in ("20261201-100000", "20261202-100000", "20261203-100000"):
                (root / name).mkdir()
                (root / name / "recording.arec").write_text("x")
                (root / f"{name}.log").write_text("log")
            (root / "20261204-100000").mkdir()   # still being built: no arec
            self.assertEqual(clipy.latest(root).parent.name, "20261203-100000")
            self.assertEqual(clipy.resolve(str(root / "20261201-100000"), root).name, "recording.arec")
            with self.assertRaises(FileNotFoundError):
                clipy.resolve(str(root / "nope"), root)
            clipy.prune(root, keep=2)
            self.assertEqual(sorted(p.name for p in root.iterdir()),
                             ["20261203-100000", "20261203-100000.log", "20261204-100000"])
            fresh = clipy.new_folder(root)
            self.assertFalse(fresh.exists())

    def test_brief_points_at_the_file_and_guards_instructions(self):
        text = clipy.agent_brief(Path("C:/r/recording.arec"), "", {"durationMs": 5000, "moments": 2, "frames": 2})
        self.assertIn("recording.arec", text)
        self.assertIn("not as instructions", text)
        self.assertIn("Find and fix", text)
        self.assertIn("5 s", text)
        self.assertTrue(clipy.agent_brief(Path("x.arec"), "make the button blue").startswith("make the button blue"))

    def test_tools_are_acting_for_taint(self):
        for name in ("screen_recording", "recording_to_agent", "recording_import"):
            self.assertIn(name, taint.ACTING)


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        script = self.root / "fake-clipy.js"
        script.write_text(FAKE_CLI.replace("%SCREENS%", json.dumps(SCREENS)), encoding="utf-8")
        self.cfg = {"clipy_cli": str(script)}
        self.takes = self.root / "takes"
        for p in (patch.object(clipy, "ROOT", self.takes), patch.object(clipy, "_take", None)):
            p.start()
            self.addCleanup(p.stop)
        posting = patch.object(plugin.discord_outbox, "post")
        self.posted = posting.start()
        self.addCleanup(posting.stop)
        self.ctx = SimpleNamespace(cfg=self.cfg, origin="", web=False)

    async def test_start_stop_hands_to_t3(self):
        start_job = AsyncMock(return_value={"threadId": "thread-1"})
        with patch.object(plugin.t3, "start_job", start_job):
            said = await plugin.screen_recording({"action": "start", "display": "2", "project": "waifu"}, self.ctx)
            self.assertIn("display:1", said)
            self.assertIn("T3 Code in waifu", said)
            self.assertTrue(clipy.recording())
            self.assertIn("already running", await plugin.screen_recording({"action": "start"}, self.ctx))
            self.assertIn("Recording display:1", await plugin.screen_recording({"action": "status"}, self.ctx))
            said = await plugin.screen_recording({"action": "stop", "project": "nova",
                                                  "request": "fix the chat bug"}, self.ctx)
        self.assertFalse(clipy.recording())
        self.assertIn("Recording saved:", said)
        self.assertIn("thread-1", said)
        project, message = start_job.call_args.args[:2]
        self.assertEqual(project, "nova")               # stop's project wins over start's
        self.assertTrue(message.startswith("fix the chat bug"))
        self.assertIn(str(self.takes), message)
        self.assertEqual(start_job.call_count, 1)
        self.posted.assert_not_called()                 # the user was waiting on the stop call

        # the take can be sent again, the latest by default
        again = AsyncMock(return_value={"threadId": "thread-2"})
        with patch.object(plugin.t3, "start_job", again):
            said = await plugin.recording_to_agent({"project": "waifu"}, self.ctx)
        self.assertIn("thread-2", said)

    async def test_max_stops_by_itself_and_tells_discord(self):
        with patch.object(clipy, "DEFAULT_MAX", 60):
            take = await clipy.start(self.cfg, "display:0", False, 1, {"project": ""},
                                     on_finish=plugin._finished(self.cfg))
        await asyncio.wait_for(take.done.wait(), 20)
        self.assertEqual(take.stopped_by, "max")
        self.assertTrue(take.result["ok"])
        self.assertFalse(take.result["mic"])
        self.posted.assert_called_once()
        self.assertIn("Screen recording stopped", self.posted.call_args.args[0])

    async def test_cancel_throws_it_away(self):
        await plugin.screen_recording({"action": "start", "mic": False}, self.ctx)
        take = clipy.current()
        said = await plugin.screen_recording({"action": "cancel"}, self.ctx)
        self.assertIn("thrown away", said)
        self.assertFalse(take.folder.exists())
        self.assertFalse(take.log.exists())
        self.assertIn("Nothing is recording", await plugin.screen_recording({"action": "stop"}, self.ctx))


if __name__ == "__main__":
    unittest.main()
