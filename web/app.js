'use strict';
const $ = (id) => document.getElementById(id);
const input = $('input');

let status = { name: 'Companion', emotions: ['neutral'], tts: false, stt: false };
let ws = null;
let busy = false;          // she is generating or running tools
let staleDone = 0;         // 'done' events still to come for replies that were talked over
let streaming = false;     // a reply is arriving right now
let raw = '';              // its raw text, emotion tags included
let spokenUpTo = 0;        // how much of the clean text has been queued for speech
let soundRe = /(?!)/g;       // the tags her voice acts out: [laugh], [sigh]... (status.sounds)
const isSound = (tag) => !!status.sounds?.includes(tag);
let tagRe = /\[(neutral)\]\s*/gi;
let gesturesDone = 0;       // gesture tags already acted out in the current reply
const toolCards = new Map();
const toolCalls = new Map();       // id -> { name, via } of each tool with a card
let toolLevels = new Map();        // tool name -> 'safe' | 'ask' | 'always' | 'varies', once /api/tools has answered

// ------------------------------------------------------------- avatar ----
// The body lives in avatar.js; here we only tell it what is going on.
let mouthOpen = 0;                 // 0..1, driven by audio level
let lastTyped = 0;                 // when the user last typed, for "watching you type"
let calmTimer = null;
const approvals = new Map();       // tool cards waiting for Allow / Deny, oldest first: id -> { answer(allow), click }
const setEmotion = (e) => Avatar.setEmotion(e);

function setState(text) { $('state').textContent = text; tellWall(); }

// Inside the Market Wall's window she is usually behind the stocks, so the wall is told what she is doing
// (at every change, and every two seconds from init) and shows it in words beside its Nova button.
function tellWall() {
  if (window.parent === window) return;
  window.parent.postMessage({
    nova: 'status', link: ws?.readyState === WebSocket.OPEN, mic: !!mic, stt: !!status.stt,
    waiting: audioCtx?.state === 'suspended', hearing, transcribing: !!transcribing, speaking: !!speaking,
    busy, working: toolCards.size > 0, asking: approvals.size > 0, queued: queued > 0,
  }, '*');
}

// The wall passes this on to the Stream Deck and the left strip. Said at the click, before the microphone is
// open (that takes up to a second), so they change with the button; GET /api/mic puts them right if it fails.
function tellMic(on) {
  if (window.parent !== window) window.parent.postMessage({ nova: 'mic', on }, '*');
}

Avatar.activity = () => {
  if (hearing) return 'listening';
  if (approvals.size) return 'asking';
  if (toolCards.size) return 'working';
  if (speaking) return 'speaking';
  if (busy && !reacting) return 'thinking';     // after a pat she stays with you instead of gazing off
  if (performance.now() - lastTyped < 1500) return 'watching';
  return ['idle', 'drowsy', 'sleeping'][restLevel()];
};

// -------------------------------------------------------------- sleep ----
// Leave her alone and she gets drowsy, then falls asleep; moving the mouse,
// typing, clicking or speaking wakes her. Only your activity counts, not hers.
const DROWSY_FOR_MS = 45000;       // how long she nods off before going under
let sleepAfterMs = 0;              // quiet time before she gets drowsy; 0 = never (set from config)
let lastActive = performance.now();
let shownRest = 0;

function restLevel() {             // 0 awake, 1 drowsy, 2 asleep
  if (!sleepAfterMs) return 0;
  const quiet = performance.now() - lastActive;
  return quiet < sleepAfterMs ? 0 : quiet < sleepAfterMs + DROWSY_FOR_MS ? 1 : 2;
}

function stir() {
  lastActive = performance.now();
  if (shownRest) refreshState();
}

// -------------------------------------------------------------- voice ----
let audioCtx = null, analyser = null, levels = null;
let speechGen = 0, speechChain = Promise.resolve();
let speaking = 0;

function ensureAudio() {
  if (!audioCtx) {
    audioCtx = new AudioContext();
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 512;
    levels = new Uint8Array(analyser.fftSize);
    // Her volume comes after the analyser, so her mouth moves the same however
    // quietly she is played.
    voiceGain = audioCtx.createGain();
    analyser.connect(voiceGain);
    voiceGain.connect(audioCtx.destination);
    applyVolume();
  }
  if (audioCtx.state === 'suspended') audioCtx.resume();
}

// The voice volume slider under the gear. It only scales what this page plays:
// not the PC's volume, and not the Discord bridge, which fetches her speech
// from the server itself. Kept on the server as well as in the browser, since
// the Market Wall window forgets its storage at every start.
let voiceGain = null;

function applyVolume() {
  const percent = Number($('opt-volume').value);
  $('opt-volume-value').textContent = `${percent}%`;
  // Squared, so the slider sounds even: halfway is about half as loud.
  if (voiceGain) voiceGain.gain.setTargetAtTime((percent / 100) ** 2, audioCtx.currentTime, 0.02);
}

async function setUpVolume() {
  const slider = $('opt-volume');
  const valid = (v) => Number.isInteger(v) && v >= 0 && v <= 100;
  const local = localStorage.getItem('opt-volume');
  if (local !== null && valid(Number(local))) slider.value = local;
  applyVolume();
  slider.addEventListener('input', applyVolume);
  slider.addEventListener('change', () => {
    localStorage.setItem('opt-volume', slider.value);
    fetch('/api/ui', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ voice_volume: Number(slider.value) }),
    }).catch(() => {});
  });
  try {
    const kept = await (await fetch('/api/ui', { cache: 'no-store' })).json();
    if (valid(kept.voice_volume)) { slider.value = kept.voice_volume; applyVolume(); }
  } catch { /* an older server: the browser's own memory will do */ }
}

// Which body she wears here. Only the ones in the list, and only on this browser; '' is config.json's avatar_model.
function setUpBody() {
  const pick = $('opt-body');
  try { pick.value = localStorage.getItem('opt-body') || ''; } catch { /* no storage: the default */ }
  if (pick.selectedIndex < 0) pick.value = '';
  pick.addEventListener('change', () => {
    try { localStorage.setItem('opt-body', pick.value); } catch { return; }
    location.reload();
  });
}

// "Silent replies" and its choice, kept like the volume: in the browser and on
// the server, for the Market Wall window. Off by default, so she speaks.
async function setUpSilent() {
  const box = $('opt-silent'), pick = $('opt-silent-mode');
  const modes = ['popup', 'off'];
  const apply = (on, mode) => {
    if (typeof on === 'boolean') box.checked = on;
    if (modes.includes(mode)) pick.value = mode;
    pick.disabled = !box.checked;
  };
  try { apply(localStorage.getItem('opt-silent') === '1', localStorage.getItem('opt-silent-mode')); }
  catch { apply(false, 'popup'); }
  const changed = () => {
    pick.disabled = !box.checked;
    try {
      localStorage.setItem('opt-silent', box.checked ? '1' : '0');
      localStorage.setItem('opt-silent-mode', pick.value);
    } catch { /* the server keeps it too */ }
    fetch('/api/ui', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ silent_replies: box.checked, silent_mode: pick.value }),
    }).catch(() => {});
    if (silent()) stopSpeaking();
    showCaption('');
  };
  box.addEventListener('change', changed);
  pick.addEventListener('change', changed);
  try {
    const kept = await (await fetch('/api/ui', { cache: 'no-store' })).json();
    apply(kept.silent_replies, kept.silent_mode);
  } catch { /* an older server: the browser's own memory will do */ }
}

function animate() {
  let target = 0;
  if (analyser && speaking) {
    analyser.getByteTimeDomainData(levels);
    let sum = 0;
    for (const v of levels) sum += (v - 128) * (v - 128);
    target = Math.min(1, Math.sqrt(sum / levels.length) / 28);
  }
  mouthOpen += (target - mouthOpen) * 0.45;
  Avatar.mouth = mouthOpen;
  requestAnimationFrame(animate);
}

const SENTENCE_GAP = 0.09;         // seconds of breath between clips
let currentEmotion = 'neutral';    // sent with each line so her voice acts the mood
let playing = new Set();           // audio sources scheduled or sounding
let nextStart = 0;                 // audio-clock time the queued speech ends
let queued = 0;                    // clips requested but not finished
let lastVoiceProblem = null;       // so a failing voice is reported once, not per sentence

let lastFallback = null;           // likewise for the main voice handing over to the backup

// One line of speech as { next(), cancel() }: next() resolves to the line's
// next piece of audio, or null once there is no more.
async function fetchSpeech(text, emotion) {
  try {
    const r = await fetch('/api/tts', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, emotion }),
    });
    if (r.status === 204) return null;
    if (!r.ok) throw new Error((await r.json()).error);
    lastVoiceProblem = null;
    const fallback = r.headers.get('X-Voice-Fallback');
    if (fallback && fallback !== lastFallback) addNote(`${fallback}, so she is using her local voice.`);
    lastFallback = fallback;
    if (r.headers.get('Content-Type').startsWith('audio/pcm')) {
      return pcmStream(r.body.getReader(), Number(r.headers.get('X-Sample-Rate')));
    }
    let whole = await audioCtx.decodeAudioData(await r.arrayBuffer());
    return { next: async () => { const b = whole; whole = null; return b; }, cancel() {} };
  } catch (e) {
    // No stand-in voice: she stays silent for this line and says why, once.
    if (e.message !== lastVoiceProblem) addNote(`Voice unavailable: ${e.message}`);
    lastVoiceProblem = e.message;
    return null;
  }
}

// Raw 16-bit mono PCM arriving over the network, cut into pieces that can be
// played while the rest of the line is still being generated. The first piece
// is short so she starts quickly; later ones are longer.
function pcmStream(reader, rate) {
  const ready = [];
  let held = new Uint8Array(0), ended = false, wake = null, pieces = 0;
  const emit = (final) => {
    const need = (pieces ? 0.5 : 0.15) * rate * 2;
    const bytes = held.length - (held.length % 2);
    if (!bytes || (!final && bytes < need)) return;
    const view = new DataView(held.buffer, held.byteOffset, bytes);
    const buffer = audioCtx.createBuffer(1, bytes / 2, rate);
    const samples = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
    held = held.slice(bytes);
    pieces++;
    ready.push(buffer);
  };
  (async () => {
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        const joined = new Uint8Array(held.length + value.length);
        joined.set(held);
        joined.set(value, held.length);
        held = joined;
        emit(false);
        wake?.();
      }
    } catch { /* connection dropped or cancelled: play what arrived */ }
    emit(true);
    ended = true;
    wake?.();
  })();
  return {
    async next() {
      while (!ready.length && !ended) await new Promise((r) => { wake = r; });
      return ready.shift() || null;
    },
    cancel() { reader.cancel().catch(() => {}); },
  };
}

// Clips are placed back to back on the audio clock, so sentences flow into
// each other instead of waiting for the previous one to report it has ended.
function scheduleClip(buffer, gap, onEnded) {
  const src = audioCtx.createBufferSource();
  src.buffer = buffer;
  src.connect(analyser);
  const start = Math.max(audioCtx.currentTime + 0.02, nextStart + gap);
  nextStart = start + buffer.duration;
  playing.add(src);
  speaking++;
  src.onended = () => { playing.delete(src); speaking--; onEnded(); refreshState(); };
  src.start(start);
  refreshState();
}

// "Silent replies" under the gear: no voice, and either each reply in a note in
// the top centre of the main screen ('popup') or just her caption here ('off').
// A message that asks her to talk or answer out loud (voice-ask.js) is answered
// with her voice even so: that one reply only. One entry per message sent, in
// order, taken off at that reply's 'done' (a talked-over or queued one included).
let voiceAsks = [];
const silent = () => $('opt-silent').checked && !voiceAsks[0];
const poppingUp = () => silent() && $('opt-silent-mode').value === 'popup';
const voiced = () => status.tts && $('opt-voice').checked && !silent();

function say(text) {
  // Her body laughs when her voice does: each sound in the line is acted out about where it falls.
  const sounds = [...text.matchAll(soundRe)].map((m) => ({ name: m[1].toLowerCase(), after: m.index / 15 }));
  const act = (inSeconds) => {
    const gen = speechGen;
    for (const s of sounds) setTimeout(() => { if (gen === speechGen) Avatar.gesture(s.name); }, (inSeconds + s.after) * 1000);
  };
  // Any letter or digit in any script: \w alone is ASCII only, and dropped
  // every line written wholly in Japanese, Korean, Russian and so on.
  if (!voiced() || !/[\p{L}\p{N}]/u.test(text)) return act(0);
  ensureAudio();
  const gen = speechGen;
  queued++;
  const pending = fetchSpeech(text, currentEmotion);   // synthesize ahead while earlier lines play
  speechChain = speechChain.then(async () => {
    const clip = await pending;
    // The line stops counting as queued once all its audio has arrived and
    // played. If she was interrupted, stopSpeaking already reset the counters.
    let sounding = 0, complete = false;
    const settle = () => {
      if (complete && !sounding && gen === speechGen) { queued--; refreshState(); }
    };
    for (let piece, first = true; clip && (piece = await clip.next()); first = false) {
      if (first && !speaking) await yourTurnOver(gen);   // never start a line over you
      if (gen !== speechGen) return clip.cancel();
      sounding++;
      scheduleClip(piece, first ? SENTENCE_GAP : 0, () => { sounding--; settle(); });
      if (first) act(Math.max(0, nextStart - piece.duration - audioCtx.currentTime));
    }
    if (!clip && gen === speechGen) act(0);          // no voice for this line: she still acts it
    complete = true;
    settle();
  });
}

// You paused, she took it for the end and has her answer ready, but you were
// only drawing breath and are talking again. Starting now would be talking
// over you, and then being cut off a second later when your words arrive. So a
// line that has not begun to sound waits while you are mid-sentence, or while
// what you just said is still being worked out: if it was more for her, that
// message replaces this reply before a word of it is heard; if it was only a
// noise, she says the line a moment late. Never longer than HOLD_MAX_MS.
const HOLD_MAX_MS = 6000;
async function yourTurnOver(gen) {
  const until = performance.now() + HOLD_MAX_MS;
  while ((hearing || transcribing) && gen === speechGen && performance.now() < until) {
    await new Promise((r) => setTimeout(r, 40));
  }
}

function stopSpeaking() {
  speechGen++;
  for (const src of playing) { src.onended = null; try { src.stop(); } catch { /* not started */ } }
  speaking -= playing.size;
  playing = new Set();
  queued = 0;
  nextStart = 0;
}

// Queue speech as her words stream in. The first sentence goes out right away
// so she starts talking quickly; while she is already talking, later sentences
// are sent in longer runs, which keeps her intonation flowing across them.
function speakStreamed(clean, flush) {
  const rest = clean.slice(spokenUpTo);
  // Japanese and Chinese sentences end in 。！？ with no space after them.
  const re = /[.!?…]+["')\]]*(?=\s)|[。！？]+[」』）]*|\n+/g;
  let last = 0, m;
  while ((m = re.exec(rest))) last = m.index + m[0].length;
  const cut = flush ? rest.length : last;
  if (cut > 0 && (flush || queued === 0 || cut >= 110)) {
    say(rest.slice(0, cut).trim());
    spokenUpTo += cut;
  }
}

// ---------------------------------------------------------------- mic ----
// Hands-free listening. With the mic on, the page watches the microphone level,
// notices when you start and stop talking, and sends each thing you say.
const VOICE_START_MS = 80;         // this much continuous sound counts as speech
const VOICE_CUT_IN_MS = 240;       // and this much to cut her off mid-sentence: a click or a cough must not
const VOICE_END_MS = 750;          // this much quiet ends what you were saying
const VOICE_GUESS_MS = 450;        // recognition starts this early; thrown away if you carry on
const VOICE_MIN_MS = 350;          // shorter blips are ignored
const VOICE_MAX_MS = 30000;
const PRE_ROLL_MS = 400;           // kept from before speech was noticed, so words aren't clipped
const ECHO_TAIL_MS = 400;          // after she stops talking, wait for the room to go quiet
// Things speech recognition invents out of silence or noise; ignored on short clips.
const PHANTOMS = new Set(['you', 'thank you', 'thanks', 'thanks for watching', 'bye', 'okay', 'so', 'the']);

let mic = null;                    // { stream, source, tap } while the mic is on
let micShared = false;             // some page of hers on this PC is listening (the server says, 'mic_shared')
let wallShown = true;              // inside the Market Wall: whether she is the one showing
let hearing = false;               // you are mid-sentence right now
let transcribing = 0;
let blocks = [], preRoll = [], pending = [];
let loudMs = 0, quietMs = 0, heardMs = 0, noiseFloor = 0.004, lastHerVoice = 0;
let sounded = false;               // the reply being spoken has begun to sound
let fastHearing = false;           // the server recognises speech on the graphics card: quick enough to guess early
let guess = null;                  // what you said so far, being recognised before the pause is up
let transcribeChain = Promise.resolve();

async function micOn() {
  if (mic) return;
  ensureAudio();
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch {
    $('opt-mic').checked = false;
    localStorage.setItem('opt-mic', '0');
    return addNote('Microphone access was blocked. Allow it for this site (address bar or site settings) and switch the mic on again.');
  }
  let source = null, tap = null;
  try {
    await audioCtx.audioWorklet.addModule('mic-worklet.js');
    // Starting takes a moment; it may have been switched off again meanwhile.
    if (mic || !$('opt-mic').checked) return stream.getTracks().forEach((t) => t.stop());
    source = audioCtx.createMediaStreamSource(stream);
    tap = new AudioWorkletNode(audioCtx, 'mic-tap');
    tap.port.onmessage = (e) => onMicSamples(e.data);
    source.connect(tap);           // not connected to the speakers, so you don't hear yourself
  } catch (e) {
    // The microphone is already open: let go of it, or Windows shows it in use while the switch says off.
    stream.getTracks().forEach((t) => t.stop());
    try { source?.disconnect(); } catch { /* never connected */ }
    // The audio it could not be set up in is closed too and made again at the next use (ensureAudio),
    // unless her voice is sounding through it right now.
    if (!speaking && !queued) {
      audioCtx.close().catch(() => {});
      audioCtx = analyser = levels = voiceGain = null;
    }
    $('opt-mic').checked = false;
    localStorage.setItem('opt-mic', '0');
    return addNote(`The microphone could not be started (${e.message}). Switch the mic on again to retry.`);
  }
  mic = { stream, source, tap };
  micGrantCheck();
  warmHearing();
  resetHearing();
  refreshState();
}

// Will the browser ask for the microphone again next time? The page asks for it at every load and every
// switch-on, which is silent once the browser keeps the grant ('granted'). A grant for this visit only (Safari's
// default, "Allow this time" in Chrome, Firefox without "Remember this decision") still reads 'prompt' with
// the mic open, and then every load asks again. No page can skip that question: it is the browser's setting
// for this address. So it is said once, with where the setting is (docs/hearing.md has it per browser).
async function micGrantCheck() {
  let state;
  try { state = (await navigator.permissions.query({ name: 'microphone' })).state; } catch { return; }   // it cannot say
  if (state === 'granted' || localStorage.getItem('mic-ask-told')) return;
  localStorage.setItem('mic-ask-told', '1');
  addNote('This browser will ask for the microphone again next time. To stop that, set the microphone to Allow for '
    + 'this site in the browser\'s site settings (iPhone: page menu, Website Settings, Microphone, Allow).', 'notice', 20000);
}

// Speech recognition is unloaded while nobody talks, to give its memory back.
// Asking for it the moment speech is likely (mic switched on, first sound of a
// sentence) loads it while you are still talking, so the answer is not held up.
function warmHearing() {
  fetch('/api/stt/ready', { method: 'POST' }).then((r) => r.json())
    .then((now) => { fastHearing = !!now.fast; }).catch(() => {});
}

function micOff() {
  if (!mic) return;
  mic.source.disconnect();
  mic.tap.port.onmessage = null;
  mic.tap.port.postMessage('stop');  // or its processor keeps running after every switch-off
  mic.stream.getTracks().forEach((t) => t.stop());
  mic = null;
  resetHearing();
  refreshState();
}

// The mic is a switch: on means she listens until you turn it off. The Mic box
// under the gear holds what you asked for, since switching on takes a moment.
// The promise it gives never rejects: whatever went wrong is put up as a note here, for every caller
// (the button, the box, the mic key, the start of the page).
function setMic(on, quiet = false) {   // quiet: another page of hers took the listening over, so she still listens
  if (!quiet) tellMic(on);
  $('opt-mic').checked = on;
  localStorage.setItem('opt-mic', on ? '1' : '0');
  return new Promise((done) => done(on ? micOn() : micOff()))
    .then(() => { if (on && !mic) tellMic(false); })   // blocked, or switched off again meanwhile
    .catch((e) => { addNote(`The microphone could not be switched ${on ? 'on' : 'off'}: ${e.message}`); });
}

// The mic key ("listen_hotkey", from any window: plugins/hotkeys.py) flips the switch.
// You may be looking elsewhere, so the new state is also put up as a note.
let micNote = null;
async function toggleMic(on = !$('opt-mic').checked) {
  if (!status.stt) return;
  stir();
  await setMic(on);
  if (on && !mic) return;            // blocked: micOn has said why
  micNote?.remove();
  micNote = addNote(on ? 'Mic on: listening' : 'Mic off: not listening', on ? 'notice mic-on' : 'notice mic-off', 2500);
  if (on && audioCtx.state === 'suspended') setState('click anywhere to start listening');
}

function resetHearing() {
  hearing = false;
  blocks = []; preRoll = []; pending = [];
  loudMs = quietMs = heardMs = 0;
  guess = null;
}

// Samples arrive in tiny frames; group them into 20 ms blocks and judge each.
function onMicSamples(frame) {
  pending.push(frame);
  const blockSize = Math.round(audioCtx.sampleRate * 0.02);
  let have = pending.reduce((n, f) => n + f.length, 0);
  while (have >= blockSize) {
    const block = new Float32Array(blockSize);
    let filled = 0;
    while (filled < blockSize) {
      const head = pending[0], take = Math.min(head.length, blockSize - filled);
      block.set(head.subarray(0, take), filled);
      filled += take;
      if (take === head.length) pending.shift(); else pending[0] = head.subarray(take);
    }
    have -= blockSize;
    onMicBlock(block, 20);
  }
}

function onMicBlock(block, ms) {
  // Her own voice coming out of the speakers must not count as you talking.
  // A reply that is on its way but has not made a sound yet is not her voice:
  // until it does you can still be heard carrying on (see yourTurnOver).
  const interruptible = $('opt-interrupt').checked;
  if (speaking > 0) sounded = true; else if (!queued) sounded = false;
  if (speaking > 0 || (queued > 0 && sounded)) lastHerVoice = performance.now();
  const herVoice = performance.now() - lastHerVoice < ECHO_TAIL_MS;
  if (herVoice && !interruptible) return resetHearing();

  let sum = 0;
  for (const v of block) sum += v * v;
  const level = Math.sqrt(sum / block.length);
  // While she is talking, only a clearly louder voice may cut in.
  const threshold = Math.max(0.012, noiseFloor * 3.5) * (herVoice ? 3 : 1);
  const loud = level > threshold;

  if (!hearing) {
    if (!loud) noiseFloor += (level - noiseFloor) * 0.05;   // learn the room's background level
    preRoll.push(block);
    if (preRoll.length > PRE_ROLL_MS / ms) preRoll.shift();
    loudMs = loud ? loudMs + ms : 0;
    if (loudMs >= (herVoice ? VOICE_CUT_IN_MS : VOICE_START_MS)) {
      hearing = true;
      warmHearing();
      stir();
      blocks = preRoll; preRoll = [];
      quietMs = 0; heardMs = loudMs;
      // Cutting her off mid-sentence ends her reply. Otherwise nothing of
      // hers is sounding, and a line she has ready waits (see yourTurnOver)
      // rather than being thrown away over what may be only a noise.
      // The server is told it was your voice: that ends talk, but not work she has under way
      // (a tool that runs, a report): what you say now is answered after it (server.py hear).
      if (herVoice) stopEverything(true);
      refreshState();
    }
    return;
  }

  blocks.push(block);
  if (loud) { heardMs += ms; quietMs = 0; guess = null; } else quietMs += ms;
  // Recognition is begun a little before the pause is up, so the words are
  // ready sooner. Only when the server does it quickly (on the graphics card):
  // on the CPU a guess that is thrown away would hold up the real one.
  if (!guess && fastHearing && quietMs >= VOICE_GUESS_MS && heardMs >= VOICE_MIN_MS) guess = recognise(blocks);
  if (quietMs >= VOICE_END_MS || blocks.length * ms >= VOICE_MAX_MS) {
    const said = blocks, spokeFor = heardMs, early = guess;
    resetHearing();
    if (spokeFor >= VOICE_MIN_MS) transcribe(said, spokeFor, early);
    refreshState();
  }
}

// Microphone blocks -> 16 kHz mono WAV, which is all speech recognition needs.
function toWav(parts) {
  const from = audioCtx.sampleRate, to = 16000;
  const total = parts.reduce((n, p) => n + p.length, 0);
  const all = new Float32Array(total);
  let at = 0;
  for (const p of parts) { all.set(p, at); at += p.length; }
  const length = Math.floor(total * to / from);
  const view = new DataView(new ArrayBuffer(44 + length * 2));
  const text = (offset, str) => { for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i)); };
  text(0, 'RIFF'); view.setUint32(4, 36 + length * 2, true); text(8, 'WAVEfmt ');
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, to, true); view.setUint32(28, to * 2, true); view.setUint16(32, 2, true);
  view.setUint16(34, 16, true); text(36, 'data'); view.setUint32(40, length * 2, true);
  for (let i = 0; i < length; i++) {
    const pos = i * from / to, j = Math.floor(pos), frac = pos - j;
    const v = all[j] + ((all[j + 1] ?? all[j]) - all[j]) * frac;
    view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, v)) * 0x7fff, true);
  }
  return new Blob([view], { type: 'audio/wav' });
}

// When she is waiting for your OK on a task, a spoken yes or no answers it. Only a short answer
// counts: all of what was heard must be one of these phrases, with at most a "please", a "thanks" or
// her name after it ("yes please", "go ahead Nova"). "Okay, what is that?", "yesterday" and
// "nothing yet" are talk, not answers.
const SPOKEN_YES = ['yes', 'yeah', 'yep', 'yup', 'sure', 'ok', 'okay', 'allow', 'allow it', 'approve', 'approved',
  'go ahead', 'go for it', 'do it'];
const SPOKEN_NO = ['no', 'nope', 'nah', 'deny', 'deny it', 'denied', 'dont', "don't", 'do not', 'stop', 'cancel'];
const SPOKEN_MOST = 4;             // words; anything longer is a sentence

/** true for a spoken yes, false for a spoken no, null for anything else.
 *  words: what was heard, in lower case with the punctuation taken out. */
function spokenAnswer(words) {
  const said = words.split(' ').filter(Boolean);
  if (!said.length || said.length > SPOKEN_MOST) return null;
  const extras = ['please', 'thanks', String(status.name || '').toLowerCase()];
  while (said.length > 1 && extras.includes(said.at(-1))) said.pop();
  const phrase = said.join(' ');
  return SPOKEN_YES.includes(phrase) ? true : SPOKEN_NO.includes(phrase) ? false : null;
}

// It answers the newest request only, never all that are waiting. A no may turn down any card. A yes
// allows only an ordinary one: a card that needs a click (see askApproval) says so and stays.
// True when the words were an answer, so they are not also sent to her as a message.
function answerApprovalByVoice(words) {
  const allow = spokenAnswer(words);
  const newest = [...approvals.keys()].at(-1);
  if (allow === null || newest === undefined) return false;
  const asked = approvals.get(newest);
  if (!allow || !asked.click) asked.answer(allow);
  else toolCards.get(newest).querySelector('.title span').textContent = '— click Allow for this one';
  return true;
}

// What was said in these microphone blocks, as the server's answer:
// { text, delivery }. Rejects with the reason when it could not be recognised.
// The server gives up on a clip after its own limit (stt_timeout_seconds, 20 s); this is the
// backstop for a server that does not answer at all, so the page is never stuck on it.
const RECOGNISE_MOST_MS = 30000;
function recognise(parts) {
  const answer = (async () => {
    let r;
    try {
      r = await fetch('/api/stt', { method: 'POST', body: toWav(parts), signal: typeof AbortSignal === 'function' ? AbortSignal.timeout(RECOGNISE_MOST_MS) : undefined });
    } catch (e) {
      throw new Error(e.name === 'TimeoutError' ? 'speech recognition did not answer' : e.message);
    }
    const data = await r.json();
    if (!r.ok) throw new Error(data.error);
    return data;
  })();
  answer.catch(() => {});            // a guess that is thrown away may fail unheard
  return answer;
}

function transcribe(parts, spokeFor, early = null) {
  const heard = early || recognise(parts);
  transcribing++;
  refreshState();
  transcribeChain = transcribeChain.then(async () => {
    try {
      const data = await heard;
      const words = data.text.toLowerCase().replace(/[^a-z' ]/g, '').trim();
      const phantom = spokeFor < 1200 && PHANTOMS.has(words);
      // A short "okay" may be recognition making words out of a noise: that never answers a request.
      if (approvals.size && !phantom && answerApprovalByVoice(words)) { /* that was a yes or no to her request */ }
      // ignored: the wake word is on and this was not said to her (app/wake.py)
      else if (words && !phantom && !data.ignored) sendUser(data.text, false, data.delivery);
    } catch (e) {
      addNote(`Couldn't make out what you said: ${e.message}`);
    }
    transcribing--;
    refreshState();
  });
}

// --------------------------------------------------------------- chat ----
// Nothing of the conversation is written on screen: she speaks, and tasks and
// problems appear as short-lived cards. Only when she has no voice (switched
// off, or no key) does her current line show as a caption, so she is never mute.
// Silent replies shown as a pop-up on the main screen need no caption as well.
function showCaption(text) {
  const caption = $('caption');
  if (!text || voiced() || poppingUp()) return caption.replaceChildren();
  const line = caption.firstChild || caption.appendChild(Object.assign(document.createElement('div'), { className: 'line' }));
  line.textContent = text;
}

function dismiss(el, afterMs) {
  setTimeout(() => {
    el.classList.add('leaving');
    setTimeout(() => el.remove(), 600);
  }, afterMs);
}

function addNote(text, kind = 'error', forMs = 10000) {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = text;
  $('toasts').append(el);
  dismiss(el, forMs);
  return el;
}

// Strip emotion tags (and a half-arrived one at the end) and report the latest.
// Also hides a tool call the model printed as JSON; the server still runs it.
function parse(text) {
  let found = null;
  const gestures = [];
  for (const m of text.matchAll(tagRe)) {
    const tag = m[1].toLowerCase();
    if (status.emotions.includes(tag)) found = tag;
    else if (!isSound(tag)) gestures.push(tag);      // sounds are acted as they are heard (say)
  }
  const strip = (keep) => text.replace(/\s*(```(json)?\s*)?\{\s*"name"[\s\S]*$/, '')
    .replace(tagRe, (all, tag) => (keep && isSound(tag) ? all : '')).replace(/\[\w*$/, '').trimStart();
  // clean is for reading; spoken keeps [laugh] and the like, for her voice.
  return { clean: strip(false), spoken: strip(true), emotion: found, gestures };
}

function describeCall(name, args) {
  if (name === 'run_powershell') return args.command;
  if (name === 'write_file') return `${args.path}\n\n${args.content}`;
  return Object.values(args).join('\n');
}

function toolCard(id, name, args) {
  const el = document.createElement('div');
  el.className = 'tool';
  const title = document.createElement('div');
  title.className = 'title';
  title.innerHTML = '<b></b> <span></span>';
  title.firstChild.textContent = name.replace(/_/g, ' ');
  const pre = document.createElement('pre');
  pre.textContent = describeCall(name, args);
  el.append(title, pre);
  $('toasts').append(el);
  toolCards.set(id, el);
  return el;
}

function askApproval(id, reason, canRemember) {
  const el = toolCards.get(id);
  if (!el) return;
  el.querySelector('.title span').textContent = '— wants your OK';
  if (reason) {   // this particular action was flagged as risky: say why
    const why = Object.assign(document.createElement('div'), { className: 'why', textContent: `Risky: ${reason}` });
    el.querySelector('.title').after(why);
  }
  const row = document.createElement('div');
  row.className = 'ask';
  const answer = (allow, always = false) => {
    row.remove();
    approvals.delete(id);
    el.querySelector('.title span').textContent = allow ? '— running…' : '';
    ws.send(JSON.stringify({ type: 'approval', id, allow, always }));
  };
  // Which requests a spoken yes may not allow (answerApprovalByVoice): an action flagged as risky,
  // a tool that asks every time (or a family, whose member may be one), a call made for a
  // conversation held elsewhere, and anything asked while auto-approve is on, since she then asks
  // only for those. The tool's level is what /api/tools said; unknown, the rest decides.
  const call = toolCalls.get(id) || {};
  const click = !!reason || !!call.via || $('opt-auto').checked || ['always', 'varies'].includes(toolLevels.get(call.name));
  approvals.set(id, { answer, click });
  const allow = Object.assign(document.createElement('button'), { className: 'allow', textContent: 'Allow', type: 'button' });
  const deny = Object.assign(document.createElement('button'), { className: 'deny', textContent: 'Deny', type: 'button' });
  allow.onclick = () => answer(true);
  deny.onclick = () => answer(false);
  row.append(allow, deny);
  if (canRemember) {   // this exact call, without a card from now on (app/approvals.py)
    const always = Object.assign(document.createElement('button'), { className: 'always', textContent: 'Always allow', type: 'button',
      title: 'Run this exact action without asking from now on' });
    always.onclick = () => answer(true, true);
    row.append(always);
  }
  el.append(row);
  setState('waiting for your OK');
}

function finishTool(id, ok, result) {
  const el = toolCards.get(id);
  if (!el) return;
  toolCards.delete(id);
  toolCalls.delete(id);
  approvals.delete(id);
  Avatar.gesture(ok ? 'nod' : 'shake');
  el.querySelector('.ask')?.remove();
  el.classList.add(ok ? 'done' : 'failed');
  el.querySelector('.title span').textContent = ok ? '— done' : '— not run';
  const details = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = 'Result';
  const pre = document.createElement('pre');
  pre.textContent = result;
  details.append(summary, pre);
  el.append(details);
  dismiss(el, ok ? 7000 : 14000);
}

// ------------------------------------------------------------- usage ----
// Tokens used and their estimated cost, shown quietly at the foot of the
// settings panel. Hover it for the breakdown.
const compactNumber = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 });
const fullNumber = new Intl.NumberFormat('en');

function usageLine(t) {
  const tokens = `${compactNumber.format(t.input + t.output)} tokens`;
  if (!t.cost && t.subscription_calls) return `${tokens} · subscription`;  // nothing billed per token
  if (!t.cost && t.unpriced_calls) return tokens;            // no known price for this model
  const cost = t.cost > 0 && t.cost < 0.01 ? '<$0.01' : `$${t.cost.toFixed(2)}`;
  return `${tokens} · ${cost}${t.subscription_calls ? ' + subscription' : ''}`;
}

function usageDetail(label, t) {
  let line = `${label}: ${fullNumber.format(t.input)} in (${fullNumber.format(t.cache_read)} cached), `
    + `${fullNumber.format(t.output)} out, ${fullNumber.format(t.calls)} calls`;
  if (t.subscription_calls) {
    line += `; ${fullNumber.format(t.subscription_calls)} of them (${fullNumber.format(t.subscription_tokens)} tokens) `
      + `covered by the Claude subscription, about $${t.subscription_value.toFixed(2)} at API prices`;
  }
  return line;
}

async function refreshUsage() {
  try {
    const u = await (await fetch('/api/usage')).json();
    $('usage-today').textContent = usageLine(u.today);
    $('usage-total').textContent = usageLine(u.total);
    $('usage').title = [
      u.model, usageDetail('Today', u.today), usageDetail('All time', u.total),
      'Cost is an estimate from list prices; subscription calls are not billed per token. Voice is not included.',
    ].join('\n');
    $('usage').hidden = false;
  } catch { /* the counter is a nicety; leave it as it was */ }
}

// ------------------------------------------------------------- tools ----
// Everything she can do, listed under the gear: the add-on tools from the
// plugins folder first, each with its file, then the built-in ones. The word on
// the right says whether a tool asks for your OK before it runs.
const ASKS = {
  safe: ['runs freely', 'Runs without asking'],
  ask: ['asks if auto-approve is off', 'Asks for your OK unless Auto-approve actions is ticked'],
  always: ['always asks', 'Asks for your OK every time, even with auto-approve on'],
  varies: ['per action', 'Each action asks as the tool behind it does'],
};
// Offered: sent with every message. On demand: she finds it with find_tools when
// she needs it. Folded: its job is done by a family (cloudflare, game bot, ...) or
// another tool, and it is only kept for older conversations and routines.
const OFFER = [
  ['offered', 'Offered every message'],
  ['on demand', 'Found when needed (find_tools)'],
  ['hidden', 'Folded into another tool'],
];

function usageNote(t, window) {
  const u = t.usage;
  if (!u) return '';
  const days = window ? window.days : 30;
  if (!u.calls) return `Not used in the last ${days} days.`;
  const bits = [`${u.calls} call${u.calls === 1 ? '' : 's'} in ${days} days`];
  if (u.failed) bits.push(`${u.failed} failed`);
  if (u.declined) bits.push(`${u.declined} declined`);
  if (u.avg_ms != null) bits.push(`about ${u.avg_ms < 1000 ? `${u.avg_ms} ms` : `${(u.avg_ms / 1000).toFixed(1)} s`}`);
  if (u.last) bits.push(`last ${new Date(u.last * 1000).toLocaleDateString()}`);
  return `${bits.join(', ')}.`;
}

async function setUpTools() {
  let data;
  try { data = await (await fetch('/api/tools')).json(); }
  catch { return; }
  toolLevels = new Map(data.tools.map((t) => [t.name, t.approval]));   // also for spoken answers (askApproval)
  const row = (className, text, title) => Object.assign(document.createElement('li'), { className, textContent: text, title: title || '' });
  const rows = data.problems.map((p) => row('problem', p));
  const group = (heading, tools) => {
    if (!tools.length) return;
    rows.push(row('heading', `${heading} (${tools.length})`));
    for (const t of tools) {
      const level = ASKS[t.approval] || ASKS.ask;
      const where = t.source === 'built in' ? 'Built in' : t.source === 'families' ? `Family of ${t.members.join(', ')}` : t.source;
      const inside = t.inside ? ` Now done by ${t.inside.replace(/_/g, ' ')}.` : '';
      const li = row(t.unused ? 'unused' : '', '', `${t.about}\n${where}. ${level[1]}.${inside}\n${usageNote(t, data.usage_window)}`);
      const name = Object.assign(document.createElement('span'), { textContent: t.name.replace(/_/g, ' ') });
      const count = t.usage && t.usage.calls ? ` · ${t.usage.calls}` : '';
      const asks = Object.assign(document.createElement('span'), { className: `asks ${t.approval}`, textContent: level[0] + count });
      if (t.guarded && t.approval !== 'always') {   // risky uses of it ask whatever the level
        asks.textContent += ' · risky asks';
        asks.classList.add('always');
        li.title += ' Anything risky (deleting, buying, sending, changing settings) always asks first.';
      }
      li.append(name, asks);
      rows.push(li);
    }
  };
  const byUse = (a, b) => ((b.usage && b.usage.calls) || 0) - ((a.usage && a.usage.calls) || 0) || a.name.localeCompare(b.name);
  for (const [offer, heading] of OFFER) group(heading, data.tools.filter((t) => (t.offer || 'offered') === offer).sort(byUse));
  $('tool-list').replaceChildren(...rows);
  $('tools').hidden = false;
}

// ------------------------------------------------------------ models ----
// Which model plays which part, under the gear: one talks, the other takes
// over when something has to be done. Each has a provider, a model name and,
// unless it is Claude, an address and an optional API key. A key typed here is
// sent once to the server, which keeps it in a file on this PC; it is never
// sent back, so the box is empty again afterwards.
const ROLES = {
  chat: ['Chat', 'The model that talks with you.'],
  tools: ['Tools', 'The model that takes over when something has to be done or looked up, and that studies pictures.'],
};
let modelInfo = null;
let modelRoles = {};

function modelRole(role) {
  const el = (tag, props) => Object.assign(document.createElement(tag), props || {});
  const box = el('fieldset', { title: ROLES[role][1] });
  box.append(el('legend', { textContent: ROLES[role][0] }));
  const provider = el('select', { ariaLabel: 'Provider' });
  for (const p of modelInfo.providers) provider.append(el('option', { value: p.id, textContent: p.label }));
  const list = el('datalist', { id: `model-names-${role}` });
  const model = el('input', { type: 'text', spellcheck: false, autocomplete: 'off', ariaLabel: 'Model name' });
  model.setAttribute('list', list.id);
  const url = el('input', { type: 'text', spellcheck: false, autocomplete: 'off', ariaLabel: 'Base URL', placeholder: 'http://127.0.0.1:1234/v1' });
  const key = el('input', { type: 'password', autocomplete: 'new-password', ariaLabel: 'API key' });
  const vision = el('input', { type: 'checkbox' });
  const sees = el('label', { title: 'Tick if this model accepts images. Pictures and screenshots are only sent to a model that does.' });
  sees.append(vision, 'Sees pictures');
  const test = el('button', { type: 'button', textContent: 'Test', title: 'Save, then ask this model for one word with her tools attached' });
  const result = el('div', { className: 'result', hidden: true });
  const own = [el('span', { textContent: 'URL' }), url, el('span', { textContent: 'Key' }), key, sees];  // not for Claude
  const last = el('div', { className: 'wide' });
  last.append(sees, test);
  box.append(el('span', { textContent: 'Provider' }), provider, el('span', { textContent: 'Model' }), model, list,
    ...own.slice(0, 4), last, result);

  const about = () => modelInfo.providers.find((p) => p.id === provider.value);
  const arrange = (saved) => {
    const claude = about().kind === 'claude';
    for (const node of own) node.hidden = claude || about().managed;   // managed: Nova runs the server
    list.replaceChildren(...(claude ? modelInfo.claude_models : []).map((m) => el('option', { value: m })));
    const local = /^https?:\/\/(127\.0\.0\.1|localhost)[:/]/.test(url.value);
    key.placeholder = saved?.has_key ? 'saved; leave empty to keep it' : local ? 'not needed for a local server' : 'paste the API key';
    key.title = `Kept on this PC in ${modelInfo.roles[role].key_file}. It is never shown again, here or to her.`;
  };
  const fill = () => {
    const saved = modelInfo.roles[role];
    provider.value = saved.provider;
    model.value = saved.model;
    url.value = saved.base_url;
    key.value = '';
    vision.checked = saved.vision;
    arrange(saved);
  };
  provider.addEventListener('change', () => {
    const now = about(), presets = modelInfo.providers.map((p) => p.base_url);
    if (now.id !== 'custom' || presets.includes(url.value.trim())) url.value = now.base_url;
    vision.checked = now.vision;
    const wasClaude = model.value.startsWith('claude-');
    if (now.kind === 'claude' && !wasClaude) model.value = modelInfo.claude_models[role === 'chat' ? 0 : 1];
    if (now.kind !== 'claude' && wasClaude) model.value = '';
    // A provider that picks the model itself (Player2) has a fixed label there.
    if (modelInfo.providers.some((p) => p.model && p.model === model.value)) model.value = '';
    if (now.model) model.value = now.model;
    arrange(null);
    if (!model.value) model.focus();
  });
  url.addEventListener('input', () => arrange(null));
  test.addEventListener('click', async () => {
    result.hidden = false;
    result.className = 'result';
    result.textContent = 'Saving and asking…';
    if (!await saveModels()) { result.hidden = true; return; }
    try {
      const r = await (await fetch('/api/models/test', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ role }),
      })).json();
      result.className = `result ${r.ok ? 'ok' : 'bad'}`;
      result.textContent = r.message || r.error || 'It did not work.';
    } catch (e) {
      result.className = 'result bad';
      result.textContent = `Could not ask: ${e.message}`;
    }
  });
  return {
    box, fill,
    read: () => ({
      provider: provider.value, model: model.value.trim(), base_url: url.value.trim(),
      vision: vision.checked, ...(key.value.trim() ? { key: key.value.trim() } : {}),
    }),
  };
}

function modelNote(text, bad) {
  $('model-note').textContent = text;
  $('model-note').className = bad ? 'bad' : '';
  $('model-note').hidden = !text;
}

async function saveModels(reset) {
  const body = Object.fromEntries(Object.entries(modelRoles).map(([role, r]) => [role, r.read()]));
  try {
    const answer = await fetch('/api/models', reset ? { method: 'DELETE' } : {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const data = await answer.json();
    if (!answer.ok) { modelNote(data.error || 'That could not be saved.', true); return false; }
    modelInfo = data;
    for (const r of Object.values(modelRoles)) r.fill();
    modelNote(reset ? 'Back to the models in config.json.' : 'Saved. She uses these from her next reply.');
    refreshUsage();
    return true;
  } catch (e) {
    modelNote(`Could not save: ${e.message}`, true);
    return false;
  }
}

async function setUpModels() {
  try { modelInfo = await (await fetch('/api/models')).json(); }
  catch { return; }
  modelRoles = Object.fromEntries(Object.keys(ROLES).map((role) => [role, modelRole(role)]));
  $('model-roles').replaceChildren(...Object.values(modelRoles).map((r) => r.box));
  for (const r of Object.values(modelRoles)) r.fill();
  $('model-save').addEventListener('click', () => saveModels(false));
  $('model-reset').addEventListener('click', () => saveModels(true));
  $('models').hidden = false;
}

// Send whatever she has said so far and not yet spoken to her voice, or with
// silent pop-up replies, all she has said in this part of the reply to the note
// on the main screen (her lead-in before a tool, then the whole of it, which
// replaces the lead-in's note).
function speakRest() {
  if (!streaming) return;
  const { clean, spoken } = parse(raw);
  if (poppingUp()) return popUpReply(clean.trim());
  if (spoken.trim()) speakStreamed(spoken, true);
}

let poppedUp = '';                 // what the note on the main screen says now, so it is not sent twice
let lastPopUpProblem = null;
function popUpReply(text) {
  if (!text || text === poppedUp) return;
  poppedUp = text;
  fetch('/api/reply-popup', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
  }).then(async (r) => {
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
    lastPopUpProblem = null;
  }).catch((e) => {
    // Reported once, not per reply; her line still shows here meanwhile.
    if (e.message !== lastPopUpProblem) addNote(`Pop-up unavailable: ${e.message}`);
    lastPopUpProblem = e.message;
    const caption = $('caption');
    const line = caption.firstChild || caption.appendChild(Object.assign(document.createElement('div'), { className: 'line' }));
    line.textContent = text;
  });
}

function endSegment() {
  speakRest();
  streaming = false; raw = ''; spokenUpTo = 0; gesturesDone = 0; poppedUp = '';
}

function onEvent(ev) {
  switch (ev.type) {
    case 'delta': {
      streaming = true;
      raw += ev.text;
      const { clean, spoken, emotion: e, gestures } = parse(raw);
      if (e) { setEmotion(e); currentEmotion = e; }
      for (const g of gestures.slice(gesturesDone)) Avatar.gesture(g);
      gesturesDone = gestures.length;
      showCaption(clean);
      speakStreamed(spoken, false);
      break;
    }
    case 'segment_end': endSegment(); break;
    // She has begun a tool call: her lead-in ("On it, checking your calendar")
    // is spoken now, while the call is written and the tool runs.
    case 'speak_now': speakRest(); break;
    // ev.via: a tool she is running for a conversation held elsewhere (a Discord
    // call). Its card is shown here like any other; this page is not the one waiting.
    case 'tool_start': {
      const card = toolCard(ev.id, ev.name, ev.args);
      toolCalls.set(ev.id, { name: ev.name, via: ev.via });
      if (ev.via) card.querySelector('.title b').textContent += ` (${ev.via})`;
      else setState('working…');
      break;
    }
    case 'approval_request': askApproval(ev.id, ev.reason, ev.can_remember); break;
    case 'tool_result': finishTool(ev.id, ev.ok, ev.result); if (!ev.via) setState('thinking…'); break;
    case 'research_changed':
      if (window.NovaCompanion?.quiet) { window.NovaCompanion.defer(); break; }
      addNote('Research workspace updated', 'notice', 5000); break;
    case 'skill_learned':   // the after-turn review wrote or fixed one of her skills (app/skills.py)
      if (window.NovaCompanion?.quiet) { window.NovaCompanion.defer(); break; }
      addNote(ev.state === 'proposed'
        ? `Nova drafted the skill "${ev.name}". It waits for your OK under Companion, Skills.`
        : `Nova ${ev.action === 'updated' ? 'improved' : 'learned'} the skill "${ev.name}".`, 'notice', ev.state === 'proposed' ? 60000 : 12000);
      window.NovaCompanion?.refresh(true);
      break;
    case 'background_task_done':
      if (window.NovaCompanion?.quiet) { window.NovaCompanion.defer(); break; }
      addNote(`Task ${ev.task_id}: ${ev.title} (${ev.state}). Ask Nova for the results.`, 'notice', 60000);
      break;
    case 'images': showShared(ev.images, ev.screens); break;
    case 'files': addNote(`She is reading ${ev.names.join(', ')}.`, 'notice', 8000); break;
    case 'screenshots': showScreenshots(ev.shots || [], ev.folder || ''); break;
    case 'unprompted':               // she is about to speak up by herself: a reminder came due
      stir();
      // Her last reply is over, but she may still be saying the end of it:
      // she finishes that first, and this follows it.
      endSegment();
      showCaption('');
      if (ev.notice) addNote(ev.notice, 'notice', 60000);
      setBusy(true);
      break;
    case 'error': addNote(ev.message); break;
    // What you just said was taken while she works: the work goes on and is reported, then this
    // is answered. Each ends with its own 'done', which sendUser already counts on (staleDone).
    case 'queued': addNote('Heard you. She will answer once she has finished what she is doing.', 'notice', 5000); break;
    case 'mic_toggle': toggleMic(); break;
    // The mic key, or another page switching on: her mic is one switch across her pages (server.py mic_key).
    case 'mic_set':
      if (!!ev.on !== $('opt-mic').checked || (ev.on && !mic)) {
        if (ev.quiet) setMic(!!ev.on, true); else toggleMic(!!ev.on);
      }
      break;
    case 'mic_shared': micShared = !!ev.listening; tellMic(micShared); refreshState(); break;
    // The stop key ("stop_hotkey", from any window: plugins/hotkeys.py). The server
    // ends the reply itself; here her voice stops and what she had not yet said
    // is dropped, so the 'done' that follows does not speak the rest of it.
    case 'stop_all':
      stopSpeaking();
      streaming = false; raw = ''; spokenUpTo = 0; gesturesDone = 0;
      break;
    case 'done':
      if (staleDone) {               // the end of the reply you talked over, not of the one now coming
        staleDone--;
        voiceAsks.shift();
        streaming = false; raw = ''; spokenUpTo = 0; gesturesDone = 0;
        break;
      }
      endSegment();                  // spoken or popped up as this reply was asked for, then
      voiceAsks.shift();             // the next one goes by the box again
      setBusy(false);
      refreshUsage();
      break;
  }
}

function refreshState() {
  shownRest = restLevel();
  clearTimeout(calmTimer);
  if (!busy && !speaking && !hearing) {
    calmTimer = setTimeout(() => { setEmotion('neutral'); if (!streaming) showCaption(''); }, 6000);
  }
  $('btn-mic').classList.toggle('on', !!mic || micShared);   // on while any of her pages on this PC listens
  $('btn-mic').classList.toggle('hearing', hearing);
  $('state').classList.toggle('mic-off', status.stt && !mic);
  reportMic();
  if (hearing) return setState('hearing you…');
  if (transcribing) return setState('working out what you said…');
  if (speaking) return setState('speaking');
  setState(busy ? 'thinking…' : shownRest ? ['', 'dozing off…', 'asleep'][shownRest] : mic ? 'listening' : status.stt ? 'mic off' : 'online');
}

// The server keeps what the mic is doing (GET /api/mic) for the left monitor's strip; sent only on a change.
// It also says whether this page can be seen, so the mic key switches on the page you are looking at.
let micReported = '';
function reportMic() {
  const shown = document.visibilityState === 'visible' && wallShown;
  const now = JSON.stringify({ type: 'mic', on: !!mic, hearing: !!hearing, shown });
  if (now === micReported || ws?.readyState !== WebSocket.OPEN) return;
  micReported = now;
  ws.send(now);
}

function setBusy(next) {
  busy = next;
  if (!busy) reacting = false;
  $('btn-send').title = busy ? 'Stop' : 'Send';   // the icon swaps with the .stop class
  $('btn-send').setAttribute('aria-label', busy ? 'Stop' : 'Send');
  $('btn-send').classList.toggle('stop', busy);
  refreshState();
  armIdleTimer();
}

// Whatever pictures are waiting in the tray go along with the message, typed or
// spoken. screen: true asks the server to screenshot every monitor instead.
/** What was written after !ipgeolocation ('' when nothing), or null when the
 *  text is not that command and is hers to answer. */
function ipGeolocationCommand(text) {
  const m = /^!ipgeolocation(?:\s+([\s\S]*))?$/i.exec(text.trim());
  return m ? (m[1] || '').trim() : null;
}

/** !ipgeolocation ADDRESS: the approximate network location of one public IP
 *  address, as a note. The server checks the address and looks it up. */
async function showIpGeolocation(rest) {
  await showLookup(`/api/ipgeolocation?ip=${encodeURIComponent(rest.slice(0, 200))}`, 'IP lookup');
}

/** What was written after !whois (or !rdap, as in Discord), '' when nothing,
 *  or null when the text is not that command. */
function whoisCommand(text) {
  const m = /^!(?:whois|rdap)(?:\s+([\s\S]*))?$/i.exec(text.trim());
  return m ? (m[1] || '').trim() : null;
}

/** !whois DOMAIN: one registered domain's public registration record, expiry
 *  first, as a note. The server checks the name and looks it up. */
async function showWhois(rest) {
  await showLookup(`/api/whois?domain=${encodeURIComponent(rest.slice(0, 400))}`, 'registration lookup');
}

/** The plain text one of the server's lookups answers with, as a note. */
/** The app/lookups commands and aliases (!vin, !wallet, !oracle, ...), asked
 *  of the server once; {} until it answers. */
let lookupAliases = {};
function loadLookupAliases() {
  fetch('/api/lookups').then((r) => (r.ok ? r.json() : {})).then((d) => { lookupAliases = d.aliases || {}; }).catch(() => {});
}

/** [name, what was written after it] when the text is one of those commands,
 *  or null. */
function registryCommand(text) {
  const m = /^!([a-z0-9]+)(?:\s+([\s\S]*))?$/i.exec(text.trim());
  const name = m && Object.hasOwn(lookupAliases, m[1].toLowerCase()) ? lookupAliases[m[1].toLowerCase()] : null;
  return name ? [name, (m[2] || '').trim()] : null;
}

async function showLookup(url, what) {
  let text;
  try {
    const reply = await fetch(url);
    text = reply.ok ? String((await reply.json()).text || '') : `The ${what} failed (HTTP ${reply.status}).`;
  } catch {
    text = `The ${what} failed: Nova did not answer.`;
  }
  // The usage line marks commands with backticks for Discord; here they are plain text.
  addNote(text.replaceAll('`', ''), 'notice', 60000).style.whiteSpace = 'pre-line';
}

function sendUser(text, screen = false, delivery = null) {
  text = text.trim();
  const images = screen ? [] : attached.filter((a) => !a.name).map((a) => ({ data: a.data }));
  const files = screen ? [] : attached.filter((a) => a.name).map((a) => ({ name: a.name, data: a.data }));
  if ((!text && !images.length && !files.length && !screen) || !ws || ws.readyState !== WebSocket.OPEN) return;
  if ([...images, ...files].reduce((sum, a) => sum + a.data.length, 0) > 15.5e6) {   // the server takes 16 MB in one message
    addNote('That is too much for one message. Send the pictures and the files separately.');
    return;
  }
  stir();
  stopSpeaking();
  ensureAudio();
  endSegment();
  showCaption('');
  Avatar.gesture('nod');
  // Sent over a reply still under way, this cuts that reply off, and the server
  // then reports the old one done. That must not be taken for the new one's
  // end, or the Stop button and Esc would have nothing to stop. Sent while she
  // works, it waits instead ('queued'): the work's 'done' comes first all the same.
  if (busy) staleDone++;
  const msg = { type: 'user', text, delivery };
  if (screen) msg.screen = true;
  else if (images.length || files.length) {
    if (images.length) msg.images = images;
    if (files.length) msg.files = files;
    attached = [];
    renderAttachments();
  }
  ws.send(JSON.stringify(msg));
  voiceAsks.push(!!window.NovaVoiceAsk?.asks(text));
  setEmotion('thinking');
  currentEmotion = 'neutral';
  setBusy(true);
}

// ------------------------------------------------------------- images ----
// Show her pictures: drop them anywhere on the window, paste them, or pick
// files with the picture button. They wait in a tray above the text box and go
// with your next message. Each is shrunk here first so little is uploaded; the
// server shrinks again to the size she is actually sent.
// Files to read (PDF, DOCX, LOG, TXT, MD) wait in the same tray and go as they are; the
// server reads them (app/documents.py).
let attached = [];                 // [{ data: 'data:image/jpeg;base64,…' }], a file with { name, size } as well
let maxImages = 6, maxEdge = 1568, maxFiles = 3, maxFileBytes = 10 * 1024 * 1024;
const READABLE = /\.(pdf|docx|log(\.\d{1,3})?|txt|md|markdown)$/i;
const WHAT_SHE_TAKES = 'pictures and PDF, DOCX, LOG, TXT or MD files';
const takes = (f) => f.type.startsWith('image/') || READABLE.test(f.name || '');

function fileData(file) {
  return new Promise((ok, no) => {
    const reader = new FileReader();
    reader.onload = () => ok(String(reader.result));
    reader.onerror = () => no(reader.error);
    reader.readAsDataURL(file);
  });
}

async function shrink(file) {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, maxEdge / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#fff';                        // behind transparent pictures
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return canvas.toDataURL('image/jpeg', 0.9);
}

async function attach(files) {
  const wanted = [...files].filter(takes);
  if (!wanted.length) return false;
  if (wanted.length < files.length) addNote(`She can only take ${WHAT_SHE_TAKES}.`);
  stir();
  for (const file of wanted) {
    if (!file.type.startsWith('image/')) {
      const held = attached.filter((a) => a.name);
      if (held.length >= maxFiles) { addNote(`She can read ${maxFiles} files at a time.`); continue; }
      if (held.reduce((sum, a) => sum + a.size, file.size) > maxFileBytes) {
        addNote(`${file.name} is too large: she can take ${Math.round(maxFileBytes / 1048576)} MB at a time.`);
        continue;
      }
      if (!file.size) { addNote(`${file.name} is empty.`); continue; }
      try { const data = await fileData(file); attached.push({ data, name: file.name, size: file.size }); }
      catch { addNote(`Couldn't read ${file.name}.`); }
      continue;
    }
    if (attached.filter((a) => !a.name).length >= maxImages) { addNote(`She can take ${maxImages} pictures at a time.`); continue; }
    try { const data = await shrink(file); attached.push({ data }); }
    catch { addNote(`Couldn't read ${file.name || 'that picture'}.`); }
  }
  renderAttachments();
  input.focus();
  return true;
}

function renderAttachments() {
  const tray = $('attachments');
  tray.replaceChildren(...attached.map((a) => {
    const el = document.createElement('div');
    el.className = a.name ? 'attachment file' : 'attachment';
    let shown;
    if (a.name) {
      shown = document.createDocumentFragment();
      shown.append(Object.assign(document.createElement('b'), { textContent: a.name, title: a.name }),
        Object.assign(document.createElement('span'), { textContent: a.size < 1048576 ? `${Math.max(1, Math.round(a.size / 1024))} KB` : `${(a.size / 1048576).toFixed(1)} MB` }));
    } else shown = Object.assign(document.createElement('img'), { src: a.data, alt: 'Picture to show her' });
    const remove = Object.assign(document.createElement('button'), { type: 'button', textContent: '×', title: 'Remove' });
    remove.setAttribute('aria-label', a.name ? `Remove ${a.name}` : 'Remove picture');
    remove.onclick = () => { attached = attached.filter((x) => x !== a); renderAttachments(); };
    el.append(shown, remove);
    return el;
  }));
  tray.hidden = !attached.length;
}

// What she was just shown, as small thumbnails. Click one to enlarge it.
function showShared(images, screens) {
  const el = document.createElement('div');
  el.className = 'toast shown';
  const title = document.createElement('div');
  title.textContent = screens ? `She is looking at your ${images.length > 1 ? `${images.length} screens` : 'screen'}`
    : `You showed her ${images.length > 1 ? `${images.length} pictures` : 'a picture'}`;
  const thumbs = document.createElement('div');
  thumbs.className = 'thumbs';
  for (const image of images) {
    const img = Object.assign(document.createElement('img'), { src: image.src, alt: image.label || 'Shared picture', title: image.label || '' });
    img.onclick = () => img.classList.toggle('big');
    thumbs.append(img);
  }
  el.append(title, thumbs);
  $('toasts').append(el);
  dismiss(el, 30000);
}

// Screenshots she took for the user to keep (send_screenshots): the saved PNG
// files, one per monitor. Click one for the full picture; the card stays until
// it is closed, since these were asked for.
function showScreenshots(shots, folder) {
  if (!shots.length) return;
  const el = document.createElement('div');
  el.className = 'toast shown';
  const title = document.createElement('div');
  title.textContent = `${shots.length > 1 ? `${shots.length} screenshots` : 'Screenshot'} saved in ${folder}`;
  const thumbs = document.createElement('div');
  thumbs.className = 'thumbs';
  for (const shot of shots) {
    const img = Object.assign(document.createElement('img'), { src: shot.thumb, alt: shot.label || shot.name, title: shot.label || shot.name });
    img.onclick = () => {
      const big = img.classList.toggle('big');
      img.src = big ? shot.src : shot.thumb;     // the full PNG is only fetched when asked for
    };
    thumbs.append(img);
  }
  const row = document.createElement('div');
  row.className = 'ask';
  const open = Object.assign(document.createElement('button'), { type: 'button', textContent: 'Open folder' });
  open.onclick = () => fetch('/api/screenshots/open', { method: 'POST' }).catch(() => addNote('Could not open the folder.'));
  const close = Object.assign(document.createElement('button'), { type: 'button', textContent: 'Close' });
  close.onclick = () => dismiss(el, 0);
  row.append(open, close);
  el.append(title, thumbs, row);
  $('toasts').append(el);
}

function setUpImages() {
  maxFiles = status.max_files || maxFiles;
  maxFileBytes = status.max_file_bytes || maxFileBytes;
  maxImages = status.max_images || maxImages;
  maxEdge = status.image_max_edge || maxEdge;
  $('btn-image').addEventListener('click', () => $('file-image').click());
  $('file-image').addEventListener('change', (e) => { attach(e.target.files); e.target.value = ''; });
  $('btn-screen').addEventListener('click', () => {
    sendUser(input.value, true);
    input.value = '';
    input.style.height = 'auto';
  });
  document.addEventListener('paste', (e) => {
    const files = [...(e.clipboardData?.files || [])];
    if (files.some(takes)) { e.preventDefault(); attach(files); }
  });
  // Dragging a picture or file over the window, from Explorer or another app.
  let depth = 0;
  const carriesFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  const hint = (on) => { $('drop-hint').hidden = !on; };
  window.addEventListener('dragenter', (e) => { if (carriesFiles(e)) { e.preventDefault(); depth++; hint(true); } });
  window.addEventListener('dragover', (e) => { if (carriesFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; } });
  window.addEventListener('dragleave', (e) => { if (carriesFiles(e) && --depth <= 0) { depth = 0; hint(false); } });
  window.addEventListener('drop', async (e) => {
    if (!carriesFiles(e)) return;
    e.preventDefault();
    depth = 0; hint(false);
    if (!(await attach(e.dataTransfer.files))) addNote(`She can only take ${WHAT_SHE_TAKES}.`);
  });
}

// voice: you talked over her, rather than pressing Stop or Esc. Her voice stops either way; the
// server ends plain talk for both, but work in progress only for the button and the key.
function stopEverything(voice = false) {
  stopSpeaking();
  if (busy) ws.send(JSON.stringify(voice ? { type: 'stop', voice: true } : { type: 'stop' }));
}

// -------------------------------------------------------------- touch ----
// Pat her head, boop her nose, poke her cheek, tug her hair, poke her. Her body
// reacts at once in avatar.js. Here she also says something about it, though
// not every time, and never over herself or you.
const TOUCH_LINE_GAP_MS = 9000;
let reacting = false;              // the reply now arriving is to a touch
let lastTouchLine = -TOUCH_LINE_GAP_MS;

Avatar.onTouch = (kind) => {
  const now = performance.now();
  const tooSoon = now - lastTouchLine < TOUCH_LINE_GAP_MS && kind !== 'pester';   // pestering always gets an answer
  if (window.NovaCompanion?.quiet || !$('opt-touch').checked || tooSoon || busy || speaking || queued || hearing || transcribing) return;
  if (ws?.readyState !== WebSocket.OPEN) return;
  lastTouchLine = now;
  ensureAudio();
  endSegment();
  showCaption('');
  ws.send(JSON.stringify({ type: 'touch', kind }));
  currentEmotion = 'neutral';
  reacting = true;
  setBusy(true);
};

// ----------------------------------------------------------- backdrop ----
// The scene behind her: a picture from assets/backgrounds, listed in
// backgrounds.json there. The switch and the choice are under the gear and are
// remembered by the server (data/ui.json), not by the browser: the Market Wall
// window keeps no storage between starts, and this way it and a browser tab
// show the same scene. The first scene in the list is the one a fresh install
// shows. ?backdrop=night-sky or ?backdrop=off in the address tries one out
// without changing what is remembered.
const BACKDROPS = 'assets/backgrounds/';

async function setUpBackdrop() {
  const box = $('opt-backdrop'), pick = $('opt-scene');
  let scenes = [];
  try { scenes = await (await fetch(`${BACKDROPS}backgrounds.json`, { cache: 'no-store' })).json(); }
  catch { /* no list: she keeps the plain look */ }
  if (!Array.isArray(scenes) || !scenes.length) { $('backdrop-row').hidden = true; return; }
  pick.replaceChildren(...scenes.map((s) => new Option(s.name || s.id, s.id)));

  let kept = {};
  try { kept = await (await fetch('/api/ui', { cache: 'no-store' })).json(); }
  catch { /* an older server: the browser's own memory will do */ }
  const keep = (choice) => fetch('/api/ui', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(choice),
  }).catch(() => {});

  const asked = new URLSearchParams(location.search).get('backdrop');
  const saved = [asked, kept.scene, localStorage.getItem('opt-scene')].find((id) => scenes.some((s) => s.id === id));
  if (saved) pick.value = saved;
  if (asked) box.checked = asked !== 'off';
  else if (typeof kept.backdrop === 'boolean') box.checked = kept.backdrop;

  const apply = () => {
    const scene = scenes.find((s) => s.id === pick.value);
    pick.disabled = !box.checked;
    if (box.checked) $('backdrop').style.backgroundImage = `url("${BACKDROPS}${encodeURI(scene.file)}")`;
    $('stage').classList.toggle('has-backdrop', box.checked);
  };
  box.addEventListener('change', () => { keep({ backdrop: box.checked }); apply(); });
  pick.addEventListener('change', () => {
    localStorage.setItem('opt-scene', pick.value);
    keep({ scene: pick.value });
    apply();
  });
  apply();
}

// ------------------------------------------------------ idle chatter ----
let idleTimer = null;
function armIdleTimer() {
  clearTimeout(idleTimer);
  if (window.NovaCompanion?.quiet || !$('opt-idle').checked || busy) return;
  idleTimer = setTimeout(() => {
    // She doesn't talk in her sleep.
    if (busy || hearing || transcribing || speaking || restLevel() === 2 || document.hidden || ws?.readyState !== WebSocket.OPEN) return armIdleTimer();
    ws.send(JSON.stringify({ type: 'idle' }));
    setBusy(true);
  }, (150 + Math.random() * 210) * 1000);   // every 2.5 to 6 minutes of silence
}

// -------------------------------------------------------------- setup ----
const RETRY_FIRST_MS = 2000, RETRY_LONGEST_MS = 30000;
let retryMs = RETRY_FIRST_MS;      // the wait before the next try at a socket: doubled by each failure, put back when one opens

function connect() {
  ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onopen = () => {
    retryMs = RETRY_FIRST_MS;
    ws.send(JSON.stringify({ type: 'settings', auto_approve: $('opt-auto').checked }));
    micReported = ''; reportMic();
    setBusy(false);
    // A restarted server may have a newer page: load it, wherever this one is
    // showing, so a window that stays open (the Market Wall's) is never left behind.
    fetch('/api/status').then((r) => r.json()).then((now) => {
      if (status?.boot && now.boot && now.boot !== status.boot) location.reload();
    }).catch(() => {});
  };
  ws.onmessage = (e) => onEvent(JSON.parse(e.data));
  ws.onclose = () => {
    endSegment();
    // Nothing more will be heard of the tools that were running or waiting for
    // an OK: close their cards, or she would look busy for good.
    for (const id of [...toolCards.keys()]) finishTool(id, false, 'The connection was lost before this finished.');
    staleDone = 0;
    voiceAsks = [];
    busy = false;
    setState('disconnected, retrying…');
    // Over the internet a refused socket can mean the sign-in has lapsed or was
    // ended at the spherein.space portal: then it is the sign-in page, not another try.
    if (location.protocol === 'https:') {
      fetch('/api/status').then((r) => { if (r.status === 401) location.replace('/login'); }).catch(() => {});
    }
    setTimeout(connect, retryMs);
    retryMs = Math.min(retryMs * 2, RETRY_LONGEST_MS);
  };
}

// What the server says of itself, asked until it answers: a server that is restarting as the page
// loads would otherwise leave the page with nothing on it. The wait doubles from 1 s to 15 s.
async function readStatus() {
  for (let wait = 1000; ; wait = Math.min(wait * 2, 15000)) {
    try {
      const r = await fetch('/api/status');
      if (typeof NovaPoll !== 'undefined') NovaPoll.seen(r);   // signed out over the internet: to the sign-in page
      if (r.ok) return await r.json();
    } catch { /* not up yet, or not her answer: ask again */ }
    setState('disconnected, retrying…');
    await new Promise((again) => setTimeout(again, wait));
  }
}

async function init() {
  status = await readStatus();
  document.title = status.name;
  $('name').textContent = status.name;
  input.placeholder = `Talk to ${status.name}…`;
  soundRe = new RegExp(`\\[(${(status.sounds?.length ? status.sounds : ['(?!)']).join('|')})\\]`, 'gi');
  tagRe = new RegExp(`\\[(${[...status.emotions, ...(status.gestures || [])].join('|')})\\]\\s*`, 'gi');
  if (!status.stt) { $('btn-mic').hidden = true; $('opt-mic').closest('label').hidden = true; $('opt-interrupt').closest('label').hidden = true; }
  // ?sleep=10 in the address makes her drowsy after 10 seconds, to try it out.
  const sleepSeconds = new URLSearchParams(location.search).get('sleep');
  sleepAfterMs = sleepSeconds ? Number(sleepSeconds) * 1000 : (status.sleep_after_minutes ?? 3) * 60000;
  for (const type of ['pointermove', 'pointerdown', 'keydown', 'wheel']) {
    window.addEventListener(type, stir, { capture: true, passive: true });
  }
  setInterval(() => { if (restLevel() !== shownRest) refreshState(); }, 1000);
  if (!status.tts) addNote('No Fish Audio key and no local voice installed, so she has no voice. See the README.');

  // The defaults are the boxes ticked in index.html: mic, voice and auto-approve
  // on, interrupting and unprompted chatter off. Anything you tick or untick
  // afterwards is remembered.
  if (!localStorage.getItem('defaults-v3')) {
    localStorage.setItem('opt-auto', '1');
    localStorage.setItem('defaults-v3', '1');
  }

  for (const id of ['opt-mic', 'opt-voice', 'opt-auto', 'opt-idle', 'opt-interrupt', 'opt-touch', 'opt-backdrop']) {
    const box = $(id), saved = localStorage.getItem(id);
    if (saved !== null) box.checked = saved === '1';
    if (id === 'opt-mic') continue;          // wired up below, with the mic button
    box.addEventListener('change', () => {
      localStorage.setItem(id, box.checked ? '1' : '0');
      if (id === 'opt-voice') { if (!box.checked) stopSpeaking(); showCaption(''); }
      if (id === 'opt-auto') ws?.send(JSON.stringify({ type: 'settings', auto_approve: box.checked }));
      if (id === 'opt-idle') armIdleTimer();
    });
  }

  loadLookupAliases();
  $('composer').addEventListener('submit', (e) => {
    e.preventDefault();
    if (busy && !input.value.trim() && !attached.length) return stopEverything();
    if (/^!brief\s*$/i.test(input.value.trim())) {
      // The morning brief page, gathered fresh, in the same tab each time. No model call.
      window.open('/brief?fresh=1', 'nova-brief');
      input.value = '';
      input.style.height = 'auto';
      return;
    }
    const geo = ipGeolocationCommand(input.value);
    if (geo !== null) {
      // Answered by the server (app/ipgeo.py) and shown as a note. No model call.
      showIpGeolocation(geo);
      input.value = '';
      input.style.height = 'auto';
      return;
    }
    const domain = whoisCommand(input.value);
    if (domain !== null) {
      // Answered by the server (app/whois.py) and shown as a note. No model call.
      showWhois(domain);
      input.value = '';
      input.style.height = 'auto';
      return;
    }
    const registry = registryCommand(input.value);
    if (registry !== null) {
      // Answered by the server (app/lookups) and shown as a note. No model call.
      showLookup(`/api/lookup/${registry[0]}?q=${encodeURIComponent(registry[1].slice(0, 4000))}`, `${registry[0]} lookup`);
      input.value = '';
      input.style.height = 'auto';
      return;
    }
    sendUser(input.value);
    input.value = '';
    input.style.height = 'auto';
  });
  // A phone's keyboard: she and the page stay exactly where they are, and only
  // the bar (and her caption) step up above it. --keyboard is how much of the
  // window the keyboard covers; the browser's own nudge of the page is undone.
  const view = window.visualViewport;
  if (view) {
    const keepStill = () => {
      const covered = Math.abs(view.scale - 1) < 0.01 ? Math.round(window.innerHeight - view.height) : 0;
      document.documentElement.style.setProperty('--keyboard', covered > 80 ? `${covered}px` : '0px');
      if (window.scrollX || window.scrollY) window.scrollTo(0, 0);
    };
    view.addEventListener('resize', keepStill);
    view.addEventListener('scroll', keepStill);
  }
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('composer').requestSubmit(); }
  });
  input.addEventListener('input', () => {
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight}px`;
    lastTyped = performance.now();
    armIdleTimer();
  });

  $('btn-mic').addEventListener('click', () => {
    // Another page is the one listening: the button switches her mic off there, as the mic key would.
    if (!mic && micShared && ws?.readyState === WebSocket.OPEN) return ws.send(JSON.stringify({ type: 'mic_off' }));
    setMic(!$('opt-mic').checked);
  });
  document.addEventListener('visibilitychange', reportMic);
  $('opt-mic').addEventListener('change', (e) => setMic(e.target.checked));
  if (status.stt && $('opt-mic').checked) {
    // Browsers only start audio after a click, so resume on the first one if needed.
    setMic(true).then(() => {
      if (audioCtx?.state === 'suspended') {
        setState('click anywhere to start listening');
        document.addEventListener('pointerdown', () => { ensureAudio(); refreshState(); }, { once: true });
      }
    });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { toggleSettings(false); stopEverything(); }
  });

  const toggleSettings = (open) => {
    // Closing it from inside (a TV remote's Back, Escape) hands the focus back to the gear.
    if (!open && !$('settings').hidden && $('settings').contains(document.activeElement)) $('btn-settings').focus();
    $('settings').hidden = !open;
    $('btn-settings').classList.toggle('open', open);
  };
  $('btn-settings').addEventListener('click', () => toggleSettings($('settings').hidden));
  document.addEventListener('pointerdown', (e) => {
    if (!e.target.closest('#settings, #btn-settings')) toggleSettings(false);
  });

  // Inside the Market Wall's window she covers the stocks; this button hands the window back to them. A wall
  // that shows her beside its own buttons (docked) has one for that, and hers goes away.
  if (window.parent !== window) {
    $('btn-wall').hidden = false;
    $('btn-wall').addEventListener('click', () => window.parent.postMessage('show-wall', '*'));
    setInterval(tellWall, 2000);
    // The wall says whether she is the one showing; behind the charts she is not drawn.
    addEventListener('message', (event) => {
      if (event.source === window.parent && event.data?.wall === 'mic') {
        // The mic key on the Stream Deck, passed on by the wall. Off is off on every page of hers, as her mic button does it.
        if (event.data.on) toggleMic(true);
        else if (!mic && micShared && ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'mic_off' }));
        else toggleMic(false);
      }
      if (event.source === window.parent && event.data?.wall === 'view') {
        $('btn-wall').hidden = !!event.data.docked;
        Avatar.setVisible(!!event.data.shown);
        wallShown = !!event.data.shown;
        reportMic();
      }
    });
  }

  setUpImages();
  setUpBackdrop();
  setUpBody();
  setUpVolume();
  setUpSilent();
  setUpTools();
  setUpModels();
  animate();
  refreshUsage();
  // She is kept on stage: built again if her files or the graphics fail. The reason goes to the
  // server's log too, since a note here is gone in ten seconds.
  const tell = (text) => fetch('/api/page-log', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
  }).catch(() => {});
  // A slow return from behind the Market Wall's charts goes to the log, to see how slow it really is there.
  Avatar.onShown = (ms, away) => {
    if (ms > 500) tell(`avatar took ${(ms / 1000).toFixed(1)} s to appear (hidden ${Math.round(away / 60000)} min, page up ${Math.round(performance.now() / 60000)} min)`);
  };
  Avatar.keep($('opt-body').value || status.avatar_model,
    (why, tries) => {
      console.error('avatar', why);
      if (tries === 1) addNote(`Her avatar ${why}. Trying again…`);
      if (tries <= 3 || tries % 20 === 0) tell(`avatar ${why} (attempt ${tries})`);
    },
    (tries) => tell(`avatar is back after ${tries} failed attempt${tries === 1 ? '' : 's'}`),
    // How hard she is on the graphics card (avatar.js LOAD): lighter after trouble, full again after a calm spell.
    (level, why) => tell(`avatar drawn at load level ${level} (${why})`));
  connect();
}

init();
