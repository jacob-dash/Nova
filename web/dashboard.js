// Live monitor for NewsMap, MarketWall, Nova, StreamWall and the game link. Polls the local
// read-only /api/dashboard every 5 s; history is 24 h of 5-minute buckets kept
// by Nova (see app/dashboard.py). No controls: it is always live.
'use strict';
const APPS = ['newsmap', 'marketwall', 'nova', 'streamwall', 'hytale'];
const NAMES = {newsmap: 'NewsMap', marketwall: 'MarketWall', nova: 'Nova', streamwall: 'StreamWall', hytale: 'Hytale'};
const STATUS = {up: 'Up', degraded: 'Degraded', down: 'Down', unknown: 'Unknown'};
const SVG = 'http://www.w3.org/2000/svg';
const $ = id => document.getElementById(id);
const state = {data: null, failed: false};

function el(tag, attrs = {}, ...kids) {
  const node = tag.startsWith('svg:') ? document.createElementNS(SVG, tag.slice(4)) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null) continue;
    if (k === 'text') node.textContent = v;
    else if (k === 'class') node.setAttribute('class', v);
    else if (k === 'style') for (const [p, val] of Object.entries(v)) node.style.setProperty(p, val);
    else node.setAttribute(k, v);
  }
  node.append(...kids.filter(k => k != null));
  return node;
}
const num = v => typeof v === 'number' && Number.isFinite(v);
const color = id => `var(--${id})`;
function compact(v) {
  if (!num(v)) return '-';
  const a = Math.abs(v);
  return a >= 1e9 ? (v / 1e9).toFixed(1) + 'B' : a >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : a >= 1e4 ? (v / 1e3).toFixed(0) + 'k' : a >= 1e3 ? (v / 1e3).toFixed(1) + 'k' : String(Math.round(v));
}
function duration(s) {
  if (!num(s)) return '-';
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}
const ms = v => num(v) ? (v >= 100 ? Math.round(v) : v.toFixed(1)) : '-';
const clock = t => new Date(t * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const pct = v => num(v) ? (v >= 99.995 ? '100%' : v.toFixed(2) + '%') : '-';
function signed(v) { return num(v) ? (v > 0 ? '+' : '') + v.toFixed(2) + '%' : '-'; }

// Three tile stats per app: [value, label].
function stats(app) {
  const m = app.metrics || {}, d = app.data || {};
  if (app.id === 'newsmap') return [[compact(m.events_24h ?? m.events), 'events 24h'], [compact(m.queued), 'queued'], [d.triage || '-', 'triage']];
  if (app.id === 'marketwall') return [[num(m.priced) ? `${m.priced}/${m.tracked}` : '-', 'priced'], [signed(m.average_change), 'avg change'],
    [num(m.advancing) ? `${m.advancing} / ${m.declining}` : '-', 'up / down']];
  if (app.id === 'hytale') return [[m.mode || '-', 'connection'], [num(m.online) ? String(m.online) : '-', 'online'], [duration(m.connected_seconds), 'connected']];
  if (app.id === 'nova') return [[compact(m.calls_today), 'calls today'], [compact(m.tokens_today), 'tokens today'], [duration(m.uptime_seconds), 'uptime']];
  return [[num(m.live) ? `${m.live}/${m.capacity}` : num(m.filled) ? `${m.filled}/${m.capacity}` : '-', num(m.live) ? 'live' : 'filled'],
    [compact(m.topics), 'topics'], [app.status === 'up' ? (d.auto ? 'auto' : 'manual') : '-', 'mode']];
}

function uptime(rows) {
  let up = 0, n = 0;
  for (const r of rows || []) { up += r[1] + r[2] * 0.5; n += r[1] + r[2] + r[3]; }
  return n ? up / n * 100 : null;
}
const bucketStatus = r => !r ? 'neutral' : r[3] ? 'down' : r[2] ? 'degraded' : r[1] ? 'up' : 'neutral';

function renderTiles(apps, series) {
  $('app-cards').replaceChildren(...APPS.map(id => {
    const app = apps.find(a => a.id === id) || {id, status: 'unknown', metrics: {}, data: {}};
    const status = state.failed ? 'unknown' : app.status;
    return el('article', {class: `tile ${status}`, style: {'--c': color(id)}},
      el('div', {class: 'tile-top'}, el('i', {class: 'dot'}), el('h2', {text: NAMES[id]}),
        el('span', {class: 'state'}, el('i', {class: `shape ${status === 'unknown' ? 'neutral' : status}`}), el('span', {text: STATUS[status] || status}))),
      el('div', {class: 'headline'}, el('strong', {text: state.failed ? '-' : ms(app.latency_ms)}), el('small', {text: 'ms'}),
        el('span', {class: 'uptime'}, el('b', {text: pct(uptime(series[id]))}), el('small', {text: ' uptime 24h'}))),
      status === 'degraded' && app.detail ? el('div', {class: 'detail', text: app.detail, title: app.detail}) : null,
      el('div', {class: 'stats'}, ...stats(app).map(([v, l]) => el('div', {class: 'stat'}, el('b', {text: String(v), title: String(v)}), el('span', {text: l})))));
  }));
}

// Bucket starts for the whole 24 h window, oldest first.
function slots(data) {
  const size = data.bucket_seconds || 300, end = Math.floor(data.time / size) * size, count = Math.round((data.window_seconds || 86400) / size);
  return Array.from({length: count}, (_, i) => end - (count - 1 - i) * size);
}
const indexed = rows => new Map((rows || []).map(r => [r[0], r]));

function showTip(event, title, lines) {
  const tip = $('tip');
  tip.replaceChildren(el('strong', {text: title}), ...lines.map(([c, label, value]) =>
    el('div', {style: c ? {'--c': c} : {}}, c ? el('i') : null, el('span', {text: label}), el('b', {text: value}))));
  tip.hidden = false;
  const w = tip.offsetWidth || 180, h = tip.offsetHeight || 80;
  const x = event.clientX + 14 + w > window.innerWidth ? event.clientX - w - 14 : event.clientX + 14;
  const y = Math.min(event.clientY + 14, window.innerHeight - h - 8);
  tip.style.setProperty('left', x + 'px'); tip.style.setProperty('top', y + 'px');
}
const hideTip = () => { $('tip').hidden = true; };

function renderHealth(data) {
  const times = slots(data), n = times.length, size = data.bucket_seconds || 300;
  const rows = [];
  for (const id of APPS) {
    const map = indexed(data.series?.[id]);
    const svg = el('svg:svg', {class: 'strip', viewBox: `0 0 ${n} 1`, preserveAspectRatio: 'none', role: 'img', 'aria-label': `${NAMES[id]} health, last 24 hours`});
    times.forEach((t, i) => svg.append(el('svg:rect', {x: i + 0.1, y: 0, width: 0.8, height: 1, fill: `var(--${bucketStatus(map.get(t)) === 'neutral' ? 'none' : bucketStatus(map.get(t))})`})));
    svg.addEventListener('mousemove', e => {
      const box = svg.getBoundingClientRect(), i = Math.max(0, Math.min(n - 1, Math.floor((e.clientX - box.left) / box.width * n)));
      const r = map.get(times[i]), total = r ? r[1] + r[2] + r[3] : 0;
      showTip(e, `${NAMES[id]}  ${clock(times[i])} - ${clock(times[i] + size)}`, r ? [
        [null, 'Up checks', `${r[1]} of ${total}`], [null, 'Degraded', String(r[2])], [null, 'Down', String(r[3])], [null, 'Avg response', `${ms(r[4])} ms`]]
        : [[null, 'No measurement', 'Nova was not sampling']]);
    });
    svg.addEventListener('mouseleave', hideTip);
    rows.push(el('span', {class: 'name', text: NAMES[id]}), svg, el('span', {class: 'pct', text: pct(uptime(data.series?.[id]))}));
  }
  const axis = el('div', {class: 'axis-row'}, ...[24, 18, 12, 6].map(h => el('span', {text: `-${h}h`})), el('span', {text: 'now'}));
  $('health-chart').replaceChildren(...rows, el('span'), axis, el('span'));
}

function niceMax(v) {
  if (!(v > 0)) return 10;
  const step = 10 ** Math.floor(Math.log10(v)), f = v / step;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * step;
}

function renderLatency(data) {
  const box = $('latency-chart'), W = box.clientWidth, H = box.clientHeight;
  $('latency-legend').replaceChildren(...APPS.map(id => el('span', {style: {'--c': color(id)}}, el('i'), el('span', {text: NAMES[id]}))));
  const times = slots(data), maps = Object.fromEntries(APPS.map(id => [id, indexed(data.series?.[id])]));
  const values = APPS.flatMap(id => [...maps[id].values()].map(r => r[4]).filter(num));
  if (!values.length || W < 50 || H < 50) { box.replaceChildren(el('div', {class: 'empty', text: 'Collecting response times'})); return; }
  const L = 40, R = 84, T = 6, B = 20, pw = W - L - R, ph = H - T - B;
  // Scale to the 99th percentile so one timeout spike cannot flatten the rest; spikes pin to the top edge.
  const sorted = values.slice().sort((a, b) => a - b), top = niceMax(sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.99))] * 1.1);
  const X = i => L + i / (times.length - 1) * pw, Y = v => T + ph - Math.min(v, top) / top * ph;
  const svg = el('svg:svg', {width: W, height: H, 'data-h': H, role: 'img', 'aria-label': 'Response time per app, last 24 hours'});
  for (let k = 0; k <= 4; k++) {
    const v = top * k / 4, y = Y(v);
    svg.append(el('svg:line', {class: k ? 'grid' : 'base', x1: L, x2: L + pw, y1: y, y2: y}), el('svg:text', {x: L - 6, y: y + 4, 'text-anchor': 'end', text: v >= 10 || !v ? String(Math.round(v)) : v.toFixed(1)}));
  }
  for (let i = 0; i < times.length; i += 36) svg.append(el('svg:text', {x: X(i), y: H - 4, 'text-anchor': i ? 'middle' : 'start', text: clock(times[i])}));
  svg.append(el('svg:text', {x: X(times.length - 1), y: H - 4, 'text-anchor': 'end', text: 'now'}));
  const ends = [];
  for (const id of APPS) {
    let d = '', pen = false, last = null;
    const vals = times.map(t => maps[id].get(t)?.[4]);
    vals.forEach((v, i) => {
      if (!num(v)) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`; pen = true; last = [i, v];
      // A bucket with no neighbours would draw nothing as a line, so mark it.
      if (!num(vals[i - 1]) && !num(vals[i + 1])) svg.append(el('svg:circle', {cx: X(i), cy: Y(v), r: 4, fill: color(id), stroke: 'var(--panel)', 'stroke-width': 2}));
    });
    if (d) svg.append(el('svg:path', {class: 'series', d, stroke: color(id)}));
    if (last) ends.push({id, y: Y(last[1]), x: X(last[0]), v: last[1]});
  }
  // Direct labels at the right edge, nudged apart so they never overlap.
  ends.sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 13);
  for (let i = ends.length - 1; i >= 0; i--) ends[i].y = Math.min(ends[i].y, T + ph - (ends.length - 1 - i) * 13);
  for (const e of ends) svg.append(el('svg:text', {class: 'end', x: L + pw + 8, y: e.y + 4, text: `${NAMES[e.id]} ${ms(e.v)}`}));
  const cross = el('svg:line', {class: 'cross', y1: T, y2: T + ph, x1: L, x2: L, visibility: 'hidden'});
  const hit = el('svg:rect', {x: L, y: T, width: pw, height: ph, fill: 'transparent'});
  svg.append(cross, hit);
  hit.addEventListener('mousemove', e => {
    const r = svg.getBoundingClientRect(), x = (e.clientX - r.left) * W / r.width;
    const i = Math.max(0, Math.min(times.length - 1, Math.round((x - L) / pw * (times.length - 1))));
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    showTip(e, `${clock(times[i])} - ${clock(times[i] + (data.bucket_seconds || 300))}`,
      APPS.map(id => { const row = maps[id].get(times[i]); return [color(id), NAMES[id], row && num(row[4]) ? `${ms(row[4])} ms (max ${ms(row[5])})` : 'no data']; }));
  });
  hit.addEventListener('mouseleave', () => { cross.setAttribute('visibility', 'hidden'); hideTip(); });
  box.replaceChildren(svg);
}

function render() {
  if (!state.data) return;
  const series = state.data.series || {};
  renderTiles(state.data.apps || [], series);
  renderHealth(state.data);
  renderLatency(state.data);
}

async function refresh() {
  try {
    const response = await fetch('/api/dashboard', {cache: 'no-store', signal: AbortSignal.timeout(8000)});
    if (!response.ok) throw Error('HTTP ' + response.status);
    state.data = await response.json();
    state.failed = false;
  } catch {
    state.failed = true;
  }
  render();
}

let timer;
async function loop() { clearTimeout(timer); await refresh(); timer = setTimeout(loop, 5000); }
let resizing;
const redraw = () => { clearTimeout(resizing); resizing = setTimeout(() => state.data && renderLatency(state.data), 80); };
window.addEventListener('resize', redraw);
if (typeof ResizeObserver === 'function') new ResizeObserver(redraw).observe($('latency-chart'));
loop();
