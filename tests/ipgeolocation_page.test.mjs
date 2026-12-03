// !ipgeolocation typed to Nova on her page (web/app.js): it is answered by
// the server's /api/ipgeolocation and shown as a note, and never reaches the
// language model. The two functions are run as they are written in app.js.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../web/app.js', import.meta.url), 'utf8');
const start = page.indexOf('function ipGeolocationCommand(');
const end = page.indexOf('function sendUser(');
assert.ok(start > 0 && end > start, 'the !ipgeolocation functions are in app.js');

function load(fetch) {
  const notes = [];
  const context = vm.createContext({
    fetch, encodeURIComponent,
    addNote: (text, kind, forMs) => { const el = { text, kind, forMs, style: {} }; notes.push(el); return el; },
  });
  const code = page.slice(start, end).replace(/\/\*\*[\s\S]*?\*\/\s*$/, '');      // not sendUser's own comment
  vm.runInContext(`${code}\nglobalThis.fns = { ipGeolocationCommand, showIpGeolocation };`, context);
  return { ...context.fns, notes };
}

test('only !ipgeolocation is taken as the command', () => {
  const { ipGeolocationCommand } = load();
  assert.equal(ipGeolocationCommand('!ipgeolocation 192.99.92.129'), '192.99.92.129');
  assert.equal(ipGeolocationCommand('  !IPGeolocation   2001:4860:4860::8888 '), '2001:4860:4860::8888');
  assert.equal(ipGeolocationCommand('!ipgeolocation'), '');
  assert.equal(ipGeolocationCommand('!ipgeolocation 8.8.8.8 1.1.1.1'), '8.8.8.8 1.1.1.1');      // the server refuses it
  for (const text of ['where is 8.8.8.8', '!ipgeolocations 8.8.8.8', 'try !ipgeolocation 8.8.8.8', '!ip 8.8.8.8', '!brief', '']) {
    assert.equal(ipGeolocationCommand(text), null, text);
  }
});

test('the composer hands the command to the lookup before anything is sent to her', () => {
  const submit = page.slice(page.indexOf("$('composer').addEventListener('submit'"));
  const command = submit.indexOf('ipGeolocationCommand(input.value)');
  assert.ok(command > 0 && command < submit.indexOf('sendUser(input.value)'));
});

test('the answer is shown as a multi-line note of plain text', async () => {
  const asked = [];
  const { showIpGeolocation, notes } = load(async (url) => {
    asked.push(url);
    return { ok: true, status: 200, json: async () => ({ text: 'IP geolocation for 192.99.92.129 (IPv4)\nCountry: Canada (CA)\nUse `!ipgeolocation ADDRESS`' }) };
  });
  await showIpGeolocation('192.99.92.129');
  await showIpGeolocation('2001:4860:4860::8888 &x=1#');
  assert.deepEqual(asked, ['/api/ipgeolocation?ip=192.99.92.129', '/api/ipgeolocation?ip=2001%3A4860%3A4860%3A%3A8888%20%26x%3D1%23']);
  assert.equal(notes[0].text, 'IP geolocation for 192.99.92.129 (IPv4)\nCountry: Canada (CA)\nUse !ipgeolocation ADDRESS');
  assert.equal(notes[0].kind, 'notice');
  assert.equal(notes[0].style.whiteSpace, 'pre-line');
});

test('a server that fails or is gone is said in one line', async () => {
  const refused = load(async () => ({ ok: false, status: 401, json: async () => ({}) }));
  await refused.showIpGeolocation('8.8.8.8');
  assert.equal(refused.notes[0].text, 'The IP lookup failed (HTTP 401).');
  const gone = load(async () => { throw new TypeError('Failed to fetch'); });
  await gone.showIpGeolocation('8.8.8.8');
  assert.equal(gone.notes[0].text, 'The IP lookup failed: Nova did not answer.');
});
