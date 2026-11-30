"""Whose voice is it? The owner's voice check for the Discord bridge.

The bridge only ever takes the owner's own Discord audio stream, but a
microphone hears the whole room: somebody beside them, a video, a speaker
playing another call. This tells those apart from the owner by comparing each
stretch of speech with a voiceprint made once from the owner's own voice.

What is kept: one small file, owner-voice.json, in the folder given on the
command line (%LOCALAPPDATA%\\waifu\\discord-bridge\\voice). It holds a list of
numbers that describes how the owner's voice sounds (a speaker embedding); no
sound is stored, and nothing can be played back from it. Sound passes through
memory only, and nothing at all is kept of speech that is not the owner's.
Everything runs on this PC.

    python speaker.py serve  <folder>               started by bridge.mjs
    python speaker.py enroll <folder> me.wav ...    voiceprint from recordings
                                                    of yourself (any format)
    python speaker.py score  <folder> clip.wav ...  how well clips match it
    python speaker.py forget <folder>               delete the voiceprint

serve, in:  1 byte, 4 bytes (little-endian length), that many bytes of WAV
            (16 kHz mono 16-bit); the first byte says what to do with it:
              V  compare with the voiceprint        -> {"score": 0.63}
              E  add to an enrolment (memory only)  -> {"clips": n, "seconds": s}
              F  finish the enrolment and save it   -> {"saved": true, ...}
              X  drop an enrolment                  -> {"dropped": true}
              D  delete the voiceprint              -> {"forgotten": true}
       out: one line of JSON per request, {"error": ...} when it failed;
            first of all {"ready": true, "enrolled": bool}.

A score is the cosine similarity of two voices: near 0 for different people,
usually 0.5 to 0.9 for the same person. The bridge decides what is enough
(DISCORD_VOICE_MATCH).
"""
import io
import json
import os
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

MODEL = "wespeaker_en_voxceleb_resnet34_LM.onnx"
RATE = 16000
LEAST_SECONDS = 0.5         # less sound than this says nothing about a voice
LEAST_ENROL_SECONDS = 8     # in all, before a voiceprint is worth saving


def load(folder):
    """The embedding model. Its package lives beside the bridge's own, not in
    Nova's Python environment (it brings its own copy of onnxruntime)."""
    sys.path.insert(0, str(folder))
    for dlls in (folder / "sherpa_onnx" / "lib", folder / "bin"):
        if dlls.is_dir():
            os.add_dll_directory(str(dlls))
    import sherpa_onnx

    model = folder / MODEL
    if not model.is_file():
        raise FileNotFoundError(f"{model} is missing (discord\\run.bat fetches it)")
    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=2, provider="cpu")
    return sherpa_onnx.SpeakerEmbeddingExtractor(config)


def wav_samples(data):
    """16-bit mono WAV bytes from the bridge -> floats between -1 and 1."""
    import numpy as np

    with wave.open(io.BytesIO(data), "rb") as w:
        if w.getframerate() != RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("expected 16 kHz mono 16-bit sound")
        pcm = w.readframes(w.getnframes())
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768


def file_samples(path):
    """A recording in any format ffmpeg reads -> 16 kHz mono floats."""
    import av
    import numpy as np

    parts = []
    with av.open(str(path)) as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            parts.append(out.to_ndarray().reshape(-1))
    if not parts:
        raise ValueError(f"no sound in {path}")
    return np.concatenate(parts).astype(np.float32) / 32768


class Voice:
    def __init__(self, folder):
        import numpy as np

        self.np = np
        self.folder = folder
        self.file = folder / "owner-voice.json"
        self.extractor = load(folder)
        self.print = None           # the owner's voiceprint, unit length
        self.taken = []             # an enrolment under way: (embedding, seconds)
        self.read()

    def read(self):
        self.print = None
        try:
            saved = json.loads(self.file.read_text("utf-8"))
            if saved.get("model") == MODEL:
                self.print = self.unit(self.np.array(saved["embedding"], dtype=self.np.float32))
        except (OSError, ValueError, KeyError):
            pass

    def unit(self, v):
        return v / max(float(self.np.linalg.norm(v)), 1e-9)

    def embed(self, samples):
        if len(samples) < LEAST_SECONDS * RATE:
            raise ValueError("too short to tell a voice from")
        stream = self.extractor.create_stream()
        stream.accept_waveform(RATE, samples)
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            raise ValueError("too short to tell a voice from")
        return self.unit(self.np.array(self.extractor.compute(stream), dtype=self.np.float32))

    def score(self, samples):
        if self.print is None:
            raise RuntimeError("no voiceprint yet")
        return round(float(self.np.dot(self.print, self.embed(samples))), 3)

    def inspect(self, samples):
        """Check local windows as well as the mean: a second speaker must not
        ride through on a good whole-clip match. Never splice uncertain words.
        Scores are similarities, not calibrated probabilities.
        """
        score = self.score(samples)
        windows = []
        width, hop = int(1.5 * RATE), int(0.75 * RATE)
        starts = list(range(0, max(1, len(samples) - width + 1), hop))
        if len(samples) > width:
            starts.append(len(samples) - width)
        for at in sorted(set(starts)):
            piece = samples[at:at + width]
            if len(piece) < LEAST_SECONDS * RATE:
                continue
            # Quiet windows contain no useful speaker evidence.
            frames = piece[:len(piece) // 320 * 320].reshape(-1, 320)
            active = self.np.sqrt(self.np.mean(frames ** 2, axis=1)) > 0.008
            if int(active.sum()) < 15:
                continue
            windows.append(self.score(piece))
        return {"score": score, "window_scores": windows,
                "seconds": round(len(samples) / RATE, 3)}

    def add(self, samples):
        # Bound each enrollment sample so one long clip cannot hide another voice.
        for at in range(0, len(samples), int(2.5 * RATE)):
            piece = samples[at:at + int(2.5 * RATE)]
            if len(piece) >= RATE:
                self.taken.append((self.embed(piece), len(piece) / RATE))
        return {"clips": len(self.taken), "seconds": round(sum(s for _, s in self.taken), 1)}

    def finish(self):
        """Save the voiceprint: the average of the clips, longer ones counting
        for more. Each clip is also scored against the others, which shows
        what the owner's own voice scores and whether one clip was somebody
        else (it would stand well apart from the rest)."""
        np, taken = self.np, self.taken
        self.taken = []
        seconds = sum(s for _, s in taken)
        if seconds < LEAST_ENROL_SECONDS:
            raise ValueError(f"only {seconds:.0f} seconds of speech; that is too little for a voiceprint")
        mean = lambda items: self.unit(np.sum([e * s for e, s in items], axis=0))
        own = [round(float(np.dot(e, mean(taken[:i] + taken[i + 1:]))), 3) for i, (e, _) in enumerate(taken)] if len(taken) > 1 else []
        voice = mean(taken)
        if own and min(own) < 0.4:
            raise ValueError("enrollment voices are inconsistent; try again alone in a quiet room")
        self.folder.mkdir(parents=True, exist_ok=True)
        temp = self.file.with_suffix(".tmp")
        temp.write_text(json.dumps({
            "what": "A description of the owner's voice (a speaker embedding). Not sound; nothing can be played from it.",
            "model": MODEL, "made": time.strftime("%Y-%m-%d %H:%M"), "clips": len(taken),
            "seconds": round(seconds, 1), "own_scores": own, "embedding": [round(float(x), 6) for x in voice],
        }), "utf-8")
        temp.replace(self.file)
        self.print = voice
        return {"saved": True, "clips": len(taken), "seconds": round(seconds, 1), "own_scores": own}

    def forget(self):
        self.taken = []
        self.print = None
        try:
            self.file.unlink()
        except FileNotFoundError:
            pass
        return {"forgotten": True}


def serve(folder):
    out = sys.stdout
    sys.stdout = sys.stderr          # nothing but our JSON may reach the pipe

    def tell(**message):
        out.write(json.dumps(message) + "\n")
        out.flush()

    try:
        voice = Voice(folder)
        import numpy as np
        voice.embed(np.zeros(RATE, dtype=np.float32))    # so a broken install fails here, not mid-call
    except Exception as e:
        tell(error=f"{type(e).__name__}: {e}")
        return 1
    tell(ready=True, enrolled=voice.print is not None)

    stdin = sys.stdin.buffer
    while True:
        head = stdin.read(5)
        if len(head) < 5:
            return 0                 # the bridge has gone
        op, data = chr(head[0]), stdin.read(int.from_bytes(head[1:], "little"))
        try:
            if op == "V":
                samples = wav_samples(data)
                from app.hearing import delivery
                tell(**voice.inspect(samples), delivery=delivery(samples))
            elif op == "A":
                from app.hearing import delivery
                tell(delivery=delivery(wav_samples(data)))
            elif op == "E":
                tell(**voice.add(wav_samples(data)))
            elif op == "F":
                tell(**voice.finish())
            elif op == "X":
                voice.taken = []
                tell(dropped=True)
            elif op == "D":
                tell(**voice.forget())
            else:
                tell(error=f"unknown request {op!r}")
        except Exception as e:
            tell(error=f"{e}")


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("serve", "enroll", "score", "forget"):
        print(__doc__)
        return 2
    what, folder, files = sys.argv[1], Path(sys.argv[2]), sys.argv[3:]
    if what == "serve":
        return serve(folder)
    voice = Voice(folder)
    if what == "forget":
        voice.forget()
        print("The voiceprint is deleted; the bridge checks no voices until a new one is made.")
    elif what == "enroll":
        if not files:
            print("Give one or more recordings of yourself (and only yourself) talking, 20 seconds or more in all.")
            return 2
        for name in files:
            # Cut into stretches of up to ten seconds, as speech arrives in a call.
            samples = file_samples(name)
            for at in range(0, len(samples), 10 * RATE):
                piece = samples[at:at + 10 * RATE]
                if len(piece) >= 2 * RATE:
                    voice.add(piece)
        done = voice.finish()
        print(f"Voiceprint saved to {voice.file} from {done['seconds']} seconds of sound.")
        if done["own_scores"]:
            print(f"Your own clips score {min(done['own_scores'])} to {max(done['own_scores'])} against it.")
    else:
        for name in files:
            print(f"{voice.score(file_samples(name)):6.3f}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
