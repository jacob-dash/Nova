import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { voiceDecision } from '../discord/voice-policy.mjs';

test('rejects mixed turns even with a passing whole-clip score', () => {
  assert.equal(voiceDecision({ score: .8, seconds: 5, window_scores: [.8, .8, .2] }, .5), 'mixed or uncertain voices');
  assert.equal(voiceDecision({ score: .8, seconds: 5, window_scores: [.8, .8, .8] }, .5), null);
});

test('rejects missing evidence, nonfinite scores and uncertain short answers', () => {
  for (const result of [{}, { score: NaN, seconds: 2, window_scores: [.8] },
    { score: .8, seconds: 2, window_scores: [] }]) assert.ok(voiceDecision(result, .5));
  assert.equal(voiceDecision({ score: .55, seconds: .9, window_scores: [.55] }, .5), 'not your voice');
  assert.equal(voiceDecision({ score: .7, seconds: .9, window_scores: [.7] }, .5), null);
});

test('bridge verifies before transcription and forwards delivery only on accepted turns', async () => {
  const source = fs.readFileSync(new URL('../discord/bridge.mjs', import.meta.url), 'utf8');
  let enrolled = true, recognised = 0;
  const ctx = vm.createContext({ fs: { existsSync: () => enrolled }, VOICE_FILE: 'unused',
    on: (_, fallback) => fallback, VOICE_MATCH: .5, voiceDecision, Buffer });
  vm.runInContext(source.slice(source.indexOf('class OwnerVoice {'), source.indexOf('// ------------------------------------------------------------------- media')) + '\nglobalThis.OwnerVoice = OwnerVoice;', ctx);
  const owner = new ctx.OwnerVoice();
  const recognize = async () => { recognised++; return 'hello'; };
  owner.ask = async () => ({ score: .8, seconds: 4, window_scores: [.8, .2] });
  assert.ok((await owner.hear(Buffer.alloc(0), recognize)).dropped);
  assert.equal(recognised, 0);
  owner.ask = async () => ({ score: .8, seconds: 4, window_scores: [.8, .8], delivery: { pitch_movement: 'varied' } });
  const heard = await owner.hear(Buffer.alloc(0), recognize);
  assert.equal(heard.text, 'hello');
  assert.equal(heard.delivery.pitch_movement, 'varied');
  enrolled = false;
  assert.match((await owner.hear(Buffer.alloc(0), recognize)).dropped, /learning/);
  assert.equal(recognised, 1);
});

test('automatic learning starts without a command, preserves saved profiles, and respects call end', async () => {
  const source = fs.readFileSync(new URL('../discord/bridge.mjs', import.meta.url), 'utf8');
  let enrolled = false, starts = 0;
  const messages = [];
  const ctx = vm.createContext({ fs: { existsSync: () => enrolled }, VOICE_FILE: 'unused',
    on: (_, fallback) => fallback });
  vm.runInContext(source.slice(source.indexOf('class OwnerVoice {'), source.indexOf('// ------------------------------------------------------------------- media')) + '\nglobalThis.OwnerVoice = OwnerVoice;', ctx);
  const owner = new ctx.OwnerVoice();
  owner.ready = true;
  owner.enrol = async () => { starts++; return 'Learning your voice'; };
  const channel = { send: async (note) => messages.push(note) };
  assert.equal(await owner.autoLearn(channel), true);
  assert.equal(starts, 1);
  assert.equal(messages.length, 1);
  enrolled = true;
  assert.equal(await owner.autoLearn(channel), false);
  enrolled = false;
  assert.equal(await owner.autoLearn(channel, () => false), false);
  owner.enrolment = {};
  assert.equal(await owner.autoLearn(channel), false);
  assert.equal(starts, 1);
});
