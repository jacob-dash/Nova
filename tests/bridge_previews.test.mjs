import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

// Discord's servers fetch every link in a message to build its preview, so a link a web page talked her into
// writing would deliver its data with no tool running. nova-bridge posts with flag 4 (SUPPRESS_EMBEDS,
// discord/src/discord.rs `message`); bridge.mjs, the whole bridge where the Rust one is missing, must too.
const source = fs.readFileSync(new URL('../discord/bridge.mjs', import.meta.url), 'utf8');

test('post() sends without link previews and without pinging anyone', async () => {
  const start = source.indexOf('async function post(channel, text)');
  const context = vm.createContext({ pieces: (text) => [text] });
  vm.runInContext(`${source.slice(start, source.indexOf('\n}', start) + 2)}\nglobalThis.post = post;`, context);
  const sent = [];
  await context.post({ send: async (message) => sent.push(message) }, 'see https://example.test/?d=secret');
  assert.equal(sent.length, 1);
  assert.equal(sent[0].flags, 4);
  assert.equal(sent[0].allowedMentions.parse.length, 0);
});

test('every place that posts changing text does the same', () => {
  const sends = source.split('\n').filter((line) => /\.send\(\{.*\bcontent:/.test(line));
  assert.ok(sends.length >= 4);
  for (const line of sends) assert.match(line, /flags: 4\b/, line.trim());
});
