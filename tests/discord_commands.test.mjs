import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import os from 'node:os';
import path from 'node:path';

// Evaluate the real command helpers without signing into Discord or starting Nova.
const source = fs.readFileSync(new URL('../discord/bridge.mjs', import.meta.url), 'utf8');
const context = vm.createContext({});
vm.runInContext(source.slice(source.indexOf('const COMMANDS ='), source.indexOf('let sherlockRunning =')) +
  '\nglobalThis.helpers = { commandIn, lookupWords, privateLookup, helpText, REGISTRY_PRIVATE };', context);
const { commandIn, lookupWords, privateLookup, helpText, REGISTRY_PRIVATE } = context.helpers;
const words = (name, rest) => JSON.parse(JSON.stringify(lookupWords(name, rest)));

test('people and phone commands preserve names, formatting and flags', () => {
  for (const [alias, name] of [['people', 'people'], ['peoplesearch', 'people'], ['idcrawl', 'idcrawl'],
    ['registryfinder', 'registryfinder'], ['findmypast', 'findmypast'], ['peoplesources', 'peoplesources'],
    ['phone', 'phone'], ['telephone', 'phone'], ['phoneinfo', 'phoneinfo']]) {
    assert.equal(commandIn(`!${alias} example`).name, name);
    assert.ok(helpText(false).includes(`!${name}`));
  }
  for (const [name, raw] of [['people', 'O\'Connor --source idcrawl --limit 2'],
    ['phone', '(202) 555-0123 --region US'], ['findmypast', 'Example "New York" 1900']]) {
    assert.deepEqual(words(name, raw), [raw]);
  }
});

test('discovery commands expose help and preserve selectors as data', () => {
  for (const name of ['emails', 'emailinfo', 'identity', 'harvest']) {
    assert.equal(commandIn(`!${name} example`).name, name);
    assert.ok(helpText(false).includes(`!${name}`));
    assert.equal(typeof lookupWords(name, ''), 'string');
  }
  assert.equal(commandIn('!theharvester example.com').name, 'harvest');
  assert.equal(commandIn('!osint email test@example.com'), null);
  assert.equal(commandIn('!bb someone').name, 'blackbird');
  assert.deepEqual(words('harvest', 'example.com crtsh,certspotter'), ['example.com', 'crtsh,certspotter']);
  assert.equal(typeof lookupWords('harvest', 'example.com crtsh --screenshot'), 'string');
  assert.equal(privateLookup('blackbird', 'test@example.com'), true);
});

test('hosts maps one domain and is not a private lookup', () => {
  assert.equal(commandIn('!hosts example.com').name, 'hosts');
  assert.equal(commandIn('!hostmap example.com').name, 'hosts');
  assert.ok(helpText(false).includes('!hosts'));
  assert.deepEqual(words('hosts', '<https://example.com>'), ['https://example.com']);
  assert.equal(typeof lookupWords('hosts', 'example.com extra'), 'string');
  assert.equal(privateLookup('hosts', 'example.com'), false);
});

test('private lookup is blocked in channels before lookup and selectors are omitted from logs', async () => {
  const sent = [], logs = [];
  let calls = 0;
  const runtime = vm.createContext({
    log: value => logs.push(value), privateLookup, REGISTRY_PRIVATE, pieces: text => [text], lookupWords,
    lookup: async () => { calls++; return 'candidate'; }, showTyping: () => () => {},
    sherlockRunning: false, recordSearchRunning: false, discoveryRunning: false,
  });
  const start = source.indexOf('  async function command({ name, rest }');
  const end = source.indexOf('  /** The owner wrote somewhere', start);
  vm.runInContext(source.slice(start, end) + '\nglobalThis.runCommand = command;', runtime);
  const channel = { send: async value => sent.push(value) };
  await runtime.runCommand({ name: 'blackbird', rest: 'private@example.com' }, channel, 'bot', true);
  assert.equal(calls, 0);
  assert.ok(sent[0].content.includes('our DM'));
  await runtime.runCommand({ name: 'blackbird', rest: 'private@example.com' }, channel, 'bot', false);
  assert.equal(calls, 1);
  assert.ok(logs.every(line => !line.includes('private@example.com')));
  runtime.discoveryRunning = true;
  await runtime.runCommand({ name: 'harvest', rest: 'example.com' }, channel, 'bot', false);
  assert.equal(calls, 1);
  assert.ok(sent.at(-1).content.includes('already running'));
});

test('public-record shortcuts preserve complete queries and options', () => {
  for (const [alias, name] of [['records', 'records'], ['record', 'records'], ['courts', 'courts'],
    ['recordsources', 'courts'], ['recordread', 'recordread'], ['readrecord', 'recordread']]) {
    assert.equal(commandIn(`!${alias} example`).name, name);
  }
  const raw = 'Brown v Board of Education 1954 --state "New York" --county "New York" --limit 2';
  assert.deepEqual(words('records', raw), [raw]);
  assert.deepEqual(words('courts', 'New York'), ['New York']);
  assert.deepEqual(words('recordread', '<https://example.gov/case> --start 6000'), ['<https://example.gov/case> --start 6000']);
  for (const name of ['records', 'courts', 'recordread']) {
    assert.ok(helpText(false).includes(`!${name}`));
    assert.equal(privateLookup(name, raw), false);
  }
});

test('expanded help fits Discord messages without dropping content', () => {
  vm.runInContext(source.slice(source.indexOf('const MESSAGE_ROOM ='), source.indexOf('/** Post text in a channel')) +
    '\nglobalThis.splitMessages = pieces;', context);
  for (const calls of [false, true]) {
    const messages = context.splitMessages(helpText(calls));
    assert.ok(messages.every(message => message.length <= 1900));
    assert.ok(messages.join('\n').includes('!recordread'));
    if (calls) assert.ok(messages.join('\n').includes('!hangup'));
  }
});

test('new commands and aliases route to lookups', () => {
  for (const [input, expected] of [['geoip', 'ip'], ['wireless', 'wifi'], ['webcam', 'webcam'], ['exif', 'metadata'], ['ghemails', 'github']]) {
    assert.equal(commandIn(`!${input}`).name, expected);
  }
  assert.equal(commandIn('!unknown'), null);
});

test('paths with spaces survive as a single argument', () => {
  assert.deepEqual(words('metadata', '"C:\\My Photos\\original.jpg"'), ['C:\\My Photos\\original.jpg']);
  assert.deepEqual(words('metadata', 'C:\\My Photos\\original.jpg'), ['C:\\My Photos\\original.jpg']);
  assert.equal(typeof lookupWords('metadata', ''), 'string');
});

test('options are validated rather than silently dropped', () => {
  assert.deepEqual(words('github', '<https://github.com/u/r> --no-commits'), ['https://github.com/u/r', '--no-commits']);
  assert.deepEqual(words('wifi', 'NEARBY'), ['nearby']);
  assert.deepEqual(words('ip', '::1'), ['::1']);
  for (const [name, rest] of [['github', 'https://github.com/u/r --bogus'], ['wifi', 'password'], ['webcam', 'record'], ['ip', 'one two']]) {
    assert.equal(typeof lookupWords(name, rest), 'string');
  }
});

test('!ipgeolocation takes exactly one address and is a public lookup', () => {
  const plainCommand = (text) => JSON.parse(JSON.stringify(commandIn(text)));
  assert.deepEqual(plainCommand('!ipgeolocation 192.99.92.129'), { name: 'ipgeolocation', rest: '192.99.92.129' });
  assert.deepEqual(plainCommand('!IPGeolocation   2001:4860:4860::8888  '), { name: 'ipgeolocation', rest: '2001:4860:4860::8888' });
  assert.deepEqual(words('ipgeolocation', '192.99.92.129'), ['192.99.92.129']);
  assert.deepEqual(words('ipgeolocation', '10.0.0.1'), ['10.0.0.1']);      // refused by lookup.py, with no lookup
  for (const rest of ['', '8.8.8.8 1.1.1.1']) assert.match(lookupWords('ipgeolocation', rest), /^Use `!ipgeolocation ADDRESS`/);
  assert.equal(privateLookup('ipgeolocation', '8.8.8.8'), false);
  assert.ok(helpText(false).includes('`!ipgeolocation ADDRESS`'));
});

test('!claude-usage, !claudeusage and !limits are one DM-only command without arguments', () => {
  for (const text of ['!claude-usage', '!claudeusage', '!limits', '!Claude-Usage', '!LIMITS  ']) {
    assert.deepEqual(JSON.parse(JSON.stringify(commandIn(text.trim()))), { name: 'claudeusage', rest: '' }, text);
  }
  assert.equal(commandIn('!claude-usage now').rest, 'now');
  // A hyphen joins letters only; anything else is still conversation, as are words Object itself has.
  for (const text of ['!claude-', '!-limits', '!claude--usage', '!claude-usages', '!help-me', '!constructor', '!toString', 'my !limits']) {
    assert.equal(commandIn(text), null, text);
  }
  assert.deepEqual(words('claudeusage', ''), []);
  assert.equal(lookupWords('claudeusage', 'now'), 'Use `!claude-usage` without arguments.');
  assert.equal(privateLookup('claudeusage', ''), true);
  const line = helpText(false).split('\n').find((l) => l.startsWith('`!claude-usage`'));
  assert.match(line, /5-hour and weekly/);
  assert.match(line, /`!limits`/);
  assert.ok(/^[\x20-\x7e]*$/.test(line), 'plain text, no emojis');
});

test('!whois takes exactly one name, as written, and is a public lookup', () => {
  const plainCommand = (text) => JSON.parse(JSON.stringify(commandIn(text)));
  assert.deepEqual(plainCommand('!whois shitsta.in'), { name: 'whois', rest: 'shitsta.in' });
  assert.deepEqual(plainCommand('!RDAP  example.com '), { name: 'whois', rest: 'example.com' });
  // lookup.py (app/whois.py) strips the scheme, path and www, and refuses what is not a domain.
  assert.deepEqual(words('whois', '<https://www.shitsta.in/x>'), ['https://www.shitsta.in/x']);
  assert.deepEqual(words('whois', 'not_a_domain'), ['not_a_domain']);
  for (const rest of ['', 'a.com b.com']) assert.equal(lookupWords('whois', rest), 'Use it like `!whois example.com`.');
  assert.equal(privateLookup('whois', 'shitsta.in'), false);
  assert.ok(helpText(false).includes('`!whois DOMAIN`'));
});

test('!animeadd and !animedel pass the title on as written and are not DM-only', () => {
  const plainCommand = (text) => JSON.parse(JSON.stringify(commandIn(text)));
  assert.deepEqual(plainCommand('!animeadd Secrets of the Silent Witch'), { name: 'animeadd', rest: 'Secrets of the Silent Witch' });
  assert.deepEqual(plainCommand('!animeremove #179966'), { name: 'animedel', rest: '#179966' });
  assert.deepEqual(plainCommand('!AnimeDel frieren'), { name: 'animedel', rest: 'frieren' });
  // lookup.py reads the trailing status word and the #ID.
  assert.deepEqual(words('animeadd', 'Frieren  watching'), ['Frieren', 'watching']);
  assert.deepEqual(words('animedel', '#179966'), ['#179966']);
  assert.match(lookupWords('animeadd', ''), /^Use it like `!animeadd Frieren`/);
  assert.match(lookupWords('animedel', ''), /^Use `!animedel TITLE`/);
  assert.match(lookupWords('animeadd', 'x'.repeat(301)), /^Use it like/);
  assert.equal(privateLookup('animeadd', 'Frieren'), false);
  assert.ok(helpText(false).includes('`!animeadd TITLE [STATUS]`') && helpText(false).includes('`!animedel TITLE`'));
});

test('PC details are restricted to DM and help documents each command', () => {
  for (const name of ['wifi', 'webcam', 'metadata']) assert.equal(privateLookup(name, 'anything'), true);
  assert.equal(privateLookup('ip', ''), true);
  assert.equal(privateLookup('ip', '8.8.8.8'), false);
  assert.equal(privateLookup('github', 'https://github.com/u/r'), false);
  for (const name of ['ip', 'wifi', 'webcam', 'metadata', 'github']) assert.ok(helpText(false).includes(`!${name}`));
  assert.ok(helpText(false).includes('DM only'));
});

test('shared-channel restriction runs before lookup and replies suppress mentions', async () => {
  const sent = [];
  let lookedUp = false;
  const runtime = vm.createContext({
    log() {}, privateLookup, REGISTRY_PRIVATE, pieces: text => [text],
    lookup: async () => { lookedUp = true; return '@everyone'; },
    lookupWords, showTyping: () => () => {},
    sherlockRunning: false,
  });
  const start = source.indexOf('  async function command({ name, rest }');
  const end = source.indexOf('  /** The owner wrote somewhere', start);
  vm.runInContext(source.slice(start, end) + '\nglobalThis.runCommand = command;', runtime);
  const channel = { send: async value => sent.push(value) };
  await runtime.runCommand({ name: 'metadata', rest: 'C:\\secret.docx' }, channel, 'bot', true);
  assert.equal(lookedUp, false);
  assert.ok(sent[0].content.includes('our DM'));
  await runtime.runCommand({ name: 'ip', rest: '8.8.8.8' }, channel, 'bot', true);
  assert.equal(lookedUp, true);
  assert.equal(sent[1].content, '@everyone');
  assert.equal(sent[1].allowedMentions.parse.length, 0);
});

test('current-message attachments reach metadata command in both routing paths', async () => {
  const received = [];
  const runtime = vm.createContext({ commandIn, isDocument: () => false, command: (...args) => received.push(args) });
  const start = source.indexOf('  function wroteElsewhere(');
  const end = source.indexOf('  /** The owner sent pictures', start);
  vm.runInContext(source.slice(start, end) + '\nglobalThis.routes = { wrote, wroteElsewhere };', runtime);
  const images = [{ url: 'https://cdn.discordapp.com/attachments/photo.jpg' }];
  runtime.routes.wrote({}, '!metadata', 'bot', images);
  runtime.routes.wroteElsewhere({}, '!exif', 'user', { shared: images });
  assert.equal(received[0][0].name, 'metadata');
  assert.deepEqual([...received[0][4]], images);
  assert.deepEqual([...received[1][4]], images);
});

test('documents past what Nova takes at once are left out, not the whole message', async () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'nova-documents-'));
  const runtime = vm.createContext({ WORK: directory, fs, path, Buffer, URL, AbortSignal, fetch: async (url) => new Response(Buffer.alloc(String(url).includes('big') ? 6 << 20 : 20, 65)) });
  const start = source.indexOf('const SHARED_DIR =');
  vm.runInContext(source.slice(start, source.indexOf('// ---- reminders.', start)) + '\nglobalThis.all = fetchAllShared;', runtime);
  const at = (name, size) => ({ url: `https://cdn.discordapp.com/${name}`, name, size });
  try {
    const four = await runtime.all(['a.txt', 'b.txt', 'c.txt', 'd.txt'].map((name) => at(name, 20)));
    assert.deepEqual([...four.names], ['a.txt', 'b.txt', 'c.txt']);
    assert.match(four.problems[0], /^file 4: I read 3 files at a time/);
    const heavy = await runtime.all([at('big1.pdf', 6 << 20), at('big2.pdf', 6 << 20)]);
    assert.deepEqual([...heavy.names], ['big1.pdf']);
    assert.match(heavy.problems[0], /^file 2: together they are too large/);
  } finally { fs.rmSync(directory, { recursive: true }); }
});

test('attachment metadata uses original bytes, reports errors, and removes temporary files', async () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'nova-metadata-'));
  // Original download bytes include metadata-like payload, which must never be re-encoded.
  const original = Buffer.concat([Buffer.from('89504e470d0a1a0a00000000', 'hex'), Buffer.from('original metadata')]);
  let downloads = 0, inspected = 0;
  const runtime = vm.createContext({
    WORK: directory, fs, path, Buffer, URL, AbortSignal,
    fetch: async () => { downloads++; return new Response(original); },
    lookup: async (name, [file]) => {
      inspected++;
      assert.equal(name, 'metadata');
      assert.deepEqual(fs.readFileSync(file), original);
      if (inspected === 2) throw new Error('reader failure');
      return JSON.stringify({ path: file, author: 'Sample author' });
    },
  });
  const start = source.indexOf('const SHARED_DIR =');
  const end = source.indexOf('// ---- reminders.', start);
  vm.runInContext(source.slice(start, end) + '\nglobalThis.inspect = attachmentMetadata;', runtime);
  try {
    const result = await runtime.inspect([
      { url: 'https://cdn.discordapp.com/a.png', size: original.length },
      { url: 'https://cdn.discordapp.com/b.png', size: original.length },
      { url: 'https://example.com/c.png', size: 1 },
    ]);
    assert.equal(downloads, 2);
    assert.equal(inspected, 2);
    assert.ok(result.includes('Sample author'));
    assert.ok(result.includes('metadata inspection failed'));
    assert.ok(result.includes('not on Discord'));
    assert.ok(result.includes('Discord may strip metadata'));
    assert.ok(!result.includes(directory));
    assert.deepEqual(fs.readdirSync(path.join(directory, 'shared')), []);
  } finally {
    fs.rmdirSync(path.join(directory, 'shared'));
    fs.rmdirSync(directory);
  }
});

test('metadata attachment command bypasses path usage and stays DM-only', async () => {
  const sent = [], received = [];
  const runtime = vm.createContext({
    log() {}, privateLookup, REGISTRY_PRIVATE, pieces: text => [text], lookupWords,
    showTyping: () => () => {},
    attachmentMetadata: async attachments => { received.push(attachments); return 'EXIF Author: sample'; },
  });
  const start = source.indexOf('  async function command({ name, rest }');
  const end = source.indexOf('  /** The owner wrote somewhere', start);
  vm.runInContext(source.slice(start, end) + '\nglobalThis.run = command;', runtime);
  const images = [{ url: 'https://cdn.discordapp.com/photo.jpg' }];
  const channel = { send: async value => sent.push(value) };
  await runtime.run({ name: 'metadata', rest: '' }, channel, 'bot', false, images);
  assert.equal(received[0], images);
  assert.ok(sent[0].content.includes('EXIF Author'));
  await runtime.run({ name: 'metadata', rest: '' }, channel, 'bot', true, images);
  assert.equal(received.length, 1);
  assert.ok(sent[1].content.includes('our DM'));
});

test('source research commands preserve options and stay owner DM only', () => {
  for (const name of ['wayback', 'pagecapture', 'pagewatch', 'company', 'reverse']) {
    assert.equal(commandIn(`!${name}`).name, name);
    assert.ok(helpText(false).includes(`!${name}`));
    assert.equal(privateLookup(name, ''), true);
  }
  const selector = 'create 0000000000000000 <https://example.com/pricing> --selector "#main > .pricing"';
  assert.deepEqual(words('pagewatch', selector), [selector]);
  assert.deepEqual(words('wayback', 'compare <https://example.com> 2020-01-01 2022-01-01'),
    ['compare <https://example.com> 2020-01-01 2022-01-01']);
});

test('reverse image attachment is submitted only with an explicit DM command', async () => {
  const sent = [], uploaded = [], lookups = [];
  const runtime = vm.createContext({
    log() {}, privateLookup, REGISTRY_PRIVATE, pieces: text => [text], lookupWords, showTyping: () => () => {},
    attachmentReverse: async (images, rest) => { uploaded.push([images, rest]); return 'match'; },
    lookup: async (name, words) => { lookups.push([name, words]); return 'manual links'; },
  });
  const start = source.indexOf('  async function command({ name, rest }');
  const end = source.indexOf('  /** The owner wrote somewhere', start);
  vm.runInContext(source.slice(start, end) + '\nglobalThis.run = command;', runtime);
  const image = [{ url: 'https://cdn.discordapp.com/photo.jpg' }];
  const channel = { send: async value => sent.push(value) };
  await runtime.run({ name: 'reverse', rest: '' }, channel, 'bot', false, image);
  await runtime.run({ name: 'reverse', rest: '--submit' }, channel, 'bot', true, image);
  assert.equal(lookups.length, 1);
  assert.equal(uploaded.length, 0);
  assert.match(sent[1].content, /our DM/);
  await runtime.run({ name: 'reverse', rest: '--submit' }, channel, 'bot', false, image);
  assert.equal(uploaded.length, 1);
  assert.equal(uploaded[0][0], image);
  assert.equal(sent[2].allowedMentions.parse.length, 0);
});

test('PDF, DOCX, log and text attachments are taken beside pictures, anything else is left', () => {
  const from = source.indexOf('const SHARED_NAME ='), to = source.indexOf('/** What a file really is, by its first bytes');
  const box = vm.createContext({ URL, path });
  vm.runInContext(source.slice(from, to) + '\nglobalThis.out = { sharedIn, isDocument, mostBytes, DOCUMENT_BYTES };', box);
  const { sharedIn, isDocument, mostBytes, DOCUMENT_BYTES } = box.out;
  const names = ['a.PNG', 'report.pdf', 'b.docx', 'app.log', 'app.log.2', 'message.txt', 'readme.md', 'x.zip', 'y.exe', 'old.doc'];
  const shared = sharedIn({ attachments: new Map(names.map((name, i) => [i, { url: `https://cdn.discordapp.com/attachments/1/2/${name}?ex=1`, name, size: 5 }])) });
  assert.deepEqual([...shared].map((s) => [s.name, isDocument(s)]).flat(), ['a.PNG', false, 'report.pdf', true, 'b.docx', true,
    'app.log', true, 'app.log.2', true, 'message.txt', true, 'readme.md', true]);
  assert.equal(mostBytes(shared[1]), DOCUMENT_BYTES);
});
