// status.spherein.space's Other PCs panel (web/status/status.js renderPcs), drawn into a fake DOM.
// Run: node --test tests/status_pcs_ui.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class Element {
  constructor(tag) {
    this.tagName = tag; this.children = []; this._text = ''; this.attrs = {}; this.hidden = false;
    this.clientWidth = 900; this.clientHeight = 300; this.style = {setProperty() {}};
    const own = new Set();
    this.classList = {add: c => own.add(c), remove: c => own.delete(c), contains: c => own.has(c), toggle: (c, on) => on ? own.add(c) : own.delete(c)};
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map(c => typeof c === 'string' ? c : c.textContent).join(''); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this._text = ''; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener() {}
  getBoundingClientRect() { return {left: 0, top: 0, width: 900, height: 300}; }
  closest() { return null; }
  find(pred) { return [this, ...this.children.filter(c => typeof c !== 'string').flatMap(c => c.find(pred))].filter(pred); }
}

const T = 1_000_000_200;
const snapshot = {time: T, bucket_seconds: 300, window_seconds: 86400,
  apps: [{id: 'nova', name: 'Nova', status: 'up', latency_ms: 2}, {id: 'pc-omen', name: 'OMEN', status: 'degraded', detail: 'Low disk space'}],
  groups: [{id: 'nova', name: 'Nova', members: ['nova']}, {id: 'pcs', name: 'Other PCs', members: ['pc-omen'], color: '#4fb39a'}],
  series: {}};
const step = 300, start = Math.floor(T / step) * step;
const pcsView = {time: T, step, window_seconds: 86400, stale_seconds: 180,
  total: {reporting: 1, cores: 16, cpu_cores_busy: 6.8, mem_used_mb: 9000, mem_total_mb: 16000, vram_used_mb: 2000, vram_total_mb: 8000, disk_free_mb: 50, disk_total_mb: 1000},
  pcs: [
    {id: 'pc-omen', name: 'OMEN', fresh: true, age_seconds: 20, cpu_percent: 42.5, cores: 16, mem_used_mb: 9000, mem_total_mb: 16000,
     uptime_seconds: 7200, gpus: [{util_percent: 30, vram_used_mb: 2000, vram_total_mb: 8000}], disks: [{drive: 'C', free_mb: 50, total_mb: 1000}],
     rows: [[start - 600, 40, 8900, 20], [start - 300, 41, 8950, null], [start, 42.5, 9000, 30]]},
    {id: 'pc-laptop', name: 'Laptop', fresh: false, age_seconds: 4000, cpu_percent: 3, cores: null, mem_used_mb: 3000, mem_total_mb: 8000,
     uptime_seconds: null, gpus: [], disks: [], rows: []}]};

function load(answers) {
  const byId = {};
  for (const id of ['overall', 'groups', 'latency-legend', 'latency-chart', 'resources', 'res-pc', 'res-legend', 'cpu-now', 'mem-now',
    'cpu-chart', 'mem-chart', 'tip', 'pcs', 'pcs-total', 'pcs-table', 'pcs-legend', 'pcs-cpu-chart', 'pcs-mem-chart', 'pcs-mem-now']) byId[id] = new Element('div');
  byId.pcs.hidden = true;
  const document = {
    getElementById: id => byId[id], createElement: t => new Element(t), createElementNS: (_, t) => new Element(t),
    documentElement: new Element('html'), addEventListener() {}, hidden: false, title: '', body: new Element('body')};
  const window = {matchMedia: () => ({matches: false}), addEventListener() {}, innerWidth: 1200, innerHeight: 800};
  window.parent = window;
  const ctx = {document, window, location: {search: ''}, getComputedStyle: () => ({fontSize: '13px'}), requestAnimationFrame() {},
    cancelAnimationFrame() {}, setTimeout: (fn, ms) => 0, clearTimeout() {}, AbortSignal, URLSearchParams, console, Date, Math, Number, JSON, Map, Set, Promise,
    fetch: async url => {
      const body = answers[url];
      if (body === undefined) return {ok: false, status: 404, json: async () => ({})};
      return {ok: true, status: 200, json: async () => body};
    }};
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(new URL('../web/status/status.js', import.meta.url), 'utf8'), ctx);
  return byId;
}

const settle = () => new Promise(r => setTimeout(r, 20));

test('the panel shows each PC, its state and the totals', async () => {
  const dom = load({'/status/api': snapshot, '/status/api/pcs': pcsView});
  await settle();
  assert.equal(dom.pcs.hidden, false);
  const rows = dom['pcs-table'].children;
  assert.equal(rows.length, 3);                                     // header + 2 PCs
  assert.match(rows[1].textContent, /OMEN/);
  assert.equal(rows[1].find(n => n.tagName === 'img' && n.attrs.src === 'status/pc.svg').length, 1);
  assert.match(rows[1].textContent, /C: low/);
  assert.match(rows[2].textContent, /last report 67 min ago/);
  assert.match(dom['pcs-total'].textContent, /1 of 2 reporting/);
  assert.match(dom['pcs-total'].textContent, /CPU 6\.8 of 16 cores/);
  assert.ok(dom['pcs-cpu-chart'].find(n => n.tagName === 'path' && n.attrs.class === 'series').length >= 1);
  assert.ok(dom['pcs-mem-chart'].find(n => n.tagName === 'path' && n.attrs.class === 'band').length >= 1);
  assert.match(dom.groups.textContent, /Other PCs/);
});

test('no PCs, or a server without the route: the panel stays hidden', async () => {
  let dom = load({'/status/api': snapshot});
  await settle();
  assert.equal(dom.pcs.hidden, true);
  dom = load({'/status/api': snapshot, '/status/api/pcs': {...pcsView, pcs: []}});
  await settle();
  assert.equal(dom.pcs.hidden, true);
});
