import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import vm from 'node:vm';

// The bridge's real !sherlock queue and outbox code, without Discord or Sherlock.
const source = fs.readFileSync(new URL('../discord/bridge.mjs', import.meta.url), 'utf8');
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `bridge.mjs no longer has: ${from}`);
  return source.slice(start, end);
};

test('!sherlock lookups queue, run one at a time and each posts when it is done', async () => {
  const sent = [], started = [], release = {};
  let running = 0, most = 0;
  const runtime = vm.createContext({
    log() {}, pieces: (text) => [text], showTyping: () => () => {},
    sendSherlockReport: async (channel, answer) => answer,
    lookup: async (what, words) => {
      started.push(words[0]);
      most = Math.max(most, ++running);
      await new Promise((ok) => { release[words[0]] = ok; });
      running--;
      if (words[0] === 'broken') throw new Error('lookup blew up');
      return `found ${words[0]} @everyone`;
    },
  });
  vm.runInContext(between('let sherlockRunning =', 'let recordSearchRunning =') +
    '\nglobalThis.queue = { queueSherlock, drained: () => sherlockDrained };', runtime);
  const channel = { send: async (message) => sent.push(message) };
  const tick = () => new Promise((ok) => setTimeout(ok, 5));

  assert.equal(runtime.queue.queueSherlock(['alpha', ''], channel), null);     // starts at once
  assert.match(runtime.queue.queueSherlock(['broken', ''], channel), /with 1 ahead/);
  assert.match(runtime.queue.queueSherlock(['gamma', 'GitHub'], channel), /with 2 ahead/);
  await tick();
  assert.deepEqual(started, ['alpha']);
  release.alpha();
  await tick();
  assert.equal(sent.length, 1);                 // posted before the others have run
  assert.equal(sent[0].content, 'found alpha @everyone');
  assert.equal(sent[0].allowedMentions.parse.length, 0);
  assert.deepEqual(started, ['alpha', 'broken']);
  release.broken();                             // one failure does not stop the queue
  await tick();
  release.gamma();
  await runtime.queue.drained();
  assert.deepEqual(sent.map((message) => message.content), ['found alpha @everyone', 'found gamma @everyone']);
  assert.equal(most, 1);
  assert.equal(runtime.queue.queueSherlock(['delta', ''], channel), null);     // idle again
  await tick();
  release.delta();
  await runtime.queue.drained();
  assert.equal(sent.length, 3);
});

test('results Nova queued over Discord are posted from the outbox in order, then cleared', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'nova-sherlock-'));
  const outbox = path.join(root, 'data', 'sherlock', 'outbox');
  fs.mkdirSync(outbox, { recursive: true });
  const write = (id, text) => fs.writeFileSync(path.join(outbox, `job-${id}.json`), JSON.stringify({ id, text }));
  write(10, 'Sherlock lookup #10 finished: \'b\'.\nReport: C:\\x\\b.txt');
  write(9, 'Sherlock lookup #9 finished: \'a\'.');
  fs.writeFileSync(path.join(outbox, 'job-11.tmp'), '{"half');       // still being written
  const sent = [], timers = [];
  let channel = null;
  const runtime = vm.createContext({
    ROOT: root, fs, path, test: false, helper: null, log() {}, ring() {},
    setInterval: (fn, ms) => timers.push([fn.name, ms]),
    ownerChannel: async () => channel,
    sendSherlockReport: async (where, answer) => answer.replace(/^Report: .+$/m, 'Full report attached.'),
    postLookup: async (where, text) => { await where.send(text); },
  });
  vm.runInContext(between('  // ---- Sherlock lookups she was asked for over Discord.', '  // Pictures the owner shared that outlived') +
    '\nglobalThis.handOver = handOverSherlock;', runtime);
  try {
    assert.deepEqual(timers, [['handOverSherlock', 5000], ['handOverMessages', 5000]]);
    await runtime.handOver();                   // not signed in: nothing posted, nothing lost
    assert.equal(fs.readdirSync(outbox).length, 3);
    channel = { send: async (text) => sent.push(text) };
    await runtime.handOver();
    assert.deepEqual(sent, ['Sherlock lookup #9 finished: \'a\'.', 'Sherlock lookup #10 finished: \'b\'.\nFull report attached.']);
    assert.deepEqual(fs.readdirSync(outbox), ['job-11.tmp']);
    channel = { send: async () => { throw new Error('Discord is down'); } };
    write(12, 'Sherlock lookup #12 finished.');
    await runtime.handOver();                   // could not post: kept for the next look
    assert.ok(fs.existsSync(path.join(outbox, 'job-12.json')));
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('messages Nova left for the DM (phone alerts, agent follow-ups) post in number order, then clear', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'nova-outbox-'));
  const outbox = path.join(root, 'data', 'discord', 'outbox');
  fs.mkdirSync(outbox, { recursive: true });
  const write = (n, text) => fs.writeFileSync(path.join(outbox, `msg-${n}.json`), JSON.stringify({ text, kind: 'alert' }));
  write('1796631787318002', 'second');
  write('1796631787318001', 'first');
  write('999', 'oldest');
  fs.writeFileSync(path.join(outbox, 'msg-5.tmp'), '{"half');
  const sent = [];
  let channel = null;
  const runtime = vm.createContext({
    ROOT: root, fs, path, test: false, helper: null, log() {}, ring() {}, BigInt,
    setInterval() {}, ownerChannel: async () => channel,
    post: async (where, text) => { await where.send(text); },
  });
  // The list of files already posted is defined with the Sherlock outbox, above the part run here.
  vm.runInContext(between('  const sentFiles = new Set();', '  let handing = false;') +
    between('  // ---- Messages Nova left for the owner', '  // Pictures the owner shared that outlived') +
    '\nglobalThis.handOver = handOverMessages;', runtime);
  try {
    await runtime.handOver();                   // not signed in: nothing lost
    assert.equal(fs.readdirSync(outbox).length, 4);
    channel = { send: async (text) => sent.push(text) };
    await runtime.handOver();
    assert.deepEqual(sent, ['oldest', 'first', 'second']);
    assert.deepEqual(fs.readdirSync(outbox), ['msg-5.tmp']);
    channel = { send: async () => { throw new Error('Discord is down'); } };
    write('7', 'later');
    await runtime.handOver();
    assert.ok(fs.existsSync(path.join(outbox, 'msg-7.json')));
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
