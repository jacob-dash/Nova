"""Speech recognition on the graphics card (FastHearing in app/voice.py), with
a stand-in for discord/stt.py so no model and no card are needed."""
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from app import voice as voice_module
from app.voice import FastHearing, Voice

WORKING = '''
import json, sys
print(json.dumps({"ready": True}), flush=True)
stdin = sys.stdin.buffer
while True:
    head = stdin.read(4)
    if len(head) < 4:
        break
    wav = stdin.read(int.from_bytes(head, "little"))
    if wav == b"break":
        print(json.dumps({"error": "boom"}), flush=True)
    else:
        print(json.dumps({"text": f" {len(wav)} bytes "}), flush=True)
'''
SLOW_START = 'import time\ntime.sleep(0.6)\n' + WORKING
STUCK = '''
import json, sys, time
print(json.dumps({"ready": True}), flush=True)
sys.stdin.buffer.read(4)
time.sleep(60)
'''
BROKEN = 'import json\nprint(json.dumps({"error": "no card"}), flush=True)\n'


class CpuModel:
    made = []

    def __init__(self, *args, **kwargs):
        CpuModel.made.append(kwargs)

    def transcribe(self, audio, **options):
        return [types.SimpleNamespace(text=' from the cpu ')], None


def wait_for(check, seconds=10):
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
        time.sleep(0.02)
    return check()


class FastHearingTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.script = self.folder / 'stt.py'
        self.logs = []
        fake = types.ModuleType('faster_whisper')
        fake.WhisperModel = CpuModel
        for patch in (
            mock.patch.dict(sys.modules, {'faster_whisper': fake, 'faster_whisper.vad': None}),
            mock.patch.object(voice_module.importlib.util, 'find_spec', return_value=object()),
            mock.patch.object(voice_module, '_release_freed_memory'),
            mock.patch.object(voice_module, '_log', self.logs.append),
            mock.patch.object(FastHearing, '_paths', lambda _: (self.script, self.folder)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def make(self, source, **cfg):
        CpuModel.made = []
        self.script.write_text(source, encoding='utf-8')
        voice = Voice({'whisper_model': 'stub', 'whisper_idle_minutes': 5, **cfg})
        self.addCleanup(voice.fast.stop)
        return voice

    def test_the_card_does_the_work_once_it_is_ready(self):
        voice = self.make(WORKING)
        voice.warm_up()
        self.assertTrue(wait_for(lambda: voice.fast.ready))
        self.assertEqual(voice.transcribe(b'12345'), '5 bytes')
        self.assertEqual(voice.transcribe(b'1234567'), '7 bytes')
        self.assertTrue(voice.stt_loaded)

    def test_the_cpu_answers_until_it_is_ready_and_when_it_is_switched_off(self):
        voice = self.make(WORKING, whisper_device='cpu')
        voice.warm_up()
        self.assertEqual(voice.transcribe(b'12345'), 'from the cpu')
        self.assertFalse(voice.fast.running)

    def test_a_card_that_cannot_load_leaves_the_cpu_in_charge(self):
        voice = self.make(BROKEN)
        voice.warm_up()
        self.assertTrue(wait_for(lambda: not voice.fast.running))
        self.assertEqual(voice.transcribe(b'12345'), 'from the cpu')
        self.assertFalse(voice.fast.running)       # and it is not started again straight away
        self.assertTrue(any('no card' in line for line in self.logs), self.logs)

    def test_a_failure_mid_clip_falls_back_for_that_clip(self):
        voice = self.make(WORKING)
        voice.warm_up()
        self.assertTrue(wait_for(lambda: voice.fast.ready))
        self.assertEqual(voice.transcribe(b'break'), 'from the cpu')
        self.assertFalse(voice.fast.ready)

    def test_it_is_unloaded_with_the_rest_when_idle(self):
        voice = self.make(WORKING, whisper_idle_minutes=0.3 / 60)
        voice.warm_up()
        self.assertTrue(wait_for(lambda: voice.fast.ready))
        self.assertEqual(voice.transcribe(b'123'), '3 bytes')
        self.assertTrue(wait_for(lambda: not voice.stt_loaded and not voice.fast.running))

    def test_a_clip_waits_briefly_for_a_card_that_is_still_loading(self):
        voice = self.make(SLOW_START)
        voice.fast.start()
        timings = {}
        self.assertEqual(voice.transcribe(b'12345', timings), '5 bytes')
        self.assertEqual(timings['engine'], 'gpu')
        self.assertGreater(timings['wait_gpu_s'], 0.2)

    def test_a_stuck_card_hands_the_clip_to_the_cpu_in_seconds(self):
        voice = self.make(STUCK)
        voice.fast.ANSWER_BASE_SECONDS = 0.5
        voice.warm_up()
        self.assertTrue(wait_for(lambda: voice.fast.ready))
        began = time.monotonic()
        self.assertEqual(voice.transcribe(b'12345'), 'from the cpu')
        self.assertLess(time.monotonic() - began, 2)
        self.assertTrue(any('no answer' in line for line in self.logs), self.logs)

    def test_the_cpu_model_is_loaded_from_disk_without_asking_the_internet(self):
        voice = self.make(WORKING, whisper_device='cpu')
        voice.transcribe(b'12345')
        self.assertEqual(CpuModel.made, [{'device': 'cpu', 'compute_type': 'int8', 'local_files_only': True}])


class LoadWhisperTests(unittest.TestCase):
    def test_only_a_model_never_downloaded_goes_to_the_network(self):
        class LocalEntryNotFoundError(FileNotFoundError):
            pass

        calls = []

        def model(name, **kwargs):
            calls.append(kwargs)
            if kwargs.get('local_files_only'):
                raise LocalEntryNotFoundError('not cached')
            return 'model'

        fake = types.ModuleType('faster_whisper')
        fake.WhisperModel = model
        with mock.patch.dict(sys.modules, {'faster_whisper': fake}), mock.patch.object(voice_module, '_log'):
            self.assertEqual(voice_module.load_whisper('small.en', device='cpu'), 'model')
        self.assertEqual(calls, [{'local_files_only': True, 'device': 'cpu'}, {'device': 'cpu'}])

    def test_other_failures_are_not_retried_online(self):
        def model(name, **kwargs):
            raise RuntimeError('no card')

        fake = types.ModuleType('faster_whisper')
        fake.WhisperModel = model
        with mock.patch.dict(sys.modules, {'faster_whisper': fake}):
            with self.assertRaisesRegex(RuntimeError, 'no card'):
                voice_module.load_whisper('small.en')


if __name__ == '__main__':
    unittest.main()
