"""Speech: Whisper (local, on CPU) for hearing. For speaking, Fish Audio first
(streamed, so she starts talking sooner), and the local Kokoro voice (CPU, see
local_voice.py) whenever Fish Audio has no key, no credit, an error or a
timeout, or the line is in a language listed in "local_voice_languages". The
model decides what she says; the voices only perform it."""
import gc
import importlib.util
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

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
FISH_KEEPALIVE_SECONDS = 120    # how long the connection to Fish Audio stays open between lines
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
    """FISH_API_KEY from the environment, else the file named by fish_key_file (the key alone,
    or a FISH_API_KEY=... line), else the inline fish_api_key of older configs."""
    key = os.environ.get("FISH_API_KEY", "").strip()
    key_file = str(cfg.get("fish_key_file") or "").strip()
    if not key and key_file:
        try:
            for line in Path(os.path.expandvars(key_file)).read_text(encoding="utf-8-sig").splitlines():
                if line.lstrip().startswith("#"):
                    continue
                name, sep, value = line.partition("=")
                found = (value if sep and name.strip() == "FISH_API_KEY" else line if not sep else "").strip().strip("\"'")
                if found:
                    key = found
                    break
        except OSError:
            pass
    return key or str(cfg.get("fish_api_key") or "").strip()


def _log(message):
    """One line in the server log. Kept to plain ASCII so that nothing a
    service or a model put in an error can break the console."""
    print("[voice] " + str(message).encode("ascii", "backslashreplace").decode("ascii"), flush=True)


def load_whisper(name, **options):
    """faster_whisper's WhisperModel, loaded from the copy already on disk.

    Left to itself, WhisperModel first asks huggingface.co whether the model
    changed, even when it is downloaded. With the internet slow or DNS failing
    that question hangs: a 1.2 s load took 22 s with the network unreachable
    (measured 2026-12-12), and every word said meanwhile waited behind it. So
    the disk copy is used without asking; only a model that was never
    downloaded goes to the network, once."""
    from faster_whisper import WhisperModel

    try:
        return WhisperModel(name, local_files_only=True, **options)
    except Exception as e:
        if not any(c.__name__ == "LocalEntryNotFoundError" for c in type(e).__mro__):
            raise
    _log(f"speech model {name} is not on this PC yet: downloading it")
    return WhisperModel(name, **options)


def _wav_seconds(audio: bytes) -> float:
    """Length of a 16 kHz mono 16-bit WAV (what the page and the bridge send)."""
    return max(0, len(audio) - 44) / 32000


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


class FastHearing:
    """Whisper on the graphics card, in a process of its own.

    On the CPU a sentence takes about a second and a half to recognise however
    short it is, the largest single wait between speaking to her page and
    hearing her answer; on the graphics card it takes a fraction of that. The
    work is done by discord/stt.py, the helper the Discord bridge already uses
    in calls, with the NVIDIA libraries the bridge keeps beside its packages.
    It is a separate process because a missing library takes the whole process
    down rather than raising an error. Whenever it is not there, not ready or
    has failed, transcribe() returns None and the CPU model is used as before.

    "whisper_device" in config.json: "auto" (the default) uses it when it can
    start, "cpu" never does. It holds about a gigabyte of video memory while
    loaded, and is unloaded with the CPU model after "whisper_idle_minutes".
    """
    RETRY_SECONDS = 600     # after a failure, how long before it is tried again
    # How long a clip may take on the card before the CPU is given it instead. The card does a
    # 30-second clip in well under a second, so anything near this is a stuck helper, not work.
    ANSWER_BASE_SECONDS = 4.0
    ANSWER_PER_AUDIO_SECOND = 0.25

    def __init__(self, cfg, log):
        self.cfg, self._log = cfg, log
        self._child = None
        self._answers = None
        self._lock = threading.Lock()
        self._use = threading.Lock()   # one clip at a time through the pipe
        self._retry_at = 0.0
        self._started_at = 0.0
        self._settled = threading.Event()   # set once the helper is ready or has failed
        self.ready = False

    def _paths(self):
        root = Path(__file__).resolve().parent.parent
        home = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "waifu"
        return root / "discord" / "stt.py", home / "discord-bridge" / "cuda"

    @property
    def wanted(self) -> bool:
        if str(self.cfg.get("whisper_device") or "auto").strip().lower() == "cpu":
            return False
        script, libraries = self._paths()
        return script.is_file() and libraries.is_dir()

    @property
    def running(self) -> bool:
        return self._child is not None

    def start(self):
        """Begin loading, if it is wanted and not already there. Returns at
        once: ready turns True when the model is on the card."""
        with self._lock:
            if self._child is not None or not self.wanted or time.monotonic() < self._retry_at:
                return
            script, libraries = self._paths()
            try:
                child = subprocess.Popen(
                    [sys.executable, str(script), str(self.cfg["whisper_model"]), str(libraries)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as e:
                self._retry_at = time.monotonic() + self.RETRY_SECONDS
                self._log(f"fast speech recognition could not start ({e}); using the CPU")
                return
            self._child, self._answers = child, queue.Queue()
            self._started_at = time.monotonic()
            self._settled = threading.Event()
            threading.Thread(target=self._read, args=(child, self._answers), daemon=True).start()

    def _read(self, child, answers):
        first = True
        try:
            for line in child.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if first:   # how loading went: {"ready": true} or {"error": ...}
                    first = False
                    if self._child is not child:
                        return
                    if not message.get("ready"):
                        return self._failed(str(message.get("error") or "it did not load"))
                    self.ready = True
                    self._settled.set()
                    took = time.monotonic() - self._started_at
                    self._log(f"fast speech recognition ready on the graphics card in {took:.1f}s")
                    continue
                answers.put(message)
        except (OSError, ValueError):
            pass
        finally:
            try:
                child.stdout.close()
            except OSError:
                pass
        answers.put(None)   # it has gone
        if first and self._child is child:
            self._failed("it stopped while loading")

    def _failed(self, why):
        self._log(f"fast speech recognition is off ({why}); using the CPU")
        self._retry_at = time.monotonic() + self.RETRY_SECONDS
        # Stopping a stuck helper can take seconds (it is asked to leave, then killed): the clip
        # that found it stuck goes to the CPU now rather than after that.
        with self._lock:
            self.ready = False
        self._settled.set()
        threading.Thread(target=self.stop, daemon=True).start()

    # A helper still loading is usually ready within about 2 s of starting (measured: 1.8-2.0 s),
    # and then does a clip in a fifth of a second, where the CPU takes 1.2-1.7 s. So a clip that
    # arrives while it loads waits for it, but never past this long after it was started.
    LOADING_WAIT_SECONDS = 3.0

    def wait_while_loading(self) -> float:
        """Wait (bounded) for a helper that is still loading; seconds waited."""
        if self.ready or self._child is None:
            return 0.0
        left = self._started_at + self.LOADING_WAIT_SECONDS - time.monotonic()
        if left <= 0:
            return 0.0
        began = time.monotonic()
        self._settled.wait(left)
        return time.monotonic() - began

    def transcribe(self, audio: bytes):
        """The words in a WAV clip, or None when the CPU has to do it."""
        if not self.ready:
            return None
        limit = self.ANSWER_BASE_SECONDS + self.ANSWER_PER_AUDIO_SECOND * _wav_seconds(audio)
        with self._use:
            child, answers = self._child, self._answers
            if not self.ready or child is None:
                return None
            try:
                child.stdin.write(len(audio).to_bytes(4, "little") + audio)
                child.stdin.flush()
                message = answers.get(timeout=limit)
            except queue.Empty:
                self._failed(f"no answer in {limit:.0f}s")
                return None
            except (OSError, ValueError) as e:
                self._failed(type(e).__name__)
                return None
        if not message or "text" not in message:
            self._failed(str((message or {}).get("error") or "it stopped"))
            return None
        return str(message["text"]).strip()

    def stop(self):
        with self._lock:
            child, self._child, self._answers, self.ready = self._child, None, None, False
        self._settled.set()
        if child is not None:
            try:
                child.stdin.close()     # stt.py leaves when its input ends
            except OSError:
                pass
            try:
                child.wait(timeout=3)
            except Exception:
                child.kill()
                try:
                    child.wait(timeout=3)
                except Exception:
                    pass


class Voice:
    LOAD_RETRY_SECONDS = 30

    def __init__(self, cfg):
        self.cfg = cfg
        self.fast = FastHearing(cfg, _log)
        self._whisper = None
        self._stt_used = 0.0        # when Whisper last did anything
        self._idle_watch = None     # the thread that unloads it once idle
        self._stt_lock = threading.Lock()    # the two above; held only for a moment
        self._load_lock = threading.Lock()   # loading the CPU model
        self._cpu_lock = threading.Lock()    # one clip at a time on the CPU model
        self._load_problem = ""
        self._load_retry_at = 0.0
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
        return self._whisper is not None or self.fast.ready

    def warm_up(self):
        """Have Whisper loaded before the words arrive: called when the mic is
        switched on and when speech starts, so loading overlaps the talking.
        The copy on the graphics card is started as well (it loads in its own
        process); until that one is ready the CPU model does the work. Never
        holds up a clip being recognised: loading has a lock of its own."""
        try:
            self.fast.start()
            if self.fast.ready:
                self._touch()
            else:
                self._model()
        except Exception as e:
            _log(f"speech recognition failed to load: {e}")

    def _touch(self):
        """Speech recognition was just used, or is about to be: idle time is
        counted from here."""
        with self._stt_lock:
            self._stt_used = time.monotonic()
            if self.idle_seconds and self._idle_watch is None:
                self._idle_watch = threading.Thread(target=self._unload_when_idle, daemon=True)
                self._idle_watch.start()

    def _model(self, timings=None):
        """The loaded CPU model, loading it if need be. A failed load is not
        tried again for LOAD_RETRY_SECONDS, so a broken install answers at once
        rather than costing every clip another attempt; it never switches
        hearing off for good, as a passing fault (a full disk, say) would have."""
        if self.stt_error is not None:
            raise RuntimeError(self.stt_error)
        model = self._whisper
        if model is None:
            waited = time.monotonic()
            with self._load_lock:
                model = self._whisper
                if model is None:
                    if time.monotonic() < self._load_retry_at:
                        raise RuntimeError(self._load_problem)
                    began = time.monotonic()
                    try:
                        model = self._whisper = load_whisper(
                            self.cfg["whisper_model"], device="cpu", compute_type="int8"
                        )
                    except Exception as e:
                        self._load_problem = f"the speech model could not be loaded: {e}"
                        self._load_retry_at = time.monotonic() + self.LOAD_RETRY_SECONDS
                        _log(self._load_problem)
                        raise RuntimeError(self._load_problem) from e
                    took = time.monotonic() - began
                    if took > 3:   # normally about a second
                        _log(f"CPU speech model took {took:.1f}s to load")
            if timings is not None:
                timings["load_s"] = time.monotonic() - waited
        self._touch()
        return model

    def _unload_when_idle(self):
        while True:
            with self._stt_lock:
                idle = self.idle_seconds
                left = self._stt_used + idle - time.monotonic()
                if not idle or (self._whisper is None and not self.fast.running):
                    self._idle_watch = None
                    return
                if left <= 0:
                    self._idle_watch = None
                    break
            time.sleep(left)
        # Not while a clip is being loaded for or worked on: those locks are taken first.
        with self._load_lock, self._cpu_lock, self.fast._use:
            with self._stt_lock:
                if self._idle_watch is not None or self._stt_used + idle > time.monotonic():
                    return  # used again meanwhile; its own watch takes over
            self._unload()

    def _unload(self):
        self.fast.stop()
        self._whisper = None
        try:   # the voice-activity filter keeps its own model alive otherwise
            from faster_whisper.vad import get_vad_model

            get_vad_model.cache_clear()
        except Exception:
            pass
        gc.collect()
        _release_freed_memory()

    def transcribe(self, audio: bytes, timings=None) -> str:
        """The words in a WAV clip. timings, a dict if given, gets how long each
        part took (engine, wait_gpu_s, fast_s, load_s, queue_s, cpu_s, total_s) for the log.
        Accuracy is not traded for speed here: both engines run the same model
        with the same beam."""
        t = timings if timings is not None else {}
        began = time.monotonic()
        self.fast.start()   # no wait: it is used from the first clip it is ready for
        text = None
        waited = self.fast.wait_while_loading()
        if waited >= 0.01:
            t["wait_gpu_s"] = waited
        if self.fast.ready:
            text = self.fast.transcribe(audio)
            t["fast_s"] = time.monotonic() - began
        if text is not None:
            t["engine"] = "gpu"
        else:
            model = self._model(t)
            waited = time.monotonic()
            with self._cpu_lock:
                t["queue_s"] = time.monotonic() - waited
                run = time.monotonic()
                segments, _ = model.transcribe(
                    io.BytesIO(audio), language="en", vad_filter=True, beam_size=5,
                    condition_on_previous_text=False,
                )
                text = " ".join(s.text.strip() for s in segments).strip()
                t["cpu_s"] = time.monotonic() - run
            t["engine"] = "cpu"
        self._touch()   # idle is counted from the end of the work
        t["total_s"] = time.monotonic() - began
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
                    timeout=httpx.Timeout(seconds, connect=min(seconds, 5)),
                    # httpx lets go of a connection after 5 s unused, which is
                    # every pause in a conversation: her next line then began by
                    # connecting again, up to a quarter of a second (measured).
                    limits=httpx.Limits(keepalive_expiry=FISH_KEEPALIVE_SECONDS),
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
