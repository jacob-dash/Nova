# A local voice for Nova: research, 20 November 2026

Research only. No code was changed and nothing was installed.

## Bottom line

**Recommendation: GPT-SoVITS (v2ProPlus)**, run as a small local server that `app/voice.py` calls instead of OpenAI. It is the model the anime and VTuber community actually uses for cute character voices, it is MIT licensed, it clones a voice from a few seconds of audio, and published tests show first audio in roughly 0.3 to 0.4 seconds.

Top 3:

1. **GPT-SoVITS v2ProPlus**: best fit for the anime-girl sound.
2. **Qwen3-TTS**: lets you invent the voice from a written description, and has speed numbers measured on an RTX 4060 on Windows.
3. **Chatterbox Turbo**: the most natural, ElevenLabs-like English, but the least proven for a high, cute voice.

Two honest caveats:

- I could not listen to anything. Every quality statement here comes from published reports, and none of them tested an English anime-girl voice directly. A short listening test of the top two before committing is worth the hour.
- Nothing local fully matches ElevenLabs yet. The best open models are close on plain naturalness; the gap is in consistency and in acting range.

## This PC

| Part | What it has |
|---|---|
| GPU | NVIDIA GeForce RTX 4060, 8 GB VRAM |
| VRAM in use right now | about 4.8 GB, with no AI model loaded |
| RAM | 64 GB |
| CPU | AMD Ryzen 7 8700F, 8 cores / 16 threads |

The important number is the VRAM already in use. Three 4K monitors plus browsers, Discord, Steam and the rest hold about 4.8 GB, which leaves **roughly 3.3 GB free** for a voice model. That is the real budget, not 8 GB. If a model spills past it, Windows quietly moves it to system memory and it becomes several times slower.

What this rules in and out:

- Small models (under about 3 GB) fit as things stand.
- Mid-size models (4 to 5 GB) need a few GPU-heavy apps closed, or will run slow.
- Large models (Fish S2 Pro, Orpheus, the 1.7B Qwen model for live use) do not fit.

RAM and CPU are generous. Whisper already runs on the CPU, so it does not compete with a voice model for the GPU.

## How Nova speaks today

- `app/voice.py` has `Voice.synthesize(text, emotion)`, which returns one line of speech as 24 kHz WAV bytes.
- It gets the audio from OpenAI's realtime service (`gpt-realtime-2.1-mini`, voice `marin`), steered by the `voice_style` text in `config.json` and one of seven mood directions (neutral, happy, smug, angry, sad, surprised, thinking).
- `app/server.py` exposes it at `POST /api/tts`, and the web page plays the WAV.

So the seam is narrow: anything that can turn a line of text plus a mood into WAV bytes can replace it. The current `voice_style` asks for a "light Japanese accent", which matters below.

## Candidates

Latency figures are from the cited sources and mostly not measured on a plain RTX 4060. "TTFA" is time to first audio.

### Top tier

| | GPT-SoVITS v2ProPlus | Qwen3-TTS | Chatterbox Turbo |
|---|---|---|---|
| Anime-girl sound | Strongest. Built by and for the anime voice community; copies the timbre and mood of the reference clip | Unproven but promising: a VoiceDesign model creates a voice from a text description | Unproven. Clones well, but tuned for natural adult speech |
| Cloning / tuning | Zero-shot from about 5 to 10 seconds; fine-tune on about 1 minute for a much closer match | Zero-shot from about 3 seconds; voice design from text | Zero-shot from about 5 to 10 seconds |
| English | Good, with a slight accent on some voices | Good; 10 languages | Very good; Turbo is English only |
| Japanese | Yes, strong | Yes | Not in Turbo (the multilingual version has it) |
| Speed | About 35x faster than real time on a 4060 Ti; TTFA 0.3 to 0.4 s reported | Measured on RTX 4060 Windows with the `faster-qwen3-tts` project: about 2x real time, TTFA 0.41 to 0.46 s (0.6B model) | Claims range from 0.075 to 0.47 s; fast one-step decoder |
| Streams | Yes, on v2 / v2Pro / v2ProPlus (not v3 or v4) | Yes | No official streaming API that I could confirm |
| VRAM | Sources conflict: about 4.5 GB in half precision by one table, 6 GB by another | 0.6B model is small; 1.7B is 4 to 6 GB | About 4 to 6 GB reported |
| License | MIT | Apache 2.0 | MIT; adds an inaudible watermark to every clip |
| Hooking into Nova | Easy: ships an HTTP server (`api_v2.py`) and a Windows all-in-one package | Moderate: Python library, needs a small wrapper and the speed-up project | Easy to moderate: `pip install chatterbox-tts`, a few lines of Python |

### Worth knowing about

| Model | Verdict | Why |
|---|---|---|
| **ZONOS3-Mini** (Zyphra, released about 9 Nov 2026) | Wild card, watch it | Apache 2.0, about 100M active parameters, claims real time on laptops, 43 languages, control over mood and delivery, tiny files (0.5 to 1.6 GB). Would fit the VRAM budget easily. But it is under two weeks old, I found no independent tests, and its demo page was reported broken |
| **Kokoro** | Best fallback | Apache 2.0, 82M parameters, runs on the CPU so it costs no VRAM, very fast and clean. But it has preset voices only, no cloning, and none of the presets is an anime voice. Blending voices changes the timbre a little, not enough |
| **CosyVoice 3** | Reasonable alternative | Apache 2.0, about 150 ms claimed, instruction-style emotion control. Around 8 GB VRAM reported, which is too tight here |
| **Fish Audio S2 Pro** | Does not fit | Among the best quality, and personal use is allowed (research licence, non-commercial). Needs 16 to 24 GB; a squeezed version still uses about 7.2 GB |
| **Orpheus** | Does not fit | Apache 2.0, expressive, but about 9 GB measured and slower than real time in one test |
| **Sesame CSM** | Skip | Light, but a 2026 listening study found it cuts off line endings |
| **F5-TTS** | Skip for live use | Good cloning; weights are non-commercial (fine personally), but it is not a streaming design |
| **IndexTTS-2** | Skip | Very fine emotion control, but heavier and slower, licence forbids commercial use |
| **XTTS-v2** | Superseded | Still works, about 200 ms first chunk, but older quality and a non-commercial licence from a company that closed |
| **StyleTTS2** | Superseded | Kokoro is its lighter descendant |
| **Style-Bert-VITS2** | Japanese only in practice | Excellent for Japanese anime voices; not a real option for English |
| **Piper** | Skip | Fast and tiny, but flat, no cloning |
| **VibeVoice Realtime, Pocket TTS** | Skip | The first is marked research only; the second has no emotion control |

## Why GPT-SoVITS first

- **It is the right kind of model for the job.** The others are general speech models that might manage a kawaii voice. This one exists because people wanted anime character voices.
- **Mood comes from the reference clip.** It copies the feeling of the clip it is given. Nova already has seven moods, so seven short reference clips (one per mood) gives her seven deliveries, with no prompt tricks.
- **The slight accent is on-brand.** Nova's own `voice_style` asks for a light Japanese accent.
- **The licence is the most permissive there is**, and stays fine if Nova ever goes on stream.

Where it loses: plain English naturalness is a notch below Chatterbox, and its memory use is the thing most likely to cause trouble on this PC (see risks).

**Use v2ProPlus, not v4.** The project's own notes say v2Pro beats v4 on quality at v2's speed, it is about twice as fast, and v3/v4 do not stream.

## Where the voice comes from

A cloning model needs a reference clip, and that is a real decision:

- **Cleanest:** generate the reference with Qwen3-TTS VoiceDesign from a written description (the existing `voice_style` text is nearly the prompt already). Run it once, offline, with other apps closed; it does not need to stay loaded. The result is an original voice that belongs to nobody.
- **Also fine:** a freely licensed character voice corpus. Check each one's terms.
- **Avoid:** cloning a real voice actor or an existing VTuber without permission. Also check OpenAI's and ElevenLabs' terms before using their output as a reference; I did not verify what they allow.

About one minute of clean audio in total is enough to fine-tune, and a fine-tune is what turns "similar" into "that is her".

## What wiring it into Nova would take

Roughly half a day, most of it setup and listening rather than code.

1. **Install GPT-SoVITS beside Nova, not inside it.** It needs its own Python environment with its own PyTorch, around 10 GB on disk. Put it under `%LOCALAPPDATA%\waifu\` like Nova's own environment, so OneDrive does not try to sync it.
2. **Make the voice.** Produce the reference clips (one per mood), test zero-shot, then fine-tune if it is not close enough.
3. **Start its server with Nova.** Add a line to `run.bat` that launches `api_v2.py` on a local port (9880 by default).
4. **Change `app/voice.py`.** Add a local path to `synthesize()` that posts the text, the language and the mood's reference clip to `http://127.0.0.1:9880/tts` and returns the WAV. About 50 to 80 lines. `tts_available` currently means "an OpenAI key exists" and would need to mean "a voice backend is reachable".
5. **Add settings to `config.json`:** which backend to use, the server address, and the reference clip for each mood.
6. **Keep OpenAI as a fallback** behind that backend setting, so one line of config switches back.
7. **Later, if wanted:** true chunk-by-chunk streaming to the browser. Nova already speaks one line at a time, so this is probably not needed at first; whole short lines should arrive in well under a second.

No change is needed to the avatar, the microphone path or Whisper.

## Risks

- **VRAM.** The main one. With about 3.3 GB free and published figures of 4.5 to 6 GB for GPT-SoVITS, it may not fit alongside everything currently open. First thing to measure after install. Fixes, in order: half precision, closing GPU-heavy apps, or falling back to option 2 or ZONOS3-Mini.
- **Sound is unverified.** See the caveat at the top.
- **Occasional glitches.** Cloning models of this type sometimes skip or repeat a word on very short or odd lines. Fine-tuning reduces it.
- **Python version.** Nova runs on Python 3.13; most of these models want 3.10 to 3.12. Another reason to keep the voice server in its own environment.

## If the first choice disappoints

- Not cute enough or too accented: try **Qwen3-TTS** end to end (design the voice with the 1.7B model, speak live with the 0.6B clone model).
- Does not fit in memory: try **ZONOS3-Mini**, once there are independent reports on it.
- Want something working in ten minutes while deciding: **Kokoro** on the CPU, accepting a non-anime voice.

## Sources

- [Best open-source self-hosted TTS models in 2026 (Pinggy)](https://pinggy.io/blog/best_open_source_self_hosted_text_to_speech_models/)
- [Best free and local TTS models in 2026 (OpenVox)](https://openvoxai.com/blog/best-free-local-tts-models-2026)
- [Best local AI voice models in 2026 (The AI Bench)](https://theaibench.ai/use-cases/voice/)
- [Best open-source TTS 2026 (FindSkill)](https://findskill.ai/blog/best-open-source-tts-2026/)
- [Local AI voice clone: 5 open models tested](https://localaimaster.com/blog/local-ai-voice-clone)
- [Best local TTS models in 2026 (ma-no)](https://www.ma-no.org/en/software/mastering-local-text-to-speech-models-the-best-choices-in-2026)
- [GPT-SoVITS repository](https://github.com/RVC-Boss/GPT-SoVITS) and [`api_v2.py`](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py)
- [GPT-SoVITS v2ProPlus speed thread (issue 2579)](https://github.com/RVC-Boss/GPT-SoVITS/issues/2579)
- [GPT-SoVITS version features wiki](https://github.com/RVC-Boss/GPT-SoVITS/wiki/GPT%E2%80%90SoVITS%E2%80%90features-(%E5%90%84%E7%89%88%E6%9C%AC%E7%89%B9%E6%80%A7))
- [GPT-SoVITS model versions (DeepWiki)](https://deepwiki.com/RVC-Boss/GPT-SoVITS/1.2-model-versions-and-evolution)
- [GPT-SoVITS VRAM guide (NexGPU)](https://nexgpu.net/en/models/gpt-sovits/)
- [faster-qwen3-tts (RTX 4060 benchmarks)](https://github.com/andimarafioti/faster-qwen3-tts)
- [Qwen3-TTS technical report](https://arxiv.org/pdf/2601.15621)
- [Qwen3-TTS local setup guide](https://localaimaster.com/blog/qwen3-tts-local-setup)
- [Qwen3-TTS-streaming fork](https://github.com/rekuenkdr/Qwen3-TTS-streaming)
- [Chatterbox repository](https://github.com/resemble-ai/chatterbox) and [Chatterbox Turbo model card](https://huggingface.co/ResembleAI/chatterbox-turbo/blob/main/README.md)
- [ZONOS3-Mini model card](https://huggingface.co/Zyphra/ZONOS3-Mini) and [Zyphra announcement](https://www.zyphra.com/our-work/zonos3-mini)
- [Fish Audio S2 Pro model card](https://huggingface.co/fishaudio/s2-pro) and [fish-speech repository](https://github.com/fishaudio/fish-speech)
- [CosyVoice vs IndexTTS vs VoxCPM licence comparison](https://www.francisokafor.com/tools/compare/cosyvoice-vs-indextts-vs-voxcpm)
- [Best local TTS models: 13 picks, every licence checked (Yaps)](https://www.yaps.ai/blog/best-local-tts-models)
- [VibeVoice Realtime model card](https://huggingface.co/microsoft/VibeVoice-Realtime-0.5B)
- [TTS model comparison (gprot42)](https://github.com/gprot42/speech-models)
- [Open-LLM-VTuber](https://github.com/Snowfork/Open-LLM-VTuber) and [kimjammer/Neuro](https://github.com/kimjammer/Neuro)
- [Kokoro FastAPI wrapper](https://github.com/opencoca/AI-Voice-Kokoro-FastAPI)
