"""Fast speech recognition for the Discord bridge: the same Whisper model Nova
uses, but on the graphics card, where a sentence takes a fraction of a second
instead of about two on the CPU. bridge.mjs starts this as a child process and
talks to it over its pipes (no port); when it cannot start (no NVIDIA card, or
the libraries are missing) the bridge falls back to Nova's own /api/stt.

    python stt.py <model> <folder holding the NVIDIA libraries>

In:  4 bytes (little-endian length), then that many bytes of WAV, repeated.
Out: one line of JSON per clip, {"text": ...} or {"error": ...}; first of all
     {"ready": true} once the model is loaded.
"""
import io
import json
import os
import sys
from pathlib import Path


def main():
    model_name, libraries = sys.argv[1], Path(sys.argv[2])
    out = sys.stdout
    sys.stdout = sys.stderr          # nothing but our JSON may reach the pipe

    def tell(**message):
        out.write(json.dumps(message) + "\n")
        out.flush()

    try:
        # cuBLAS and cuDNN are installed beside the bridge's packages, not in
        # Nova's Python environment: point Windows at them before loading.
        for folder in libraries.glob("nvidia/*/bin"):
            os.add_dll_directory(str(folder))
            os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"
        from faster_whisper import WhisperModel

        # From the copy on disk, without first asking huggingface.co whether it changed: with DNS
        # failing that question hung the load for 20 s and more. Only a model never downloaded
        # goes to the network.
        try:
            model = WhisperModel(model_name, device="cuda", compute_type="float16", local_files_only=True)
        except Exception as e:
            if not any(c.__name__ == "LocalEntryNotFoundError" for c in type(e).__mro__):
                raise
            model = WhisperModel(model_name, device="cuda", compute_type="float16")

        def transcribe(wav):
            segments, _ = model.transcribe(
                io.BytesIO(wav), language="en", beam_size=5, vad_filter=True,
                condition_on_previous_text=False,
            )
            return " ".join(s.text.strip() for s in segments).strip()

        # One silent second, so a missing library fails here and not mid-call.
        import wave
        warm = io.BytesIO()
        with wave.open(warm, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(b"\0" * 32000)
        transcribe(warm.getvalue())
    except Exception as e:
        tell(error=f"{type(e).__name__}: {e}")
        return 1
    tell(ready=True)

    stdin = sys.stdin.buffer
    while True:
        head = stdin.read(4)
        if len(head) < 4:
            return 0                 # the bridge has gone
        wav = stdin.read(int.from_bytes(head, "little"))
        try:
            tell(text=transcribe(wav))
        except Exception as e:
            tell(error=f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    sys.exit(main())
