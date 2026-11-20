"""Speech: Whisper (local, on CPU) for hearing. For speaking, Fish Audio first
(streamed, so she starts talking sooner), and the OpenAI realtime voice
whenever Fish Audio has no key, no credit, an error or a timeout. Claude
decides what she says; the voice services only perform it."""
import base64
import io
import json
import os
import re
import threading
import time
import wave
from pathlib import Path

KEY_FILE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu" / "openai.key"
SAMPLE_RATE = 24000
SESSION_SECONDS = 50 * 60   # the service ends a session at 60 minutes

# How each mood is performed: a direction added to voice_style from
# config.json for that one line.
DIRECTION = {
    "neutral": "relaxed and playful, with a hint of mischief",
    "happy": "cheerful and warm, with a smile in her voice",
    "smug": "smug and teasing, savouring every word with a self-satisfied lilt",
    "angry": "pouty and indignant, huffy rather than truly angry",
    "sad": "small, soft and sulky, a little slower, trailing off at the ends",
    "surprised": "startled and wide-eyed, pitch jumping high",
    "thinking": "slow and musing, stretching words out as she works it through",
}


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
# After a failure Fish Audio is skipped for a while, so a dead key or an empty
# balance costs one failed request rather than a delay on every sentence.
FISH_RETRY_SECONDS = 60
FISH_RETRY_REFUSED_SECONDS = 600
FISH_REFUSALS = {
    401: "Fish Audio rejected the API key",
    402: "Fish Audio has no API credit left",
    429: "Fish Audio is busy",
}


class Refused(RuntimeError):
    """The service answered and said no (bad key, no credit, rejected request)."""


class FishFailed(RuntimeError):
    def __init__(self, message, retry_after=FISH_RETRY_SECONDS):
        super().__init__(message)
        self.retry_after = retry_after


def _fish_key(cfg) -> str:
    return (os.environ.get("FISH_API_KEY") or str(cfg.get("fish_api_key") or "")).strip()


def _api_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key and KEY_FILE.is_file():
        key = KEY_FILE.read_text(encoding="utf-8-sig").strip()
    return key


class Voice:
    def __init__(self, cfg):
        self.cfg = cfg
        self._whisper = None
        self._stt_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._socket = None         # (websocket, opened at)
        self.stt_error = None
        self._fish_http = None
        self._fish_lock = threading.Lock()
        self._fish_off_until = 0.0
        self._fish_problem = None   # why Fish Audio is being skipped, if it is

    @property
    def tts_available(self):
        return bool(_fish_key(self.cfg) or _api_key())

    @property
    def stt_available(self):
        return self.stt_error is None

    # ---- hearing ----------------------------------------------------------
    def warm_up(self):
        """Load Whisper ahead of the first request."""
        try:
            self._load_whisper()
        except Exception as e:
            print(f"[voice] speech recognition failed to load: {e}")

    def _load_whisper(self):
        with self._stt_lock:
            if self._whisper is None and self.stt_error is None:
                try:
                    from faster_whisper import WhisperModel

                    self._whisper = WhisperModel(
                        self.cfg["whisper_model"], device="cpu", compute_type="int8"
                    )
                except Exception as e:
                    self.stt_error = str(e)
                    raise
        return self._whisper

    def transcribe(self, audio: bytes) -> str:
        model = self._load_whisper()
        if model is None:
            raise RuntimeError(self.stt_error)
        with self._stt_lock:
            segments, _ = model.transcribe(
                io.BytesIO(audio), language="en", vad_filter=True, beam_size=3
            )
            return " ".join(s.text.strip() for s in segments).strip()

    # ---- speaking ---------------------------------------------------------
    def speak(self, text: str, emotion: str = "neutral"):
        """One line of speech, or None when there is nothing to say. Returns
        (kind, audio, fallback): ("pcm", an iterator of raw 16-bit mono PCM at
        FISH_RATE, None) from Fish Audio, or ("wav", bytes, why Fish Audio was
        not used) from OpenAI."""
        text = re.sub(r"\[\w+\]|[*_`#~]", "", text).strip()
        if not re.search(r"\w", text):
            return None
        problem = None
        if _fish_key(self.cfg):
            if time.time() < self._fish_off_until:
                problem = self._fish_problem
            else:
                try:
                    return "pcm", self._fish(text, emotion), None
                except Exception as e:
                    problem = self._fish_failed(e)
        try:
            return "wav", self.synthesize(text, emotion), problem
        except Exception as e:
            if problem:
                raise RuntimeError(f"{problem}, and the OpenAI fallback failed too: {e}") from e
            raise

    def _fish_failed(self, error) -> str:
        if isinstance(error, FishFailed):
            problem, retry_after = str(error), error.retry_after
        else:   # timeout, no connection, dropped connection
            problem = f"Fish Audio did not answer ({type(error).__name__})"
            retry_after = FISH_RETRY_SECONDS
        if problem != self._fish_problem or time.time() >= self._fish_off_until:
            print(f"[voice] {problem}; using the OpenAI voice")
        self._fish_problem = problem
        self._fish_off_until = time.time() + retry_after
        return problem

    def _fish(self, text, emotion):
        """Start one line on Fish Audio and return its audio as it arrives.
        Raises before returning if the first audio does not come, so the caller
        can still say the whole line with the other voice."""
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
                print(f"[voice] Fish Audio stopped mid-line ({type(e).__name__})")
            finally:
                response.close()

        return stream()

    def synthesize(self, text: str, emotion: str = "neutral") -> bytes:
        """One line of speech from OpenAI as WAV bytes. One socket is kept open
        and reused, because connecting takes longer than speaking a short line."""
        with self._tts_lock:
            try:
                return self._say(text, emotion)
            except Refused:
                self._close()
                raise
            except Exception:
                self._close()
                return self._say(text, emotion)   # stale socket: reconnect once

    def _close(self):
        if self._socket:
            try:
                self._socket[0].close()
            except Exception:
                pass
        self._socket = None

    def _connect(self):
        from websockets.sync.client import connect

        if self._socket and time.time() - self._socket[1] < SESSION_SECONDS:
            return self._socket[0]
        self._close()
        key = _api_key()
        if not key:
            raise Refused(f"no OpenAI API key (expected in {KEY_FILE})")
        try:
            ws = connect(
                f"wss://api.openai.com/v1/realtime?model={self.cfg['openai_realtime_model']}",
                additional_headers={"Authorization": f"Bearer {key}"},
                max_size=None, open_timeout=15,
            )
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (401, 403, 404, 429):
                raise Refused(f"OpenAI refused the connection (HTTP {status})") from e
            raise
        ws.send(json.dumps({
            "type": "session.update",
            "session": {
                "type": "realtime",
                "output_modalities": ["audio"],
                "audio": {
                    "input": {"turn_detection": None},
                    "output": {
                        "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                        "voice": self.cfg["openai_voice"],
                    },
                },
            },
        }))
        self._socket = (ws, time.time())
        return ws

    def _say(self, text, emotion) -> bytes:
        ws = self._connect()
        direction = DIRECTION.get(emotion, DIRECTION["neutral"])
        ws.send(json.dumps({
            "type": "response.create",
            "response": {
                "conversation": "none",   # every line stands alone; nothing accumulates
                "input": [],
                "output_modalities": ["audio"],
                "instructions": (
                    f"{self.cfg['voice_style']}\nFor this line she is {direction}.\n"
                    "You are only her voice. Say exactly the following text, word for word. "
                    "Do not reply to it, add to it, or leave anything out:\n\n" + text
                ),
            },
        }))
        pcm = bytearray()
        while True:
            event = json.loads(ws.recv(timeout=45))
            kind = event.get("type")
            if kind == "response.output_audio.delta":
                pcm += base64.b64decode(event["delta"])
            elif kind == "error":
                raise Refused(f"OpenAI error: {event['error'].get('message')}")
            elif kind == "response.done":
                response = event.get("response", {})
                if response.get("status") != "completed":
                    detail = (response.get("status_details") or {}).get("error") or {}
                    raise Refused(
                        f"OpenAI did not finish the line ({response.get('status')}): "
                        f"{detail.get('message', '')}"
                    )
                break
        buf = io.BytesIO()
        with wave.open(buf, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            out.writeframes(bytes(pcm))
        return buf.getvalue()
