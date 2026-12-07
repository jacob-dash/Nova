// She never starts a line over the owner: when they carry on talking after a
// pause, an answer that is ready waits, and is dropped unheard if what they
// said turns out to be more for her (discord/bridge.mjs speaker(), and the
// same rule on her page, web/app.js yourTurnOver()).
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const bridge = fs.readFileSync(path.join(ROOT, 'discord', 'bridge.mjs'), 'utf8');
const page = fs.readFileSync(path.join(ROOT, 'web', 'app.js'), 'utf8').replace(/\r\n/g, '\n');

function cut(source, from, to, what) {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${what} not found`);
  return source.slice(start, end);
}

const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));

function makeSpeaker(stillTalking, media) {
  const source = cut(bridge, 'const HOLD_MAX_MS = 6000;\nfunction speaker(', '\n// ----', 'speaker()');
  const logs = [];
  const build = new Function('log', 'seconds', `${source}\nreturn speaker;`);
  const nova = { voice: () => (async function* () { yield Buffer.from([1, 2]); yield Buffer.from([3, 4]); })() };
  return { say: build((...parts) => logs.push(parts.join(' ')), () => '0.0s')(nova, media, stillTalking), logs };
}

function fakeMedia(pending = 0) {
  const said = [];
  return { said, pending, say: (chunk) => said.push(chunk), emotion() {}, gesture() {} };
}

test('in a call she speaks at once when the owner is quiet', async () => {
  const media = fakeMedia();
  const { say } = makeSpeaker(() => false, media);
  await say('Hello.', 'happy', new AbortController().signal, () => {});
  assert.equal(media.said.length, 2);
});

test('in a call an answer waits while the owner is still talking, then is said', async () => {
  const media = fakeMedia();
  let talking = true;
  const { say, logs } = makeSpeaker(() => talking, media);
  const done = say('Hello.', 'happy', new AbortController().signal, () => {});
  await sleep(150);
  assert.equal(media.said.length, 0, 'she started over the owner');
  talking = false;
  await done;
  assert.equal(media.said.length, 2);
  assert.ok(logs.some((line) => line.includes('waited')), logs.join('\n'));
});

test('in a call an answer the owner talked past is dropped unheard', async () => {
  const media = fakeMedia();
  const turn = new AbortController();
  const { say, logs } = makeSpeaker(() => true, media);
  const done = say('Hello.', 'happy', turn.signal, () => {});
  await sleep(100);
  turn.abort();           // their next words arrived: a new reply replaces this one
  await done;
  assert.equal(media.said.length, 0);
  assert.ok(logs.some((line) => line.includes('dropped unheard')), logs.join('\n'));
});

test('in a call she is not paused mid-sentence by the owner making a sound', async () => {
  const media = fakeMedia(1.5);     // she has a second and a half still to say
  const { say } = makeSpeaker(() => true, media);
  await say('And another thing.', 'happy', new AbortController().signal, () => {});
  assert.equal(media.said.length, 2);
});

test('on her page a line waits while you are talking or being recognised, and no longer', async () => {
  const source = cut(page, 'const HOLD_MAX_MS = 6000;\nasync function yourTurnOver(', '\nfunction stopSpeaking()', 'yourTurnOver()');
  const state = { hearing: true, transcribing: 0, speechGen: 1 };
  const wait = new Function('state', `with (state) { ${source}\nreturn yourTurnOver; }`)(state);
  let over = false;
  const held = wait(1).then(() => { over = true; });
  await sleep(120);
  assert.equal(over, false, 'it did not wait for you');
  state.hearing = false; state.transcribing = 1;      // you stopped; your words are being worked out
  await sleep(120);
  assert.equal(over, false, 'it did not wait for your words');
  state.transcribing = 0;
  await held;
  // And a reply that was replaced meanwhile stops waiting at once.
  state.hearing = true;
  const replaced = wait(1);
  state.speechGen = 2;
  await replaced;
});
