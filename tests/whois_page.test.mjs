// !whois typed to Nova on her page (web/app.js): it is answered by the
// server's /api/whois and shown as a note, and never reaches the language
// model. The functions are run as they are written in app.js.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../web/app.js', import.meta.url), 'utf8');
const start = page.indexOf('function whoisCommand(');
const end = page.indexOf('function sendUser(');
assert.ok(start > 0 && end > start, 'the !whois functions are in app.js');

function load(fetch) {
  const notes = [];
  const context = vm.createContext({
    fetch, encodeURIComponent,
    addNote: (text, kind, forMs) => { const el = { text, kind, forMs, style: {} }; notes.push(el); return el; },
  });
  const code = page.slice(start, end).replace(/\/\*\*[\s\S]*?\*\/\s*$/, '');      // not sendUser's own comment
  vm.runInContext(`${code}\nglobalThis.fns = { whoisCommand, showWhois };`, context);
  return { ...context.fns, notes };
}

test('only !whois (or !rdap) is taken as the command', () => {
  const { whoisCommand } = load();
  assert.equal(whoisCommand('!whois shitsta.in'), 'shitsta.in');
  assert.equal(whoisCommand('  !WhoIs   https://www.shitsta.in/x '), 'https://www.shitsta.in/x');
  assert.equal(whoisCommand('!rdap example.com'), 'example.com');
  assert.equal(whoisCommand('!whois'), '');
  assert.equal(whoisCommand('!whois a.com b.com'), 'a.com b.com');      // the server refuses it
  for (const text of ['who is shitsta.in', '!whoisthis example.com', 'try !whois example.com', '!who example.com', '!brief', '']) {
    assert.equal(whoisCommand(text), null, text);
  }
});

test('the composer hands the command to the lookup before anything is sent to her', () => {
  const submit = page.slice(page.indexOf("$('composer').addEventListener('submit'"));
  const command = submit.indexOf('whoisCommand(input.value)');
  assert.ok(command > 0 && command < submit.indexOf('sendUser(input.value)'));
});

test('the answer is shown as a multi-line note of plain text', async () => {
  const asked = [];
  const { showWhois, notes } = load(async (url) => {
    asked.push(url);
    return { ok: true, status: 200, json: async () => ({ text: 'shitsta.in expires on 2027-12-10 (372 days left).\nRegistrar: Gandi SAS\nUse `!whois DOMAIN`' }) };
  });
  await showWhois('shitsta.in');
  await showWhois('https://shitsta.in/a b?x=1&y#z');
  assert.deepEqual(asked, ['/api/whois?domain=shitsta.in', '/api/whois?domain=https%3A%2F%2Fshitsta.in%2Fa%20b%3Fx%3D1%26y%23z']);
  assert.equal(notes[0].text, 'shitsta.in expires on 2027-12-10 (372 days left).\nRegistrar: Gandi SAS\nUse !whois DOMAIN');
  assert.equal(notes[0].kind, 'notice');
  assert.equal(notes[0].style.whiteSpace, 'pre-line');
});

test('a server that fails or is gone is said in one line', async () => {
  const refused = load(async () => ({ ok: false, status: 401, json: async () => ({}) }));
  await refused.showWhois('shitsta.in');
  assert.equal(refused.notes[0].text, 'The registration lookup failed (HTTP 401).');
  const gone = load(async () => { throw new TypeError('Failed to fetch'); });
  await gone.showWhois('shitsta.in');
  assert.equal(gone.notes[0].text, 'The registration lookup failed: Nova did not answer.');
});
