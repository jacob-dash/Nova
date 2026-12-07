import sys
import time
import types
import unittest
from unittest import mock

from app import voice as voice_module
from app.voice import Voice


class FakeModel:
    loads = 0

    def __init__(self, *args, **kwargs):
        FakeModel.loads += 1

    def transcribe(self, audio, **options):
        return [types.SimpleNamespace(text=' hello ')], None


def make(idle_minutes):
    # The CPU model is what is tested here; the graphics-card copy has its own tests.
    return Voice({'whisper_model': 'stub', 'whisper_idle_minutes': idle_minutes, 'whisper_device': 'cpu'})


class VoiceIdleTests(unittest.TestCase):
    def setUp(self):
        FakeModel.loads = 0
        fake = types.ModuleType('faster_whisper')
        fake.WhisperModel = FakeModel
        for patch in (
            mock.patch.dict(sys.modules, {'faster_whisper': fake, 'faster_whisper.vad': None}),
            mock.patch.object(voice_module.importlib.util, 'find_spec', return_value=object()),
            mock.patch.object(voice_module, '_release_freed_memory'),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def wait_unloaded(self, voice):
        deadline = time.monotonic() + 3
        while voice.stt_loaded and time.monotonic() < deadline:
            time.sleep(0.02)
        return not voice.stt_loaded

    def test_nothing_is_loaded_until_it_is_needed(self):
        voice = make(5)
        self.assertTrue(voice.stt_available)
        self.assertFalse(voice.stt_loaded)
        self.assertEqual(FakeModel.loads, 0)

    def test_unloads_when_idle_and_loads_again_on_use(self):
        voice = make(0.2 / 60)
        self.assertEqual(voice.transcribe(b''), 'hello')
        self.assertTrue(voice.stt_loaded)
        self.assertTrue(self.wait_unloaded(voice))
        self.assertIsNone(voice._idle_watch)
        voice.warm_up()
        self.assertTrue(voice.stt_loaded)
        self.assertEqual(voice.transcribe(b''), 'hello')
        self.assertEqual(FakeModel.loads, 2)
        self.assertTrue(self.wait_unloaded(voice))

    def test_use_keeps_it_loaded(self):
        voice = make(0.3 / 60)
        for _ in range(5):
            voice.warm_up()
            time.sleep(0.12)
        self.assertTrue(voice.stt_loaded)
        self.assertEqual(FakeModel.loads, 1)

    def test_zero_keeps_it_loaded_for_good(self):
        voice = make(0)
        voice.warm_up()
        self.assertIsNone(voice._idle_watch)
        self.assertTrue(voice.stt_loaded)

    def test_missing_install_is_reported_without_loading(self):
        voice_module.importlib.util.find_spec.return_value = None
        voice = make(5)
        self.assertFalse(voice.stt_available)
        with self.assertRaisesRegex(RuntimeError, 'not installed'):
            voice.transcribe(b'')


if __name__ == '__main__':
    unittest.main()
