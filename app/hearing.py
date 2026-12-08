"""Local acoustic observations, never emotion or identity claims."""
import io
import wave

# numpy is imported by the two functions that measure sound, not here: the server imports
# this module at start, and numpy is 12 MB that a Nova nobody speaks to never needs.


def delivery(samples, rate=16000):
    """Describe pitch movement only when enough periodic speech is measurable.

    Absolute loudness is deliberately omitted: phone AGC and distance change it.
    """
    import numpy as np

    pitches = []
    for at in range(0, len(samples) - 640 + 1, 320):
        frame = np.asarray(samples[at:at + 640], dtype=np.float64)
        frame = frame - frame.mean()
        if np.sqrt(np.mean(frame * frame)) < 0.008:
            continue
        frame *= np.hanning(len(frame))
        corr = np.correlate(frame, frame, mode="full")[len(frame) - 1:]
        lo, hi = int(rate / 350), int(rate / 70)
        lag = lo + int(np.argmax(corr[lo:hi + 1]))
        if corr[0] > 0 and corr[lag] / corr[0] >= 0.65:
            pitches.append(rate / lag)
    if len(pitches) < 15:
        return {}
    semitones = 12 * np.log2(np.asarray(pitches))
    spread = float(np.percentile(semitones, 90) - np.percentile(semitones, 10))
    return {"pitch_movement": "varied" if spread >= 5 else "steady" if spread <= 2 else "moderate"}


def wav_delivery(audio):
    import numpy as np

    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
                return {}
            samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768
    except (wave.Error, EOFError, ValueError):
        return {}
    return delivery(samples)


def delivery_context(value):
    """Allowlisted, transient prompt context; clients cannot inject instructions.
    One paragraph, or "" when there is nothing to say (see server.system_prompt)."""
    movement = value.get("pitch_movement") if isinstance(value, dict) else None
    if movement not in ("varied", "steady", "moderate"):
        return ""
    return (f"Current spoken turn: measured pitch movement is {movement}. "
            "This is an uncertain acoustic cue, not an emotion diagnosis. Consider it "
            "alongside the words and conversation. Do not infer anger, sarcasm, intent "
            "or identity from pitch alone, and do not mention the measurement unprompted.")
