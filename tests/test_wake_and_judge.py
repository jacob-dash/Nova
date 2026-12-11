"""The wake word (app/wake.py) and the model's second look at PowerShell commands (app/approvals.py)."""
import asyncio
import unittest
from unittest.mock import AsyncMock

from app import approvals, wake

ON = {"name": "Nova", "wake_word": {"on": True, "words": ["nova", "noah"], "follow_up_seconds": 45}}


class WakeWordTest(unittest.TestCase):
    def setUp(self):
        wake._last_reply = 0.0

    def test_off_unless_asked_for(self):
        self.assertTrue(wake.lets_through({"name": "Nova"}, "pass the salt"))
        self.assertEqual(wake.settings({"name": "Mira"})["words"], ["mira"])

    def test_only_speech_that_names_her_gets_through(self):
        self.assertFalse(wake.lets_through(ON, "pass me the salt", now=100))
        self.assertTrue(wake.lets_through(ON, "Hey Nova, what time is it?", now=100))
        self.assertTrue(wake.lets_through(ON, "noah, open the door", now=100))    # a listed mishearing
        self.assertFalse(wake.lets_through(ON, "that is real innovation", now=100))

    def test_a_conversation_goes_on_without_the_name(self):
        wake.reply_ended(now=100)
        self.assertTrue(wake.lets_through(ON, "and tomorrow?", now=130))
        self.assertFalse(wake.lets_through(ON, "and tomorrow?", now=146))


class SecondLookTest(unittest.TestCase):
    def setUp(self):
        approvals._verdicts.clear()

    def judged(self, command, said=None, cfg=None, error=None):
        complete = AsyncMock(return_value=said, side_effect=error)
        return asyncio.run(approvals.judged(cfg or {}, command, complete)), complete

    def test_commands_that_only_look_are_not_sent_anywhere(self):
        for command in ("Get-Process | Sort-Object CPU -Descending | Select-Object -First 5", "git status",
                        "sk -n sphere get pods", "Get-Content app.log -Tail 20 | Select-String error", "dir D:\\"):
            reason, complete = self.judged(command)
            self.assertIsNone(reason, command)
            complete.assert_not_called()

    def test_anything_else_gets_the_second_look(self):
        for command in ("Get-ChildItem $env:TEMP | ForEach-Object { $_.Delete() }", "Get-Content a.txt > b.txt",
                        "python cleanup.py", "echo $(Remove-Item x)", "robocopy D:\\site E:\\backup /MIR",
                        "Get-Process | % { $_.Kill() }", "& 'D:\\tools\\x.exe'"):
            self.assertFalse(approvals.plainly_read_only(command), command)
        reason, complete = self.judged("robocopy D:\\site E:\\backup /MIR", '{"risky": true, "why": "mirror deletes extra files"}')
        self.assertIn("mirror deletes extra files", reason)
        self.assertIn("<command>\nrobocopy", complete.call_args.args[1])
        self.assertIsNone(self.judged("ffmpeg -i in.mp4 out.mp4", 'Sure: {"risky": false, "why": "converts a video"}')[0])

    def test_a_verdict_is_asked_for_once(self):
        first, _ = self.judged("python cleanup.py", '{"risky": true, "why": "unknown script"}')
        again, complete = self.judged("python cleanup.py", '{"risky": false, "why": "x"}')
        self.assertEqual(first, again)
        complete.assert_not_called()

    def test_a_reviewer_that_fails_means_the_owner_is_asked(self):
        for said, error in (("no idea", None), ('{"risky": "maybe"}', None), (None, RuntimeError("usage limit"))):
            approvals._verdicts.clear()
            reason, _ = self.judged("python cleanup.py", said, error=error)
            self.assertIn("could not check", reason)
        self.assertEqual(approvals._verdicts, {})   # a failure is not remembered as a verdict

    def test_it_can_be_turned_off(self):
        reason, complete = self.judged("python cleanup.py", cfg={"approvals": {"judge": "off"}})
        self.assertIsNone(reason)
        complete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
