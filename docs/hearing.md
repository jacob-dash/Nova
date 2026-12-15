# Hearing in busy places

Restart Nova and the Discord bridge after updating. On your next Discord call,
voice learning starts automatically if there is no saved voiceprint. No command
is needed: speak normally for about 20 seconds somewhere
quiet, with nobody else talking and nothing playing. Use several full sentences
and a little natural variation in your delivery. Enrollment stays on this PC;
only an embedding is saved, not the recording. `!forgetvoice` deletes it.

The bridge learns once and reuses the saved profile on later calls. It compares overlapping 1.5-second
windows as well as the whole turn, and drops mixed or uncertain turns before
transcription. Very short replies need a stronger match. Enrollment is split
into shorter samples and refused when those samples disagree strongly, keeping
an existing profile intact. Re-enroll if a previous profile was made in noise.

Settings live in `%LOCALAPPDATA%\waifu\discord.env`:

- `DISCORD_VOICE_MATCH=0.5`: similarity threshold, not a probability. Increase
  cautiously if other voices pass; lower cautiously if your voice is missed.
- `DISCORD_REQUIRE_VOICEPRINT=1`: hold speech until enrolled. Setting it to 0
  restores accepting all microphone speech before enrollment.
- `DISCORD_AUTO_ENROLL=1`: automatically begin learning on calls with no saved
  profile. If learning times out or fails, reconnect to retry automatically.
  `!enroll` remains available to replace an existing profile, and `!enroll cancel`
  stops learning for the current call.
- `DISCORD_VOICE_CHECK=0`: explicitly disables speaker checks.

The log explains when a turn is rejected. `node discord/bridge.mjs --voicetest
file.wav ...` checks recordings without signing into Discord (requires an
existing profile). Avoid its `enroll` argument unless replacing your profile.

## Wake word

By default everything the desktop microphone recognises is a message to her. With

```json
"wake_word": {"on": true, "words": ["nova", "noah"], "follow_up_seconds": 45}
```

in `config.json`, speech reaches her only when it says her name as a word of its own
(list the ways the recogniser mishears it under `words`), or when it comes within
`follow_up_seconds` of the end of her last reply, so a conversation goes on without the
name in every sentence. A spoken yes or no to an approval card still counts. Typed
messages and Discord are never gated. It works on the recognised words (`app/wake.py`),
so it adds no always-listening model; every utterance is still transcribed, then dropped.

Nova also receives a transient pitch-movement observation for accepted bridge
turns and desktop microphone turns. It is a limited acoustic cue, not a trained
emotion/sarcasm detector. Silence and uncertain pitch produce no observation.
The observation is not appended to saved user transcripts. Whisper uses a wider
decoding beam and independent utterances on both CPU and GPU paths.

This is speaker verification, not source separation. Simultaneous voices may
still contaminate a passing window, and uncertain speech may be dropped. A
close headset microphone helps. Desktop input gains delivery cues but does not
use the Discord owner's voiceprint. Real-world accuracy needs testing with your
voice and representative crowd recordings; synthetic tests do not establish it.

Speaker extraction uses the existing [sherpa-onnx speaker identification model](https://k2-fsa.github.io/sherpa/onnx/speaker-identification/index.html).

## The browser asks for the microphone every time

With the Mic box ticked, her page asks the browser for the microphone each time it
loads and each time the mic is switched on. Whether you then see a question is the
browser's choice, kept per site address: a page cannot answer it for you or skip it.
Once the browser keeps the permission, the mic comes on by itself. The page tells you
once (a note at the top) when it sees that the browser gave the microphone for this
visit only. Set it for each address you use (the public one and the local one count
separately):

- **iPhone or iPad, Safari:** open the page, tap the page menu at the left of the
  address bar, then Website Settings, Microphone, Allow. Safari's default is Ask,
  which asks on every load. For every site at once: Settings, Apps, Safari,
  Microphone, Allow.
- **iPhone, added to the Home Screen:** the Home Screen copy keeps its own
  permissions. Set Safari's Microphone to Allow as above (the all-sites setting),
  remove the icon and add it again. Some iOS versions still ask once per launch
  of a Home Screen app; opening the page in Safari avoids that.
- **Android, Chrome:** in the question pick "While visiting the site", not "Only
  this time". Later: the icon at the left of the address bar, Permissions,
  Microphone, Allow.
- **Chrome or Edge on a PC:** pick "Allow while visiting the site" ("Allow on every
  visit"), not "Allow this time". Later: the icon at the left of the address bar,
  Site settings, Microphone, Allow.
- **Firefox:** tick "Remember this decision" before Allow. Later: the padlock,
  clear the temporary permission, reload and allow with the box ticked.

A private window never keeps the permission. The Market Wall's own window allows
the microphone by itself and needs none of this.
