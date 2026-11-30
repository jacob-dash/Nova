"""Her local voice: Kokoro, run on the CPU through onnxruntime. It costs
nothing, uses no VRAM and needs no network, so it is what she speaks with
whenever Fish Audio cannot (no key, no credit, an error, a timeout) and for
any language listed in "local_voice_languages".

Kokoro has trained voices for English, Japanese, Chinese, Spanish, French,
Italian, Portuguese and Hindi. Text in another script (Korean, Russian, ...)
is still spoken, by the English voice from that language's sounds, which is
accented but better than silence. The language is worked out from the script
of the text, so a line can switch language part-way and each part is read by
the right voice.

Files: kokoro-v1.0.onnx and voices-v1.0.bin in %LOCALAPPDATA%\\waifu\\models
(setup.ps1 fetches them). Packages: kokoro-onnx, and misaki[ja,zh] for
reading Japanese and Chinese."""
import gc
import importlib.util
import io
import os
import threading
import time
import wave
from pathlib import Path

MODEL_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu" / "models"
MODEL_FILE = "kokoro-v1.0.onnx"
VOICES_FILE = "voices-v1.0.bin"
RUN_GAP_SECONDS = 0.08      # between two parts of a line in different languages

LANGUAGE_NAMES = {
    "en": "English", "ja": "Japanese", "zh": "Chinese", "ko": "Korean",
    "ru": "Russian", "hi": "Hindi", "ar": "Arabic", "th": "Thai",
    "el": "Greek", "he": "Hebrew", "es": "Spanish", "fr": "French",
    "it": "Italian", "pt": "Portuguese",
}
# Languages Kokoro was trained on: (voice, the language code espeak knows it by).
NATIVE = {
    "en": ("af_heart", "en-us"),
    "ja": ("jf_alpha", "ja"),
    "zh": ("zf_xiaoyi", "cmn"),
    "es": ("ef_dora", "es"),
    "fr": ("ff_siwis", "fr-fr"),
    "it": ("if_sara", "it"),
    "pt": ("pf_dora", "pt-br"),
    "hi": ("hf_alpha", "hi"),
}
# Spoken by the English voice from espeak's phonemes for the language.
APPROXIMATE = {"ko": "ko", "ru": "ru", "ar": "ar", "th": "th", "el": "el", "he": "he"}

_SCRIPTS = (
    ("kana", ((0x3040, 0x30FF), (0x31F0, 0x31FF), (0xFF66, 0xFF9F))),
    ("han", ((0x3005, 0x3005), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF),
             (0x20000, 0x2FA1F))),
    ("hangul", ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF))),
    ("cyrillic", ((0x0400, 0x052F),)),
    ("devanagari", ((0x0900, 0x097F),)),
    ("arabic", ((0x0600, 0x06FF), (0x0750, 0x077F))),
    ("thai", ((0x0E00, 0x0E7F),)),
    ("greek", ((0x0370, 0x03FF),)),
    ("hebrew", ((0x0590, 0x05FF),)),
)
_SCRIPT_LANGUAGE = {
    "kana": "ja", "hangul": "ko", "cyrillic": "ru", "devanagari": "hi",
    "arabic": "ar", "thai": "th", "greek": "el", "hebrew": "he", "latin": "en",
}


class LocalVoiceError(RuntimeError):
    pass


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get(code, code)


def _script(ch):
    """The script a character belongs to, or None for digits, spaces and
    punctuation, which belong to whatever is around them."""
    o = ord(ch)
    if o < 0x80:
        return "latin" if ch.isalpha() else None
    for name, ranges in _SCRIPTS:
        for low, high in ranges:
            if low <= o <= high:
                return name
    return "latin" if ch.isalpha() else None


def language_runs(text: str):
    """The text as [(language, part), ...] in order, split wherever the script
    changes. Chinese characters are Japanese when the text has kana in it and
    Chinese otherwise."""
    has_kana = any(_script(ch) == "kana" for ch in text)
    runs, current, buffer = [], None, []
    for ch in text:
        script = _script(ch)
        if script is not None:
            language = ("ja" if has_kana else "zh") if script == "han" else _SCRIPT_LANGUAGE[script]
            if current is None:
                current = language
            elif language != current:
                runs.append((current, "".join(buffer)))
                current, buffer = language, []
        buffer.append(ch)
    if buffer:
        runs.append((current or "en", "".join(buffer)))
    return runs


def detect_language(text: str) -> str:
    """The language most of the text is in. A kana, Chinese or Hangul
    character counts double, since each one is about a syllable."""
    weight = {}
    for language, part in language_runs(text):
        letters = sum(1 for ch in part if _script(ch) is not None)
        weight[language] = weight.get(language, 0) + letters * (2 if language in ("ja", "zh", "ko") else 1)
    if not weight or not any(weight.values()):
        return "en"
    return max(weight, key=weight.get)


class LocalVoice:
    def __init__(self, cfg, log=print):
        self.cfg = cfg
        self._log = log
        self._kokoro = None
        self._g2p = {}              # language -> misaki reader, made when first needed
        self._lock = threading.Lock()
        self._timer = None          # unloads the model after a quiet spell
        self._approximated = set()  # languages already reported as approximate

    # ---- can it be used ---------------------------------------------------
    @property
    def model_dir(self) -> Path:
        return Path(str(self.cfg.get("local_voice_model_dir") or "") or MODEL_DIR)

    @property
    def problem(self):
        """Why the local voice cannot be used, or None when it can."""
        if not self.cfg.get("local_voice", True):
            return 'the local voice is switched off ("local_voice": false)'
        if self._kokoro is not None:
            return None
        if importlib.util.find_spec("kokoro_onnx") is None:
            return "the local voice is not installed (kokoro-onnx; run setup.ps1)"
        for name in (MODEL_FILE, VOICES_FILE):
            if not (self.model_dir / name).is_file():
                return f"the local voice model file {name} is missing from {self.model_dir} (run setup.ps1)"
        return None

    @property
    def available(self) -> bool:
        return self.problem is None

    @property
    def loaded(self) -> bool:
        return self._kokoro is not None

    # ---- the model --------------------------------------------------------
    def _load(self):
        """The loaded model, on the CPU whatever else is installed. Call with
        the lock held."""
        if self._kokoro is None:
            problem = self.problem
            if problem:
                raise LocalVoiceError(problem)
            import onnxruntime
            from kokoro_onnx import Kokoro

            started = time.monotonic()
            session = onnxruntime.InferenceSession(
                str(self.model_dir / MODEL_FILE), providers=["CPUExecutionProvider"]
            )
            self._kokoro = Kokoro.from_session(session, str(self.model_dir / VOICES_FILE))
            self._log(f"local voice (Kokoro, CPU) loaded in {time.monotonic() - started:.1f}s")
        return self._kokoro

    def _rearm(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        try:
            minutes = float(self.cfg.get("local_voice_idle_minutes", 10))
        except (TypeError, ValueError):
            minutes = 10.0
        if minutes > 0:
            self._timer = threading.Timer(minutes * 60, self.unload)
            self._timer.daemon = True
            self._timer.start()

    def unload(self):
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._kokoro is None:
                return
            self._kokoro = None
            self._g2p = {}
        gc.collect()
        self._log("local voice unloaded after being idle")

    # ---- speaking ---------------------------------------------------------
    def _voice_for(self, language):
        """(voice, espeak language, whether Kokoro was trained on it)."""
        chosen = self.cfg.get("local_voice_voices") or {}
        if language in NATIVE:
            voice, espeak = NATIVE[language]
            return str(chosen.get(language) or voice), espeak, True
        if language in APPROXIMATE:
            return str(chosen.get(language) or chosen.get("en") or NATIVE["en"][0]), APPROXIMATE[language], False
        raise LocalVoiceError(f"the local voice has no way to read {language_name(language)}")

    def _phonemes(self, language, text):
        """Japanese and Chinese are read by misaki; espeak cannot read kanji."""
        if language not in self._g2p:
            try:
                if language == "ja":
                    from misaki import ja

                    self._g2p[language] = ja.JAG2P()
                else:
                    from misaki import zh

                    self._g2p[language] = zh.ZHG2P()
            except Exception as e:
                raise LocalVoiceError(
                    f"{language_name(language)} needs the misaki package "
                    f"(pip install misaki[ja,zh]): {type(e).__name__}: {e}"
                ) from e
        result = self._g2p[language](text)
        return result[0] if isinstance(result, tuple) else result

    def _run(self, kokoro, language, text):
        voice, espeak, native = self._voice_for(language)
        if not native and language not in self._approximated:
            self._approximated.add(language)
            self._log(
                f"local voice has no {language_name(language)} voice; "
                f"approximating it with {voice}"
            )
        speed = float(self.cfg.get("local_voice_speed") or 1.0)
        if language in ("ja", "zh"):
            phonemes = self._phonemes(language, text)
            if not phonemes.strip():
                return None, 0
            return kokoro.create(phonemes, voice=voice, speed=speed, is_phonemes=True)
        return kokoro.create(text, voice=voice, speed=speed, lang=espeak)

    def synthesize(self, text: str) -> bytes:
        """One line as WAV bytes (16-bit mono). Raises LocalVoiceError when it
        cannot be spoken."""
        import numpy as np

        with self._lock:
            kokoro = self._load()
            try:
                pieces, rate = [], 24000
                for language, part in language_runs(text):
                    if not any(_script(ch) is not None or ch.isdigit() for ch in part):
                        continue
                    samples, got = self._run(kokoro, language, part)
                    if samples is None or not len(samples):
                        continue
                    rate = got
                    if pieces:
                        pieces.append(np.zeros(int(rate * RUN_GAP_SECONDS), dtype=np.float32))
                    pieces.append(np.asarray(samples, dtype=np.float32))
            finally:
                self._rearm()
        if not pieces:
            raise LocalVoiceError("the local voice produced no audio")
        pcm = (np.clip(np.concatenate(pieces), -1.0, 1.0) * 32767).astype("<i2")
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm.tobytes())
        return out.getvalue()
