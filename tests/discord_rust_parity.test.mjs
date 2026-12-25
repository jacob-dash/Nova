import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

// The ! commands, reminders and the OK question exist twice: in
// discord/src/text.rs (nova-bridge, the bridge that normally runs) and in
// discord/bridge.mjs (the call helper, and the whole bridge where the Rust one
// is not built). This holds the two against each other, so a command added to
// one and forgotten in the other fails here. Build first: discord\build.bat.
const EXE = process.env.NOVA_BRIDGE_EXE
  || path.join(process.env.LOCALAPPDATA || os.homedir(), 'waifu', 'discord-bridge', 'nova-bridge.exe');
const built = fs.existsSync(EXE);

const source = fs.readFileSync(new URL('../discord/bridge.mjs', import.meta.url), 'utf8');
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));
const context = vm.createContext({});
vm.runInContext([
  'const OK_WAIT_MS = 5 * 60e3;',
  between('function describeCall(', '// ----------------------------------------------------------------- writing ----'),
  between('const YES =', '// ---------------------------------------------------------------- commands ----'),
  between('const COMMANDS =', 'let sherlockRunning ='),
  between('function imageWords(', '/** Make a picture:'),
  between('const UNIT_MS =', '/** A moment as Discord shows it'),
  'globalThis.js = { isDrop, dropWords, COMMANDS, commandIn, lookupWords, privateLookup, helpText, imageWords, parseReminder, parseDaily, dailyWords, okQuestion, YES, NO };',
].join('\n'), context);
const { js } = context;
const plain = (value) => JSON.parse(JSON.stringify(value ?? null));

/** Ask nova-bridge the same questions, all in one run. */
function rust(questions) {
  const run = spawnSync(EXE, ['--parity'], { input: questions.map((q) => JSON.stringify(q)).join('\n') + '\n', encoding: 'utf8', windowsHide: true });
  assert.equal(run.status, 0, run.stderr);
  const answers = run.stdout.trim().split(/\r?\n/).map((line) => JSON.parse(line));
  assert.equal(answers.length, questions.length);
  return answers;
}

const RESTS = ['', 'example.com', '<https://example.com/a?b=1>', 'NVDA 1M', 'a b c', 'tomorrow', 'week', '14', '99', 'nearby', 'NEARBY now',
  'bob GitHub,Reddit', 'https://github.com/o/r --no-commits', 'https://github.com/o/r --all', 'email test@example.com',
  '"C:\\Photos\\a b.jpg"', "'x'", 'O\'Connor --source idcrawl --limit 2', '(202) 555-0123 --region US', '0123456789abcdef', 'zz',
  '  spaced   out  words  ', 'one\ntwo', 'x'.repeat(600), '--submit https://example.com/i.png', 'example.com crtsh --screenshot'];

test('every command and alias is read the same way', { skip: !built && 'nova-bridge.exe is not built' }, () => {
  const texts = [];
  for (const alias of Object.keys(js.COMMANDS)) for (const rest of ['', ' x y', '\nmore']) texts.push(`!${alias}${rest}`);
  texts.push('!HELP', '!nonsense', 'hello !help', '! help', '!remind 20m a\nb', '!help   ', '!', '');
  // A command word may be hyphenated (!claude-usage); nothing else about a hyphen is a command.
  texts.push('!Claude-Usage', '!claude-usage\tnow', '!claude-', '!-limits', '!claude--usage', '!claude-usages', '!help-me', '!ip-geolocation 8.8.8.8',
    '!constructor', '!toString x');
  const answers = rust(texts.map((text) => ({ fn: 'command', text })));
  texts.forEach((text, i) => assert.deepEqual(answers[i], plain(js.commandIn(text)), text));
});

test('every command gives lookup.py the same arguments', { skip: !built && 'nova-bridge.exe is not built' }, () => {
  const names = [...new Set(Object.values(js.COMMANDS))].filter((name) => !['help', 'remind', 'reminders', 'unremind', 'daily', 'wakeup', 'image'].includes(name));
  const cases = names.flatMap((name) => RESTS.map((rest) => ({ name, rest: rest.trim() })));
  const words = rust(cases.map((c) => ({ fn: 'words', ...c })));
  const hidden = rust(cases.map((c) => ({ fn: 'private', ...c })));
  cases.forEach((c, i) => {
    // "tomorrow" is a date: both read the PC's clock, so only the shape is held equal across midnight.
    assert.deepEqual(words[i], plain(js.lookupWords(c.name, c.rest)), `!${c.name} ${c.rest}`);
    assert.equal(hidden[i], js.privateLookup(c.name, c.rest), `private: !${c.name} ${c.rest}`);
  });
});

test('!help lists the same lines', { skip: !built && 'nova-bridge.exe is not built' }, () => {
  // The Game group (Hytale lookups) is only in the Rust bridge, carried over for testing; it is not held to parity.
  const noGame = (text) => text.replace(/\*\*Game\*\*\n(?:`[^\n]*\n)*\n/, '');
  const [without, withCalls] = rust([{ fn: 'help', calls: false }, { fn: 'help', calls: true }]).map(noGame);
  assert.equal(without, js.helpText(false));
  assert.equal(withCalls, js.helpText(true));
});

test('reminders are read the same way', { skip: !built && 'nova-bridge.exe is not built' }, () => {
  const now = new Date(2026, 5, 10, 10, 0, 0).getTime();
  const texts = ['20m take the pizza out', 'me in 1h30m to call mom', '1 hour and 5 minutes, stretch', '15 check the oven', '20m', 'soon do it',
    '400d too far', '6:30pm leave for dinner', 'tomorrow 9am dentist', 'at 11 I have an interview', 'at 9 walk', '9:15am standup',
    '25:00 nothing', 'at 6 amx', '5 pizzas', 'at 5 pizzas', '123 x', '6:305 x', 'today 23:59 last call', 'tomorrow at 12 lunch',
    '12am midnight snack', '12pm noon', '0:30 half past', '13 o clock things', '1.5h that long', '90 secs quick', '2 days, 3 hrs and 10 mins trip',
    '10 minsk is a city', 'in 0s now', '5 se', '1d to that thing', 'at 7 a.m. wake', '7 P.M. dinner', 'tomorrow 9', '9', 'x'.repeat(40),
    `10m ${'long '.repeat(400)}`];
  const answers = rust(texts.map((text) => ({ fn: 'remind', text, now })));
  texts.forEach((text, i) => assert.deepEqual(answers[i], plain(js.parseReminder(text, now)), text));
});

test('daily reminders are read the same way', { skip: !built && 'nova-bridge.exe is not built' }, () => {
  const now = new Date(2026, 5, 10, 10, 0, 0).getTime();      // a Wednesday
  const friday = new Date(2026, 5, 12, 10, 0, 0).getTime();
  const texts = ['10am wake me up, i have to work', 'every day at 6:30pm take my pills', 'weekdays 7am', 'weekdays 7:30am leave for work',
    '7am weekdays get up', 'daily 9 stand up', 'each day at 23:59 bed', 'on workdays 6am alarm', 'me 8:15 a.m. to stretch', '10am', 'soon stretch',
    '13pm x', '25:00 x', '0:30 night', '12am midnight', '12pm lunch', 'at 5 pizzas', 'everyday 10 Wake up', `7am ${'long '.repeat(400)}`, ''];
  const cases = [];
  for (const at of [now, friday]) for (const wake of [false, true]) for (const text of texts) cases.push({ text, now: at, wake });
  const answers = rust(cases.map((c) => ({ fn: 'daily', ...c })));
  cases.forEach((c, i) => assert.deepEqual(answers[i], plain(js.parseDaily(c.text, c.now, c.wake)), `${c.text} (wake ${c.wake})`));
  const clocks = [[0, 0, false], [0, 5, true], [9, 30, false], [12, 0, true], [13, 7, false], [23, 59, true]];
  const said = rust(clocks.map(([hour, minute, weekdays]) => ({ fn: 'dailywords', hour, minute, weekdays })));
  clocks.forEach(([h, m, w], i) => assert.equal(said[i], js.dailyWords(h, m, w)));
});

test('pictures, answers and the OK question are read the same way', { skip: !built && 'nova-bridge.exe is not built' }, () => {
  const pictures = ['wide hd a street', 'square', 'tall low', 'landscape high a rainy neon street', 'draft portrait a cat', 'a fox', '', 'high high x'];
  const drawn = rust(pictures.map((text) => ({ fn: 'image', text })));
  pictures.forEach((text, i) => assert.deepEqual(drawn[i], plain(js.imageWords(text)), text));

  const said = ['yes', 'Y', 'Go ahead!', 'ok.', 'dont', "don't", 'no!!', 'yes please', 'maybe', '', 'STOP', 'do it'];
  const heard = rust(said.map((text) => ({ fn: 'yesno', text })));
  said.forEach((text, i) => assert.equal(heard[i], js.YES.test(text) ? true : js.NO.test(text) ? false : null, text));

  const calls = [
    [{ name: 'run_powershell', args: { command: 'Get-Date' } }, 'change files'],
    [{ name: 'write_file', args: { path: 'a.txt', content: 'one\n```\ntwo' } }, null],
    [{ name: 'open_url', args: { url: 'https://example.com', tabs: 2, flags: ['a'] } }, null],
    [{ name: 'run_powershell', args: { command: 'x'.repeat(1500) } }, 'take a while'],
    [{ name: 'nothing', args: {} }, null],
  ];
  const asked = rust(calls.map(([call, reason]) => ({ fn: 'question', call, reason })));
  calls.forEach(([call, reason], i) => assert.equal(asked[i], js.okQuestion(call, reason), call.name));
});

test('!drop is recognised and worded the same way', { skip: !built && 'nova-bridge.exe is not built' }, () => {
  const messages = ['!drop', '!Drop', ' !drop', '!drop ', '!drop it', 'drop', ''].flatMap((content) => [0, 19, 18, 7].flatMap((type) => [{ content, type, attachments: [] }, { content, type, attachments: [{}] }]));
  const seen = rust(messages.map((message) => ({ fn: 'drop', message })));
  messages.forEach((m, i) => assert.equal(seen[i], js.isDrop(m.content, m.attachments.length, m.type), JSON.stringify(m)));
  assert.equal(seen.filter(Boolean).length, 2);

  const topics = ['Relay of the /a/ thread matching "x" (4chan thread tracker).', 'Chat', '', undefined];
  const cases = topics.flatMap((topic) => [
    ...['no clear answer', 'it answered 503'].map((failed) => ({ failed, topic })),
    ...[{ tracked: false }, {}, { tracked: true, dropped: false, error: 'e' }, { tracked: true }, { tracked: true, dropped: true, channel_deleted: true },
      { tracked: true, dropped: true, channel_deleted: false, kept: 'k' }].map((answer) => ({ answer, topic })),
  ]);
  const said = rust(cases.map((c) => ({ fn: 'dropwords', ...c })));
  cases.forEach((c, i) => assert.equal(said[i], js.dropWords(c.answer, c.failed, c.topic), JSON.stringify(c)));
});
