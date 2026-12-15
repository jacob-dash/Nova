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
 *  events is what happened: { at, what, ... } in order.
 *  auto: the Auto-approve box. worklet: false makes the mic's audio worklet fail to load.
 *  permission: what the browser says of its microphone grant ('granted' = kept, 'prompt' = it will ask again);
 *  left out, the browser has no way to say. */
async function openPage({ fast = true, auto = true, worklet = true, permission } = {}) {
  const events = [], heardTexts = [], stored = new Map();
  let talking = false;
  const mark = (what, extra = {}) => events.push({ at: performance.now(), what, ...extra });
  const checked = { 'opt-mic': true, 'opt-voice': true, 'opt-auto': auto };
  const element = (id) => new Proxy(
    { checked: !!checked[id], value: '50', hidden: false, textContent: '', firstChild: null, style: { setProperty() {} }, classList: { toggle() {}, add() {}, remove() {} } },
    {
      get: (own, key) => (key in own ? own[key] : ['closest', 'querySelector', 'appendChild'].includes(key) ? () => element('') : () => undefined),
      // Markup written into an element gives it a first child (a tool card's title is made that way).
      set: (own, key, value) => { own[key] = value; if (key === 'innerHTML') own.firstChild = element(''); return true; },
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
      if (msg.type === 'approval') mark('answered', { id: msg.id, allow: msg.allow });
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
    audioWorklet = { addModule: async () => { if (!worklet) throw new Error('the worklet did not load'); } };
    get currentTime() { return performance.now() / 1000; }
    resume() {}
    async close() { mark('audio closed'); }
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
    // What the page saves is kept to look at; nothing saved is read back, so every page starts from the defaults.
    localStorage: { getItem: () => null, setItem: (key, value) => stored.set(key, String(value)) },
    location: { protocol: 'http:', host: 'x', search: '', reload() {}, replace() {} },
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop: () => mark('mic released') }] }) },
      ...(permission ? { permissions: { query: async () => ({ state: permission }) } } : {}) },
    document: {
      getElementById: (id) => { if (!elements.has(id)) elements.set(id, element(id)); return elements.get(id); },
      createElement: () => element(''), addEventListener() {}, hidden: false, title: '', documentElement: { style: { setProperty() {} } },
    },
    Avatar: new Proxy({}, { get: (own, key) => (key in own ? own[key] : () => {}), set: (own, key, value) => { own[key] = value; return true; } }),
  });
  context.window = context; context.parent = context; context.addEventListener = () => {}; context.innerHeight = 800;
  vm.runInContext(source, context, { filename: 'app.js' });
  const run = (code) => vm.runInContext(code, context);
  if (!worklet) { await sleep(200); return { events, run, count: (what) => events.filter((e) => e.what === what).length }; }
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
    events, run, stored,
    answers: () => events.filter((e) => e.what === 'answered').map((e) => [e.id, e.allow]),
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

// ---- a spoken yes or no to a tool card that waits for your OK ----
const asks = (page, id, name, extra = {}, via) => {
  page.tell({ type: 'tool_start', id, name, args: { path: 'notes.txt' }, ...(via ? { via } : {}) });
  page.tell({ type: 'approval_request', id, reason: null, ...extra });
};

test('only a short yes or no counts as a spoken answer', async () => {
  const page = await openPage();
  const heard = (words) => page.run(`spokenAnswer(${JSON.stringify(words)})`);
  for (const yes of ['yes', 'yeah', 'ok', 'okay', 'go ahead', 'do it', 'yes please', 'go ahead nova', 'sure thanks']) {
    assert.equal(heard(yes), true, yes);
  }
  for (const no of ['no', 'nope', "don't", 'do not', 'stop', 'cancel', 'no thanks', 'deny it']) {
    assert.equal(heard(no), false, no);
  }
  for (const talk of ['', 'okay what is that', 'yesterday', 'nothing', 'nothing yet', 'no idea', 'okay so', 'stop the music',
    'do it later', 'yes no', 'please', 'nova', 'yes but wait a second please']) {
    assert.equal(heard(talk), null, talk);
  }
});

test('a spoken yes allows the newest ordinary request only, and talk is not an answer', async () => {
  const page = await openPage({ auto: false });
  asks(page, 'a', 'write_file');
  asks(page, 'b', 'write_file');
  await page.speak(900, 'Okay, what is that?');
  await page.quiet(3500);              // she answers that aloud; the mic hears nothing meanwhile
  assert.deepEqual(page.answers(), []);
  assert.deepEqual(page.sent(), ['Okay, what is that?']);
  await page.speak(900, 'Yes.');
  await page.quiet(1500);
  assert.deepEqual(page.answers(), [['b', true]], 'the older request still waits');
  assert.deepEqual(page.sent(), ['Okay, what is that?'], 'the yes was an answer, not a message to her');
});

test('a spoken yes never allows a risky request, an always-ask tool or a call made elsewhere; a no still denies', async () => {
  const page = await openPage({ auto: false });
  asks(page, 'risky', 'run_powershell', { reason: 'deletes files' });
  await page.speak(900, 'Yes.');
  await page.quiet(1500);
  page.run(`toolLevels = new Map([['send_mail', 'always']])`);       // what /api/tools would have said
  asks(page, 'always', 'send_mail');
  await page.speak(900, 'Go ahead.');
  await page.quiet(1500);
  asks(page, 'elsewhere', 'write_file', {}, 'Discord');
  await page.speak(900, 'Yes, please.');
  await page.quiet(1500);
  assert.deepEqual(page.answers(), []);
  assert.deepEqual(page.sent(), [], 'and the yes is not sent to her as a message either');
  await page.speak(900, 'No.');
  await page.quiet(1500);
  assert.deepEqual(page.answers(), [['elsewhere', false]]);
});

test('with auto-approve on she asks only for what needs a click, so a spoken yes allows nothing', async () => {
  const page = await openPage();
  asks(page, 'a', 'some_tool');
  await page.speak(900, 'Yes.');
  await page.quiet(1500);
  assert.deepEqual(page.answers(), []);
  await page.speak(900, 'Okay.');      // too short to tell from a noise (PHANTOMS): ignored altogether
  await page.quiet(1500);
  assert.deepEqual(page.answers(), []);
  assert.deepEqual(page.sent(), []);
});

test('a mic that cannot be set up lets go of the microphone and leaves no unhandled error', async () => {
  const unhandled = [], note = (e) => unhandled.push(e);
  process.on('unhandledRejection', note);
  try {
    const page = await openPage({ worklet: false });
    assert.equal(page.run('mic'), null);
    assert.equal(page.count('mic released'), 1);
    assert.equal(page.count('audio closed'), 1);
    assert.equal(page.run(`$('opt-mic').checked`), false);
    await sleep(50);
    assert.deepEqual(unhandled, []);
  } finally {
    process.off('unhandledRejection', note);
  }
});

test('a microphone grant the browser will not keep is said once; a kept one, or a browser that cannot say, is not', async () => {
  const once = await openPage({ permission: 'prompt' });
  assert.equal(once.stored.get('mic-ask-told'), '1');
  assert.notEqual(once.run('mic'), null);                // told, and still listening
  const kept = await openPage({ permission: 'granted' });
  assert.equal(kept.stored.has('mic-ask-told'), false);
  const silent = await openPage();
  assert.equal(silent.stored.has('mic-ask-told'), false);
});

// ---- talking to her while she works (server.py Session.hear) ----
test('cutting in on her voice while a tool runs stops her voice, not the work', async () => {
  const page = await openPage();
  // The stand-in server answers every message by itself; here the test plays the server.
  page.run(`$('opt-interrupt').checked = true; stops = [];
    ws.send = (raw) => { const m = JSON.parse(raw); if (m.type === 'stop') stops.push(m); };`);
  page.run(`sendUser('check the services')`);
  page.tell({ type: 'delta', text: 'Checking all of them now, this takes a while. ' });
  page.tell({ type: 'speak_now' });
  page.tell({ type: 'tool_start', id: 't1', name: 'system_status', args: {} });
  await page.quiet(450);               // her lead-in is sounding, the tool runs
  assert.equal(page.voices().length, 1);
  await page.speak(900, 'What time is it?');
  assert.equal(page.count('cut off'), 1, 'her voice stopped when you cut in');
  assert.deepEqual(JSON.parse(page.run('JSON.stringify(stops)')), [{ type: 'stop', voice: true }],
    'the server is told it was your voice, so it keeps the work going');
  assert.equal(page.run('busy'), true);
});

test('a message taken while she works is answered after the work, and both are said', async () => {
  const page = await openPage();
  page.run(`ws.send = () => {}`);      // the test plays the server
  page.run(`sendUser('check the services')`);
  page.tell({ type: 'tool_start', id: 't1', name: 'system_status', args: {} });
  page.run(`sendUser('what time is it?')`);
  page.tell({ type: 'queued', waiting: 1 });
  assert.equal(page.run('busy'), true);
  page.tell({ type: 'tool_result', id: 't1', ok: true, result: 'all up' });
  page.tell({ type: 'delta', text: '[happy] Everything is up. ' });
  page.tell({ type: 'segment_end' });
  page.tell({ type: 'done' });         // the work's own end: she is still busy with the message that waited
  assert.equal(page.run('busy'), true);
  page.tell({ type: 'delta', text: 'It is half past nine. ' });
  page.tell({ type: 'segment_end' });
  page.tell({ type: 'done' });
  assert.equal(page.run('busy'), false);
  await page.quiet(4500);
  assert.equal(page.voices().length, 2, 'the result of the work, then the answer');
  assert.equal(page.count('cut off'), 0);
});

// ---- web/poll.js, which her polling pages share ----
test('polling backs off while the server fails, and a lapsed sign-in goes to the sign-in page once', async () => {
  const load = (hostname) => {
    const waits = [], went = [];
    const context = vm.createContext({
      location: { hostname, replace: (to) => went.push(to) },
      setTimeout: (again, ms) => { waits.push(ms); context.next = again; },
    });
    context.window = context;
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'web', 'poll.js'), 'utf8'), context, { filename: 'poll.js' });
    return { poll: context.NovaPoll, waits, went, tick: () => context.next() };
  };
  const far = load('nova.example.com');
  const results = [false, false, false, false, undefined, true, false];   // failed x4, skipped, worked, failed
  far.poll.every(async () => results.shift(), 8000);
  while (results.length) await far.tick();
  assert.deepEqual(far.waits, [8000, 16000, 32000, 60000, 60000, 60000, 8000, 16000]);
  far.poll.seen({ status: 401 });
  assert.equal(await far.poll.json({ status: 401, json: async () => { throw new SyntaxError('<!doctype'); } }), undefined);
  assert.deepEqual(far.went, ['/login']);
  assert.deepEqual(await far.poll.json({ status: 200, json: async () => ({ ok: 1 }) }), { ok: 1 });
  const here = load('127.0.0.1');      // on this PC a 401 is about her local key: no sign-in page
  here.poll.seen({ status: 401 });
  assert.deepEqual(here.went, []);
});
