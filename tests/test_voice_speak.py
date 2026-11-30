"""Speaking: Fish Audio first, the local voice whenever Fish Audio cannot, a
log line for every failure and every switch, and no OpenAI voice anywhere."""
import contextlib
import io
import os
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from app import local_voice
from app import voice as voice_module
from app.local_voice import LocalVoice, LocalVoiceError, detect_language, language_runs
from app.voice import FishFailed, Voice

ROOT = Path(__file__).resolve().parent.parent
JAPANESE = "こんにちは、今日はとてもいい天気ですね。"
WAV = b"RIFF-local-voice-audio"


def make(cfg=None, local_problem=None, local_audio=WAV):
    """A Voice with a Fish Audio key and a stand-in local voice."""
    voice = Voice({"fish_api_key": "test-key", **(cfg or {})})
    voice.local = mock.Mock()
    voice.local.problem = local_problem
    voice.local.available = local_problem is None
    voice.local.synthesize.return_value = local_audio
    return voice


@contextlib.contextmanager
def logged():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        yield out


class LanguageTests(unittest.TestCase):
    def test_detects_languages_by_script(self):
        cases = {
            "Hello there, how are you?": "en",
            JAPANESE: "ja",
            "はい。": "ja",
            "東京は大きい": "ja",              # kanji beside kana is Japanese
            "你好，今天天气很好。": "zh",        # kanji alone is Chinese
            "안녕하세요, 오늘 날씨가 좋네요.": "ko",
            "Привет, как дела?": "ru",
            "नमस्ते, आप कैसे हैं?": "hi",
            "مرحبا كيف حالك": "ar",
            "สวัสดีครับ": "th",
            "1234 !!!": "en",
            "": "en",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(detect_language(text), expected)

    def test_mostly_english_line_with_a_japanese_phrase_is_english(self):
        self.assertEqual(detect_language("In Japanese you say ありがとう to thank someone, you know."), "en")

    def test_runs_split_where_the_script_changes_and_lose_nothing(self):
        text = "You say ありがとうございます to thank someone."
        runs = language_runs(text)
        self.assertEqual([language for language, _ in runs], ["en", "ja", "en"])
        self.assertEqual("".join(part for _, part in runs), text)
        self.assertEqual(runs[1][1].strip(), "ありがとうございます")

    def test_digits_and_punctuation_stay_with_the_language_around_them(self):
        self.assertEqual(language_runs("今日は3時に、行きます。"), [("ja", "今日は3時に、行きます。")])
        self.assertEqual(language_runs("42"), [("en", "42")])


class SpeakTests(unittest.TestCase):
    def test_fish_audio_speaks_japanese_when_it_works(self):
        voice = make()
        with mock.patch.object(voice, "_fish", return_value=iter([b"pcm"])) as fish, logged() as log:
            kind, audio, fallback = voice.speak(JAPANESE, "happy")
        self.assertEqual((kind, fallback), ("pcm", None))
        self.assertEqual(b"".join(audio), b"pcm")
        fish.assert_called_once_with(JAPANESE, "happy")
        voice.local.synthesize.assert_not_called()
        self.assertEqual(log.getvalue(), "")

    def test_nothing_to_say_is_none_but_japanese_is_something(self):
        voice = make()
        with mock.patch.object(voice, "_fish", return_value=iter([b"pcm"])):
            self.assertIsNone(voice.speak("  ...  "))
            self.assertIsNone(voice.speak("[happy] **"))
            self.assertIsNotNone(voice.speak("[laugh]"))      # a sound alone is something to say
            self.assertIsNotNone(voice.speak("はい。"))

    def test_any_fish_failure_falls_back_to_the_local_voice_and_is_logged(self):
        failures = {
            "refused": (FishFailed("Fish Audio has no API credit left", 600), "Fish Audio has no API credit left"),
            "http": (FishFailed("Fish Audio returned HTTP 500"), "Fish Audio returned HTTP 500"),
            "empty": (FishFailed("Fish Audio sent no audio"), "Fish Audio sent no audio"),
            "timeout": (TimeoutError("timed out"), "Fish Audio did not answer (TimeoutError)"),
            "bug": (KeyError("anything at all"), "Fish Audio did not answer (KeyError)"),
        }
        for name, (error, reason) in failures.items():
            for text in ("Hello there.", JAPANESE):
                with self.subTest(failure=name, text=text):
                    voice = make()
                    with mock.patch.object(voice, "_fish", side_effect=error), logged() as log:
                        kind, audio, fallback = voice.speak(text)
                    self.assertEqual((kind, audio, fallback), ("wav", WAV, reason))
                    voice.local.synthesize.assert_called_once_with(text)
                    lines = log.getvalue().splitlines()
                    self.assertEqual(len(lines), 2, lines)
                    self.assertIn("[voice] TTS failure: " + reason, lines[0])
                    self.assertIn("[voice] fallback: local voice used", lines[1])
                    self.assertIn("because: " + reason, lines[1])

    def test_during_the_cooldown_fish_is_skipped_and_each_line_says_so(self):
        voice = make()
        with mock.patch.object(voice, "_fish", side_effect=FishFailed("Fish Audio returned HTTP 500")) as fish:
            with logged():
                voice.speak("First line.")
            with logged() as log:
                kind, audio, fallback = voice.speak("Second line.")
        self.assertEqual(fish.call_count, 1)
        self.assertEqual((kind, audio, fallback), ("wav", WAV, "Fish Audio returned HTTP 500"))
        self.assertIn("Fish Audio skipped for another", log.getvalue())
        self.assertIn("fallback: local voice used", log.getvalue())

    def test_fish_is_tried_again_after_the_cooldown(self):
        voice = make()
        with mock.patch.object(voice, "_fish", side_effect=FishFailed("Fish Audio is busy", 0)), logged():
            voice.speak("First line.")
        time.sleep(0.01)
        with mock.patch.object(voice, "_fish", return_value=iter([b"pcm"])):
            self.assertEqual(voice.speak("Second line.")[0], "pcm")

    def test_no_fish_key_uses_the_local_voice(self):
        voice = make()
        with mock.patch.object(voice_module, "_fish_key", return_value=""), \
                mock.patch.object(voice, "_fish") as fish, logged() as log:
            self.assertTrue(voice.tts_available)
            kind, audio, fallback = voice.speak(JAPANESE)
        fish.assert_not_called()
        self.assertEqual((kind, audio, fallback), ("wav", WAV, "Fish Audio has no API key"))
        self.assertIn("fallback: local voice used (Japanese line", log.getvalue())

    def test_a_listed_language_goes_straight_to_the_local_voice(self):
        voice = make({"local_voice_languages": ["JA"]})
        with mock.patch.object(voice, "_fish", return_value=iter([b"pcm"])) as fish, logged() as log:
            kind, audio, fallback = voice.speak(JAPANESE)
            self.assertEqual(voice.speak("Hello there.")[0], "pcm")   # English still goes to Fish Audio
        self.assertEqual((kind, audio), ("wav", WAV))
        self.assertEqual(fallback, "Japanese is set to use the local voice")
        self.assertEqual(fish.call_count, 1)
        self.assertIn("because: Japanese is set to use the local voice", log.getvalue())

    def test_both_voices_failing_is_an_error_with_both_reasons_logged(self):
        voice = make()
        voice.local.synthesize.side_effect = LocalVoiceError("the local voice produced no audio")
        with mock.patch.object(voice, "_fish", side_effect=FishFailed("Fish Audio returned HTTP 500")), logged() as log:
            with self.assertRaises(RuntimeError) as raised:
                voice.speak(JAPANESE)
        self.assertIn("Fish Audio returned HTTP 500", str(raised.exception))
        self.assertIn("the local voice failed too", str(raised.exception))
        self.assertIn("TTS failure: no voice for this line (Japanese line", log.getvalue())
        self.assertIn("the local voice produced no audio", log.getvalue())

    def test_no_local_voice_is_an_error_that_says_why(self):
        voice = make(local_problem="the local voice is not installed (kokoro-onnx; run setup.ps1)")
        with mock.patch.object(voice_module, "_fish_key", return_value=""), logged() as log:
            self.assertFalse(voice.tts_available)
            with self.assertRaises(RuntimeError) as raised:
                voice.speak("Hello")
        self.assertIn("Fish Audio has no API key", str(raised.exception))
        self.assertIn("not installed", str(raised.exception))
        self.assertIn("TTS failure: no voice for this line", log.getvalue())
        voice.local.synthesize.assert_not_called()

    def test_log_lines_are_plain_ascii_and_never_hold_the_text_or_the_key(self):
        voice = make({"fish_api_key": "sk-secret-value"})
        voice.local.synthesize.side_effect = LocalVoiceError("壊れた \U0001F600")
        with mock.patch.object(voice, "_fish", side_effect=FishFailed("Fish Audio returned HTTP 500")), logged() as log:
            with self.assertRaises(RuntimeError):
                voice.speak(JAPANESE)
        text = log.getvalue()
        self.assertTrue(text.isascii(), text)
        self.assertNotIn("sk-secret-value", text)
        self.assertNotIn("こんにちは", text)


class OpenAIRemovedTests(unittest.TestCase):
    def test_voice_module_has_no_openai_voice_left(self):
        source = (ROOT / "app" / "voice.py").read_text(encoding="utf-8")
        for word in ("openai", "realtime", "websockets", "voice_style"):
            self.assertNotIn(word, source.lower())
        for name in ("_api_key", "KEY_FILE", "Refused", "DIRECTION", "SAMPLE_RATE"):
            self.assertFalse(hasattr(voice_module, name), name)
        for name in ("synthesize", "_say", "_connect", "_close"):
            self.assertFalse(hasattr(Voice, name), name)

    def test_an_openai_key_and_the_old_switch_change_nothing(self):
        voice = make({"openai_voice_fallback": True, "openai_voice": "marin",
                      "openai_realtime_model": "gpt-realtime"},
                     local_problem="the local voice is switched off")
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "must-not-be-used"}), \
                mock.patch.object(voice_module, "_fish_key", return_value=""), logged():
            self.assertFalse(voice.tts_available)
            with self.assertRaises(RuntimeError):
                voice.speak("Hello")

    def test_config_template_has_no_openai_voice_keys(self):
        template = (ROOT / "config.example.json").read_text(encoding="utf-8-sig")
        for key in ("openai_voice", "openai_realtime_model", "openai_voice_fallback"):
            self.assertNotIn(key, template)


class FakeKokoro:
    """Stands in for the model: a tenth of a second of sound per call."""

    def __init__(self):
        self.calls = []

    def create(self, text, voice, speed=1.0, lang="en-us", is_phonemes=False):
        import numpy as np

        self.calls.append({"text": text, "voice": voice, "lang": lang, "is_phonemes": is_phonemes})
        return np.full(2400, 0.5, dtype=np.float32), 24000


class LocalVoiceTests(unittest.TestCase):
    def make(self, cfg=None):
        self.logs = []
        local = LocalVoice({"local_voice_idle_minutes": 0, **(cfg or {})}, self.logs.append)
        self.kokoro = FakeKokoro()
        local._kokoro = self.kokoro
        local._g2p = {"ja": lambda text: ("PHONEMES:" + text, None), "zh": lambda text: "PINYIN:" + text}
        return local

    def frames(self, data):
        with wave.open(io.BytesIO(data), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 24000))
            return w.getnframes()

    def test_japanese_is_read_by_the_japanese_voice_from_phonemes(self):
        local = self.make()
        self.assertEqual(self.frames(local.synthesize(JAPANESE)), 2400)
        self.assertEqual(self.kokoro.calls, [
            {"text": "PHONEMES:" + JAPANESE, "voice": "jf_alpha", "lang": "en-us", "is_phonemes": True},
        ])

    def test_a_mixed_line_uses_one_voice_per_language(self):
        local = self.make({"local_voice_voices": {"en": "af_bella"}})
        frames = self.frames(local.synthesize("You say ありがとう to them."))
        self.assertEqual([c["voice"] for c in self.kokoro.calls], ["af_bella", "jf_alpha", "af_bella"])
        self.assertEqual([c["is_phonemes"] for c in self.kokoro.calls], [False, True, False])
        gap = int(24000 * local_voice.RUN_GAP_SECONDS)
        self.assertEqual(frames, 3 * 2400 + 2 * gap)

    def test_chinese_and_other_scripts(self):
        local = self.make()
        local.synthesize("你好，今天天气很好。")
        local.synthesize("Привет, как дела?")
        local.synthesize("안녕하세요")
        self.assertEqual(self.kokoro.calls[0]["voice"], "zf_xiaoyi")
        self.assertTrue(self.kokoro.calls[0]["is_phonemes"])
        self.assertEqual((self.kokoro.calls[1]["voice"], self.kokoro.calls[1]["lang"]), ("af_heart", "ru"))
        self.assertEqual((self.kokoro.calls[2]["voice"], self.kokoro.calls[2]["lang"]), ("af_heart", "ko"))
        approximations = [line for line in self.logs if "approximating" in line]
        self.assertEqual(len(approximations), 2)
        self.assertIn("no Russian voice", approximations[0])

    def test_no_audio_is_an_error_not_an_empty_clip(self):
        local = self.make()
        local._g2p["ja"] = lambda text: ""
        with self.assertRaises(LocalVoiceError):
            local.synthesize("はい")

    def test_problem_says_what_is_missing(self):
        with mock.patch.object(local_voice.importlib.util, "find_spec", return_value=object()):
            missing = LocalVoice({"local_voice_model_dir": str(ROOT / "no-such-folder")})
            self.assertIn("kokoro-v1.0.onnx is missing", missing.problem)
            self.assertFalse(missing.available)
            with self.assertRaises(LocalVoiceError):
                missing.synthesize("Hello")
        with mock.patch.object(local_voice.importlib.util, "find_spec", return_value=None):
            self.assertIn("not installed", LocalVoice({}).problem)
        self.assertIn("switched off", LocalVoice({"local_voice": False}).problem)

    def test_unloads_after_being_idle(self):
        local = self.make({"local_voice_idle_minutes": 0.0005})   # 30 ms
        local.synthesize("Hello")
        deadline = time.monotonic() + 3
        while not any("unloaded" in line for line in self.logs) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(local.loaded)
        self.assertTrue(any("unloaded" in line for line in self.logs))


@unittest.skipUnless(
    LocalVoice({}).available and local_voice.importlib.util.find_spec("misaki"),
    "the local voice (Kokoro model files and packages) is not installed",
)
class RealLocalVoiceTests(unittest.TestCase):
    """The real model on the CPU: a second or two per line."""

    @classmethod
    def setUpClass(cls):
        cls.local = LocalVoice({"local_voice_idle_minutes": 0}, lambda line: None)

    def seconds(self, data):
        with wave.open(io.BytesIO(data), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth()), (1, 2))
            frames = w.readframes(w.getnframes())
            self.assertTrue(any(frames), "the clip is silent")
            return w.getnframes() / w.getframerate()

    def test_speaks_japanese_english_and_a_mixed_line_on_the_cpu(self):
        self.assertGreater(self.seconds(self.local.synthesize(JAPANESE)), 1.5)
        self.assertGreater(self.seconds(self.local.synthesize("Hello there, this is a test.")), 1.0)
        self.assertGreater(self.seconds(self.local.synthesize("You say ありがとうございます to thank someone.")), 1.5)
        self.assertEqual(self.local._kokoro.sess.get_providers(), ["CPUExecutionProvider"])


if __name__ == "__main__":
    unittest.main()
