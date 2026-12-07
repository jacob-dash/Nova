// Her page's own script (web/app.js) run outside a browser, with stand-ins for
// the page, the audio, the server and the microphone: what it does with what
// it hears, and when her voice starts.
//
// The stand-in server recognises a clip in 300 ms (STT_MS), sends a reply's
// first sentence 500 ms after the message, and a line's voice 200 ms after it
// is asked for.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const source = fs.readFileSync(path.join(ROOT, 'web', 'app.js'), 'utf8');
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
const STT_MS = 300;

/** A page with the mic on. speak(ms, text) and quiet(ms) are the microphone;
 *  events is what happened: { at, what, ... } in order. */
async function openPage({ fast = true } = {}) {
  const events = [], heardTexts = [];
  let talking = false;
  const mark = (what, extra = {}) => events.push({ at: performance.now(), what, ...extra });
  const checked = { 'opt-mic': true, 'opt-voice': true, 'opt-auto': true };
  const element = (id) => new Proxy(
    { checked: !!checked[id], value: '50', hidden: false, textContent: '', firstChild: null, style: { setProperty() {} }, classList: { toggle() {}, add() {}, remove() {} } },
    {
      get: (own, key) => (key in own ? own[key] : ['closest', 'querySelector', 'appendChild'].includes(key) ? () => element('') : () => undefined),
      set: (own, key, value) => { own[key] = value; return true; },
    },
  );
  const elements = new Map();
  const sockets = [];
  class Socket {
    static OPEN = 1;
    readyState = 1;
    constructor() { sockets.push(this); setTimeout(() => this.onopen?.(), 5); }
    tell(event) { this.onmessage({ data: JSON.stringify(event) }); }
    send(raw) {
      const msg = JSON.parse(raw);
      if (msg.type !== 'user') return;
      mark('sent', { text: msg.text });
      const mine = this.turn = {};
      if (this.busy) setTimeout(() => this.tell({ type: 'done' }), 20);    // the reply that was talked over
      this.busy = true;
      setTimeout(() => {
        if (this.turn !== mine) return;
        this.tell({ type: 'delta', text: '[happy] Here is an answer. ' });
        this.tell({ type: 'segment_end' });
        this.tell({ type: 'done' });
        this.busy = false;
      }, 500);
    }
  }
  const reply = (body, type = 'application/json') => ({
    ok: true, status: 200, headers: { get: (k) => (k.toLowerCase() === 'content-type' ? type : null) },
    json: async () => body, arrayBuffer: async () => new ArrayBuffer(8),
  });
  const fetch = async (url) => {
    url = String(url);
    if (url.includes('/api/status')) return reply({ name: 'Nova', boot: '1', emotions: ['neutral', 'happy'], gestures: ['nod'], sounds: ['laugh'], tts: true, stt: true, sleep_after_minutes: 0 });
    if (url.includes('/api/stt/ready')) return reply({ ready: true, fast });
    if (url.includes('/api/stt')) { const text = heardTexts.shift() || ''; await sleep(STT_MS); return reply({ text, delivery: {} }); }
    if (url.includes('/api/tts')) { await sleep(200); return reply({}, 'audio/wav'); }
    if (/\/api\/(models|tools|usage)/.test(url)) throw new Error('not in this test');
    return reply({});
  };
  class Audio {
    sampleRate = 48000; state = 'running'; destination = {};
    audioWorklet = { addModule: async () => {} };
    get currentTime() { return performance.now() / 1000; }
    resume() {}
    createAnalyser() { return { connect() {}, getByteTimeDomainData() {} }; }
    createGain() { return { connect() {}, gain: { setTargetAtTime() {} } }; }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    async decodeAudioData() { return { duration: 1.5 }; }
    createBufferSource() {
      const src = { connect() {}, onended: null,
        start: (when) => {
          const wait = Math.max(0, (when - performance.now() / 1000) * 1000);
          setTimeout(() => { if (!src.stopped) mark('her voice', { overYou: talking }); }, wait);
          src.timer = setTimeout(() => src.onended?.(), wait + src.buffer.duration * 1000);
        },
        stop: () => { src.stopped = true; clearTimeout(src.timer); mark('cut off'); } };
      return src;
    }
  }
  const context = vm.createContext({
    console, setTimeout, clearTimeout, setInterval: () => 0, clearInterval, performance, URLSearchParams, Intl, Blob,
    fetch, WebSocket: Socket, AudioContext: Audio, AudioWorkletNode: class { port = { onmessage: null, postMessage() {} }; },
    requestAnimationFrame: () => {}, Option: class {},
    localStorage: { getItem: () => null, setItem() {} },
    location: { protocol: 'http:', host: 'x', search: '', reload() {}, replace() {} },
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } },
    document: {
      getElementById: (id) => { if (!elements.has(id)) elements.set(id, element(id)); return elements.get(id); },
      createElement: () => element(''), addEventListener() {}, hidden: false, title: '', documentElement: { style: { setProperty() {} } },
    },
    Avatar: new Proxy({}, { get: (own, key) => (key in own ? own[key] : () => {}), set: (own, key, value) => { own[key] = value; return true; } }),
  });
  context.window = context; context.parent = context; context.addEventListener = () => {}; context.innerHeight = 800;
  vm.runInContext(source, context, { filename: 'app.js' });
  for (let i = 0; i < 100 && !vm.runInContext('mic !== null', context); i++) await sleep(20);
  assert.ok(vm.runInContext('mic !== null', context), 'the mic did not come on');

  // 20 ms blocks, as many as real time has used up (timers tick slower than that).
  const feed = async (ms, loud) => {
    const began = performance.now();
    for (let given = 0; given * 20 < ms;) {
      for (; given * 20 < Math.min(ms, performance.now() - began); given++) {
        context.block = new Float32Array(960).fill(loud ? 0.2 : 0.0005);
        vm.runInContext('onMicBlock(block, 20)', context);
      }
      await sleep(5);
    }
  };
  const page = {
    events,
    quiet: (ms) => feed(ms, false),
    async speak(ms, text) {
      if (text) heardTexts.push(text);
      talking = true;
      await feed(ms, true);
      talking = false;
      mark('you stopped');
    },
    tell: (event) => sockets.at(-1).tell(event),
    sent: () => events.filter((e) => e.what === 'sent').map((e) => e.text),
    voices: () => events.filter((e) => e.what === 'her voice'),
    count: (what) => events.filter((e) => e.what === what).length,
  };
  await page.quiet(500);     // the room's background level is learned
  return page;
}

test('what you say is sent once and answered aloud', async () => {
  const page = await openPage();
  await page.speak(900, 'Hey, how is it going?');
  await page.quiet(2500);
  assert.deepEqual(page.sent(), ['Hey, how is it going?']);
  assert.equal(page.voices().length, 1);
  // Recognition was begun before the pause was up, so the words were sent as
  // the pause ended rather than a recognition later.
  const stopped = page.events.find((e) => e.what === 'you stopped').at;
  const sent = page.events.find((e) => e.what === 'sent').at;
  assert.ok(sent - stopped < 750 + STT_MS - 50, `sent ${Math.round(sent - stopped)} ms after you stopped`);
});

test('a pause mid-sentence: both halves reach her and she does not talk over you', async () => {
  const page = await openPage();
  await page.speak(900, 'So I was thinking today,');
  await page.quiet(1300);              // she takes this for the end; her answer is on its way
  await page.speak(1200, 'that I should get more sleep.');    // and you carry on, as her answer gets ready
  await page.quiet(3000);
  assert.deepEqual(page.sent(), ['So I was thinking today,', 'that I should get more sleep.']);
  assert.deepEqual(page.voices().map((v) => v.overYou), [false], 'one answer, after you had finished');
  assert.equal(page.count('cut off'), 0, 'nothing of hers was cut off mid-word');
});

test('a noise as her answer is ready delays it a moment and does not lose it', async () => {
  const page = await openPage();
  await page.speak(900, 'Hey, how is it going?');
  await page.quiet(1150);
  await page.speak(160);               // a door, a cough: no words
  await page.quiet(3000);
  assert.deepEqual(page.sent(), ['Hey, how is it going?']);
  assert.equal(page.voices().length, 1);
  assert.equal(page.count('cut off'), 0);
});

test('a reminder that comes due does not cut off what she is still saying', async () => {
  const page = await openPage();
  await page.speak(900, 'Hey, how is it going?');
  await page.quiet(1800);              // her answer (1.5 s long) is sounding now
  assert.equal(page.voices().length, 1);
  page.tell({ type: 'unprompted', notice: 'Reminder' });
  page.tell({ type: 'delta', text: '[happy] Time to stretch. ' });
  page.tell({ type: 'segment_end' });
  page.tell({ type: 'done' });
  await page.quiet(2500);
  assert.equal(page.count('cut off'), 0);
  assert.equal(page.voices().length, 2, 'the reminder is said after it');
});
