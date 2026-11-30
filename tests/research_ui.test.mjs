import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.classList = {toggle() {}}; this.elements = {enabled: {}, at: {}, include_calendar: {}, provider: {}, selector: {}, target_type: {}}; }
  append(...items) { this.children.push(...items); } // DOM append deliberately returns undefined
  replaceChildren(...items) { this.children = items; }
  contains() { return false; }
  querySelectorAll() { return []; }
}

test('research page renders source cards and blocks executable source links', async () => {
  const elements = new Map();
  const document = {getElementById(id) { if (!elements.has(id)) elements.set(id, new Element('div')); return elements.get(id); }, createElement: tag => new Element(tag), querySelector: () => null};
  const state = {services: {internetdb: {ready: true}}, investigations: [], jobs: [], watches: [], alerts: [], briefings: [], schedules: []};
  const context = vm.createContext({document, URL, setInterval() {}, setTimeout() {}, fetch: async () => ({ok: true, json: async () => state})});
  vm.runInContext(fs.readFileSync(new URL('../web/research.js', import.meta.url), 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  const watch = elements.get('add-watch');
  assert.equal(watch.elements.selector.disabled, true);
  watch.elements.provider.value = 'webpage';
  watch.elements.provider.onchange();
  assert.equal(watch.elements.selector.disabled, false);
  assert.equal(watch.elements.target_type.value, 'url');
  const card = vm.runInContext(`card({id:'source-1',title:'<script>untrusted</script>',kind:'evidence',source_url:'https://example.com/report',excerpt:'Source excerpt',result:{status:'ok'}})`, context);
  assert.equal(card.children[0].textContent, '<script>untrusted</script>');
  const source = card.children.find(n => n.tagName === 'p' && n.children[0]?.tagName === 'a').children[0];
  assert.equal(source.href, 'https://example.com/report');
  assert.equal(source.rel, 'noopener noreferrer');
  const blocked = vm.runInContext(`link('javascript:alert(1)')`, context);
  assert.equal(blocked.tagName, 'span');
  assert.equal(blocked.textContent, 'Source unavailable');
  assert.equal(elements.get('message')?.textContent || '', '');
});

test('research shortcuts validate targets and keep private findings in DMs', () => {
  const source = fs.readFileSync(new URL('../discord/bridge.mjs', import.meta.url), 'utf8');
  const commands = source.slice(source.indexOf('const COMMANDS ='), source.indexOf('const HELP_GROUPS ='));
  const privateLookup = source.slice(source.indexOf('function privateLookup('), source.indexOf('/** Run lookup.py'));
  const lookupWords = source.slice(source.indexOf('function lookupWords('), source.indexOf('\nlet sherlockRunning'));
  const context = vm.createContext({});
  vm.runInContext(commands + '\n' + privateLookup + '\n' + lookupWords, context);
  for (const command of ['breaches', 'investigations', 'research', 'researchjob', 'briefing']) assert.equal(vm.runInContext(`privateLookup('${command}', '')`, context), true);
  assert.deepEqual(Array.from(vm.runInContext(`lookupWords('research','some registrar notes')`, context)), ['some registrar notes']);
  assert.deepEqual(Array.from(vm.runInContext(`lookupWords('vt','<https://example.com/path>')`, context)), ['https://example.com/path']);
  assert.equal(typeof vm.runInContext(`lookupWords('breaches','')`, context), 'string');
});
