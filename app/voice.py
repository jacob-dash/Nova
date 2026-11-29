"""Speech: Whisper (local, on CPU) for hearing. For speaking, Fish Audio first
(streamed, so she starts talking sooner), and the local Kokoro voice (CPU, see
local_voice.py) whenever Fish Audio has no key, no credit, an error or a
timeout, or the line is in a language listed in "local_voice_languages". The
model decides what she says; the voices only perform it."""
import gc
import importlib.util
import io
import os
import re
import threading
import time

from .local_voice import LocalVoice, detect_language, language_name

FISH_URL = "https://api.fish.audio/v1/tts"
FISH_RATE = 44100           # raw 16-bit mono PCM, streamed as it is generated
# Fish Audio's S2 models act out free-form [bracket] cues placed before a line.
FISH_CUE = {
    "happy": "[cheerful]",
    "smug": "[smug, teasing]",
    "angry": "[pouting, indignant]",
    "sad": "[soft, sulky]",
    "surprised": "[surprised]",
    "thinking": "[musing]",
}
# Sounds she can make, written [laugh] in her reply: (Fish Audio's cue, the sound
# spelled out). The cue alone is often just a tone of voice; with the sound spelled
# out after it she reliably makes it. The local voice only gets the spelling.
SOUNDS = {
    "laugh": ("[laughing]", "Ahaha!"),
    "giggle": ("[giggling]", "Ehehe!"),
    "sigh": ("[sighing]", "Haah..."),
    "gasp": ("[gasping]", "Hah!"),
}
# After a failure Fish Audio is skipped for a while, so a dead key or an empty
# balance costs one failed request rather than a delay on every sentence.
FISH_RETRY_SECONDS = 60
FISH_RETRY_REFUSED_SECONDS = 600
FISH_REFUSALS = {
    401: "Fish Audio rejected the API key",
    402: "Fish Audio has no API credit left",
    429: "Fish Audio is busy",
}


class FishFailed(RuntimeError):
    def __init__(self, message, retry_after=FISH_RETRY_SECONDS):
        super().__init__(message)
        self.retry_after = retry_after


def _fish_key(cfg) -> str:
    return (os.environ.get("FISH_API_KEY") or str(cfg.get("fish_api_key") or "")).strip()


def _log(message):
    """One line in the server log. Kept to plain ASCII so that nothing a
    service or a model put in an error can break the console."""
    print("[voice] " + str(message).encode("ascii", "backslashreplace").decode("ascii"), flush=True)


def _release_freed_memory():
    """Hand memory that was just freed back to Windows. The C runtime keeps
    freed blocks for reuse, so without this an unloaded model still counts
    against the process."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.cdll.ucrtbase._heapmin()
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessWorkingSetSize.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t,
        ]
        kernel32.SetProcessWorkingSetSize(
            kernel32.GetCurrentProcess(), ctypes.c_size_t(-1), ctypes.c_size_t(-1)
        )
    except Exception:
        pass


class Voice:
    def __init__(self, cfg):
        self.cfg = cfg
        self._whisper = None
        self._stt_used = 0.0        # when Whisper last did anything
        self._idle_watch = None     # the thread that unloads it once idle
        self._stt_lock = threading.Lock()
        # Whisper is no longer loaded at startup, so a missing install is
        # noticed here instead: the page hides the mic when there is no hearing.
        self.stt_error = (
            None if importlib.util.find_spec("faster_whisper")
            else "speech recognition is not installed (faster-whisper)"
        )
        self._fish_http = None
        self._fish_lock = threading.Lock()
        self._fish_off_until = 0.0
        self._fish_problem = None   # why Fish Audio is being skipped, if it is
        self.local = LocalVoice(cfg, _log)

    @property
    def tts_available(self):
        return bool(_fish_key(self.cfg)) or self.local.available

    @property
    def stt_available(self):
        return self.stt_error is None

    # ---- hearing ----------------------------------------------------------
    # Whisper is by far the largest thing in this process, so it is only held
    # while someone is talking: loaded when speech is expected and dropped
    # again after "whisper_idle_minutes" without any.
    @property
    def idle_seconds(self) -> float:
        """Quiet time before Whisper is unloaded; 0 keeps it loaded for good."""
        try:
            minutes = float(self.cfg.get("whisper_idle_minutes", 5))
        except (TypeError, ValueError):
            minutes = 5.0
        return max(0.0, minutes) * 60

    @property
    def stt_loaded(self):
        return self._whisper is not None

    def warm_up(self):
        """Have Whisper loaded before the words arrive: called when the mic is
        switched on and when speech starts, so loading overlaps the talking."""
        try:
            with self._stt_lock:
                self._model()
        except Exception as e:
            _log(f"speech recognition failed to load: {e}")

    def _model(self):
        """The loaded model. Call with _stt_lock held."""
        if self.stt_error is not None:
            raise RuntimeError(self.stt_error)
        if self._whisper is None:
            try:
                from faster_whisper import WhisperModel

                self._whisper = WhisperModel(
                    self.cfg["whisper_model"], device="cpu", compute_type="int8"
                )
            except Exception as e:
                self.stt_error = str(e)
                raise
        self._stt_used = time.monotonic()
        if self.idle_seconds and self._idle_watch is None:
            self._idle_watch = threading.Thread(target=self._unload_when_idle, daemon=True)
            self._idle_watch.start()
        return self._whisper

    def _unload_when_idle(self):
        while True:
            with self._stt_lock:
                idle = self.idle_seconds
                left = self._stt_used + idle - time.monotonic()
                if not idle or self._whisper is None:
                    self._idle_watch = None
                    return
                if left <= 0:
                    self._idle_watch = None
                    self._unload()
                    return
            time.sleep(left)

    def _unload(self):
        self._whisper = None
        try:   # the voice-activity filter keeps its own model alive otherwise
            from faster_whisper.vad import get_vad_model

            get_vad_model.cache_clear()
        except Exception:
            pass
        gc.collect()
        _release_freed_memory()

    def transcribe(self, audio: bytes) -> str:
        with self._stt_lock:
            segments, _ = self._model().transcribe(
                io.BytesIO(audio), language="en", vad_filter=True, beam_size=5,
                condition_on_previous_text=False,
            )
            text = " ".join(s.text.strip() for s in segments).strip()
            self._stt_used = time.monotonic()   # idle is counted from the end of the work
            return text

    # ---- speaking ---------------------------------------------------------
    def _local_languages(self):
        listed = self.cfg.get("local_voice_languages") or []
        if isinstance(listed, str):
            listed = listed.replace(",", " ").split()
        return {str(code).strip().lower() for code in listed}

    def speak(self, text: str, emotion: str = "neutral"):
        """One line of speech, or None when there is nothing to say. Returns
        (kind, audio, fallback): ("pcm", an iterator of raw 16-bit mono PCM at
        FISH_RATE, None) from Fish Audio, or ("wav", bytes, why Fish Audio was
        not used) from the local voice. Raises only when neither could speak;
        every failure and every switch to the local voice is logged."""
        def sounds(cued):
            def one(match):
                cue, spelled = SOUNDS.get(match[1].lower(), (None, None))
                return "" if not cue else f"{cue} {spelled}" if cued else spelled
            return re.sub(r"[*_`#~]", "", re.sub(r"\[(\w+)\]", one, marked)).strip()

        marked = text
        text = sounds(False)
        if not re.search(r"\w", text):
            return None
        language = detect_language(text)
        if language in self._local_languages():
            problem = f"{language_name(language)} is set to use the local voice"
        elif not _fish_key(self.cfg):
            problem = "Fish Audio has no API key"
        elif time.time() < self._fish_off_until:
            wait = int(self._fish_off_until - time.time()) + 1
            problem = self._fish_problem or "Fish Audio failed a moment ago"
            _log(f"Fish Audio skipped for another {wait}s after: {problem}")
        else:
            try:
                cued = text if self.cfg.get("fish_model") == "s1" else sounds(True)
                return "pcm", self._fish(cued, emotion), None
            except Exception as e:
                problem = self._fish_failed(e)
        return "wav", self._speak_locally(text, language, problem), problem

    def _speak_locally(self, text, language, problem) -> bytes:
        """The line from the local voice, because of `problem`."""
        about = f"{language_name(language)} line, {len(text)} characters"
        unusable = self.local.problem
        if unusable:
            _log(f"TTS failure: no voice for this line ({about}): {problem}; and {unusable}")
            raise RuntimeError(f"{problem}, and {unusable}")
        started = time.monotonic()
        try:
            audio = self.local.synthesize(text)
        except Exception as e:
            _log(
                f"TTS failure: no voice for this line ({about}): {problem}; "
                f"and the local voice failed: {type(e).__name__}: {e}"
            )
            raise RuntimeError(f"{problem}, and the local voice failed too: {e}") from e
        _log(
            f"fallback: local voice used ({about}, "
            f"made in {time.monotonic() - started:.1f}s) because: {problem}"
        )
        return audio

    def _fish_failed(self, error) -> str:
        if isinstance(error, FishFailed):
            problem, retry_after = str(error), error.retry_after
        else:   # timeout, no connection, dropped connection
            problem = f"Fish Audio did not answer ({type(error).__name__})"
            retry_after = FISH_RETRY_SECONDS
        _log(f"TTS failure: {problem}; Fish Audio will be tried again in {retry_after}s")
        self._fish_problem = problem
        self._fish_off_until = time.time() + retry_after
        return problem

    def _fish(self, text, emotion):
        """Start one line on Fish Audio and return its audio as it arrives.
        Raises before returning if the first audio does not come, so the caller
        can still say the whole line with the local voice."""
        import httpx

        with self._fish_lock:
            if self._fish_http is None:   # kept open: reconnecting costs more than a short line
                seconds = float(self.cfg.get("fish_timeout_seconds") or 6)
                self._fish_http = httpx.Client(
                    timeout=httpx.Timeout(seconds, connect=min(seconds, 5))
                )
        model = self.cfg.get("fish_model") or "s2.1-pro-free"
        cue = FISH_CUE.get(emotion) if model != "s1" else None
        body = {
            "text": f"{cue} {text}" if cue else text,
            "format": "pcm",
            "sample_rate": FISH_RATE,
            "latency": self.cfg.get("fish_latency") or "balanced",
        }
        if str(self.cfg.get("fish_voice_id") or "").strip():
            body["reference_id"] = str(self.cfg["fish_voice_id"]).strip()
        response = self._fish_http.send(
            self._fish_http.build_request(
                "POST", FISH_URL, json=body,
                headers={"Authorization": f"Bearer {_fish_key(self.cfg)}", "model": model},
            ),
            stream=True,
        )
        try:
            status = response.status_code
            if status != 200:
                raise FishFailed(
                    FISH_REFUSALS.get(status, f"Fish Audio returned HTTP {status}"),
                    FISH_RETRY_REFUSED_SECONDS if status in (401, 402)
                    else 0 if status == 429 else FISH_RETRY_SECONDS,
                )
            chunks = response.iter_bytes()
            first = next(chunks, b"")
            if not first:
                raise FishFailed("Fish Audio sent no audio")
        except BaseException:
            response.close()
            raise

        def stream():
            try:
                yield first
                yield from chunks
            except Exception as e:   # too late to switch voices; the line ends early
                _log(f"TTS failure: Fish Audio stopped mid-line ({type(e).__name__}); the line ends early")
            finally:
                response.close()

        return stream()
