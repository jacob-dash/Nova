// status.spherein.space: one line per group of services (app/statuspage.py GROUPS): a 24 h health
// strip, uptime and response time. A group is as well as its worst member, and the line names the
// members that are not up; opening it lists every member with a strip of its own, so a new app adds
// to a count and not to the page. Resources and Other PCs are closed until asked for. Polls the
// cleaned /api/dashboard every 5 s, and once a minute the CPU and memory history (Resources panel);
// nothing here can change anything.
'use strict';
const SVG = 'http://www.w3.org/2000/svg';
const STATUS = {up: 'Up', degraded: 'Degraded', down: 'Down', unknown: 'Unknown'};
const RANK = {down: 3, degraded: 2, unknown: 1, up: 0};
const FILL = {up: 'ok', degraded: 'warn', down: 'bad'};   // a strip bucket's colour token (sphere-ui.css)
// A group's colour comes with the group (app/statuspage.py GROUP_COLORS): this file names no group,
// so it says nothing about the ones a signed-out visitor is not shown. SPARE is for a group sent without one.
const SPARE = ['#8a9a3a', '#5f8fd6', '#2aa7b8', '#d95926'];
const $ = id => document.getElementById(id);
const state = {data: null, failed: false, res: null, resAt: 0, resGone: false, pcs: null, pcsAt: 0, pick: null};
const MERGE = 3;   // 5-minute slots per strip bar: 96 bars read as a day, 288 as a blur
// What this browser has open: group ids, and the panels by element id.
const OPEN_KEY = 'sphere-status.open';
const open = new Set((() => { try { return JSON.parse(localStorage.getItem(OPEN_KEY)) || []; } catch { return []; } })());
function setOpen(id, on) {
  if (on) open.add(id); else open.delete(id);
  try { localStorage.setItem(OPEN_KEY, JSON.stringify([...open])); } catch { /* storage blocked */ }
}
const MOBILE = window.matchMedia?.('(max-width:640px)') ?? {matches: false};
// Shown inside NewsMap (?embed): the page fills the frame with no header line, and ctrl-click anywhere on it (or Esc)
// asks NewsMap to close it.
const EMBED = window.parent !== window && new URLSearchParams(location.search).has('embed');
if (EMBED) document.documentElement.classList.add('embed');
const tellParent = msg => { if (EMBED) window.parent.postMessage({source: 'sphere-status', ...msg}, '*'); };
if (EMBED) {
  document.addEventListener('keydown', e => { if (e.key === 'Escape') tellParent({type: 'close'}); });
  document.addEventListener('click', e => { if (e.ctrlKey || e.metaKey) { e.preventDefault(); tellParent({type: 'close'}); } }, true);
}

function el(tag, attrs = {}, ...kids) {
  const node = tag.startsWith('svg:') ? document.createElementNS(SVG, tag.slice(4)) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null) continue;
    if (k === 'text') node.textContent = v;
    else if (k === 'style') for (const [p, val] of Object.entries(v)) node.style.setProperty(p, val);
    else node.setAttribute(k, v);
  }
  node.append(...kids.filter(k => k != null));
  return node;
}
const num = v => typeof v === 'number' && Number.isFinite(v);
const ms = v => num(v) ? (v >= 100 ? String(Math.round(v)) : v.toFixed(1)) : '-';
const pct = v => num(v) ? (v >= 99.995 ? '100%' : v.toFixed(2) + '%') : '-';
const clock = t => new Date(t * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const mean = xs => { const v = xs.filter(num); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
const shape = s => el('i', {class: `shape ${s === 'unknown' || !s ? 'neutral' : s}`});
const worst = list => list.reduce((w, s) => (RANK[s] ?? 1) > (RANK[w] ?? 0) ? s : w, 'up');
const color = (g, i) => (/^#[0-9a-f]{6}$/i.test(g.color) ? g.color : SPARE[i % SPARE.length]);
const bucketStatus = r => !r ? null : r[3] ? 'down' : r[2] ? 'degraded' : r[1] ? 'up' : null;

function uptime(rows) {
  let up = 0, n = 0;
  for (const r of rows || []) { up += r[1] + r[2] * 0.5; n += r[1] + r[2] + r[3]; }
  return n ? up / n * 100 : null;
}

// Bucket starts for the whole window, oldest first.
function slots(data) {
  const size = data.bucket_seconds || 300, end = Math.floor(data.time / size) * size, count = Math.round((data.window_seconds || 86400) / size);
  return Array.from({length: count}, (_, i) => end - (count - 1 - i) * size);
}

// The groups as drawn: members resolved to their app rows and history.
function model(data) {
  const apps = new Map((data.apps || []).map(a => [a.id, a]));
  const series = Object.fromEntries(Object.entries(data.series || {}).map(([id, rows]) => [id, new Map(rows.map(r => [r[0], r]))]));
  const groups = (data.groups || (data.apps || []).map(a => ({id: a.id, name: a.name, members: [a.id]})));
  return groups.map((g, i) => {
    const members = g.members.map(id => apps.get(id) || {id, name: id, status: 'unknown'})
      .map(a => ({...a, status: state.failed ? 'unknown' : a.status, rows: series[a.id] || new Map()}));
    return {...g, color: color(g, i), members, status: worst(members.map(m => m.status)),
      latency: mean(members.map(m => m.latency_ms)), uptime: mean(members.map(m => uptime([...m.rows.values()])))};
  });
}

// The members that are not up, for the line under a group's name; empty when all is well.
function trouble(g) {
  if (state.failed) return '';
  const bad = g.members.filter(m => m.status !== 'up');
  if (!bad.length) return '';
  if (bad.length === g.members.length && new Set(bad.map(m => m.status)).size === 1) {
    const s = STATUS[bad[0].status];
    return bad.length === 1 ? s : `All ${s.toLowerCase()}`;
  }
  return bad.map(m => `${m.name} ${STATUS[m.status].toLowerCase()}`).join(', ');
}

const icon = (m, cls) => m.icon ? el('img', {class: cls, src: m.icon, alt: '', width: 16, height: 16, loading: 'lazy'}) : el('i', {class: `${cls} blank`});

// One bar per MERGE slots, as bad as its worst check; the tooltip says how many checks that was.
function strip(name, members, times, size) {
  const bars = [];
  for (let end = times.length; end > 0; end -= MERGE) bars.unshift(times.slice(Math.max(0, end - MERGE), end));
  const n = bars.length;
  const cells = bars.map(ts => members.map(m => {
    const c = [0, 0, 0], took = [];
    for (const t of ts) { const r = m.rows.get(t); if (r) { for (let k = 0; k < 3; k++) c[k] += r[k + 1]; took.push(r[4]); } }
    return {status: c[2] ? 'down' : c[1] ? 'degraded' : c[0] ? 'up' : null, up: c[0], all: c[0] + c[1] + c[2], ms: mean(took)};
  }));
  const svg = el('svg:svg', {class: 'strip', viewBox: `0 0 ${n} 1`, preserveAspectRatio: 'none', role: 'img', 'aria-label': `${name} health, last 24 hours`});
  cells.forEach((cell, i) => {
    const seen = cell.map(c => c.status).filter(Boolean);
    svg.append(el('svg:rect', {x: i + 0.12, y: 0, width: 0.76, height: 1, fill: `var(--${seen.length ? FILL[worst(seen)] : 'none'})`}));
  });
  scrub(svg, e => {
    const box = svg.getBoundingClientRect(), i = Math.max(0, Math.min(n - 1, Math.floor((e.clientX - box.left) / box.width * n)));
    const lines = cells[i].map((c, k) => [c.status || 'neutral', members[k].name, !c.status ? 'no data'
      : c.status === 'up' ? (num(c.ms) ? `${ms(c.ms)} ms` : 'Up') : `${STATUS[c.status]}, ${c.all - c.up} of ${c.all} checks`]);
    // A long group shows only the members with something to say.
    const bad = lines.filter(l => l[0] === 'down' || l[0] === 'degraded'), rest = lines.length - bad.length;
    showTip(e, `${name}  ${clock(bars[i][0])} - ${clock(bars[i].at(-1) + size)}`, lines.length <= 4 ? lines
      : bad.length ? bad.concat(rest ? [['up', `${rest} others`, 'fine']] : []) : cells[i].some(c => c.status) ? [['up', `All ${lines.length}`, 'Up']] : [['neutral', 'No data', '']]);
  }, hideTip);
  return svg;
}

const figures = (up, took) => [
  el('div', {class: 'pct', title: 'Uptime, last 24 hours'}, el('b', {text: pct(up)})),
  el('div', {class: 'ms', title: 'Response time now'}, num(took) && !state.failed ? el('b', {text: ms(took)}) : null, num(took) && !state.failed ? el('small', {text: ' ms'}) : null)];

function memberRow(m, times, size) {
  return el('div', {class: `row member ${m.status}`},
    el('div', {class: 'head'}, shape(m.status), icon(m, 'ico'), el('span', {class: 'name', text: m.name}),
      m.status === 'up' || state.failed ? null : el('span', {class: 'why', text: STATUS[m.status] || m.status})),
    strip(m.name, [m], times, size), ...figures(uptime([...m.rows.values()]), m.latency_ms));
}

function renderGroups(list, data) {
  const times = slots(data), size = data.bucket_seconds || 300;
  // The lines are made again on every poll: put the keyboard (or remote) focus back where it was.
  const focused = document.activeElement?.getAttribute?.('data-group');
  let refocus = null;
  $('groups').replaceChildren(...list.map(g => {
    const many = g.members.length > 1, on = many && open.has(g.id), why = trouble(g);
    const label = [shape(g.status), el('span', {class: 'name', text: g.name}),
      many ? el('span', {class: 'count', text: String(g.members.length)}) : null, why ? el('span', {class: 'why', text: why, title: why}) : null];
    const head = many ? el('button', {class: 'head', type: 'button', 'aria-expanded': String(on), 'data-group': g.id}, ...label) : el('div', {class: 'head'}, ...label);
    if (many) {
      head.addEventListener('click', () => { setOpen(g.id, !open.has(g.id)); render(); });
      if (focused === g.id) refocus = head;
    }
    return el('article', {class: 'group'},
      el('div', {class: `row ${g.status}`}, head, strip(g.name, g.members, times, size), ...figures(g.uptime, g.latency)),
      ...(on ? g.members.map(m => memberRow(m, times, size)) : []));
  }), el('div', {class: 'axis'}, ...['-24h', '-18h', '-12h', '-6h', 'now'].map(t => el('span', {text: t}))));
  refocus?.focus({preventScroll: true});
}

function renderOverall(list) {
  const members = list.flatMap(g => g.members.map(m => ({...m, group: g.name})));
  const bad = members.filter(m => m.status !== 'up');
  const w = state.failed ? 'neutral' : worst(members.map(m => m.status));
  const text = state.failed ? 'Connection lost' : !bad.length ? 'All systems up'
    : bad.length > 3 ? `${bad.length} services not up` : bad.map(m => `${m.name} ${STATUS[m.status].toLowerCase()}`).join(', ');
  $('overall').replaceChildren(el('i', {class: `shape ${w}`}), el('span', {text}));
  document.title = state.failed ? 'Status: connection lost' : bad.length ? `Status: ${text}` : 'Status';
}

function niceMax(v) {
  if (!(v > 0)) return 10;
  const step = 10 ** Math.floor(Math.log10(v)), f = v / step;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * step;
}

// The time labels under a chart: round hours, as many as fit between the two ends.
function timeLabels(svg, times, size, {L, pw, y, tv, sc}) {
  const n = times.length, span = (times[n - 1] - times[0]) || 1, gap = pw / Math.max(1, n - 1);
  const wide = (tv ? 100 : 64 * sc), hours = [1, 2, 3, 4, 6, 8, 12].find(h => h * 3600 / size * gap >= wide) || 12;
  svg.append(el('svg:text', {x: L, y, 'text-anchor': 'start', text: clock(times[0])}));
  // From local midnight, so the labels are 12, 3, 6, 9 here and not those hours in UTC.
  const zero = new Date(times[0] * 1000).setHours(0, 0, 0, 0) / 1000, every = hours * 3600;
  for (let t = zero + Math.ceil((times[0] - zero) / every) * every; t < times[n - 1]; t += every) {
    const x = L + (t - times[0]) / span * pw;
    if (x - L < wide * 1.5 || L + pw - x < wide) continue;
    svg.append(el('svg:text', {x, y, 'text-anchor': 'middle', text: clock(t)}));
  }
  svg.append(el('svg:text', {x: L + pw, y, 'text-anchor': 'end', text: 'now'}));
}

const legend = (id, list) => $(id).replaceChildren(...list.map(g => el('span', {style: {'--c': g.color}}, el('i'), el('span', {text: g.name}))));
// The page text grows with the window (status.css); chart margins and label spacing follow it. 1 at 13px.
const textScale = () => Math.max(1, (parseFloat(getComputedStyle(document.body).fontSize) || 13) / 13);
const axisNum = v => v >= 10 || !v ? String(Math.round(v)) : v >= 1 ? v.toFixed(1) : v.toFixed(2);

function renderLatency(list, data) {
  const times = slots(data);
  const lines = list.filter(g => g.members.some(m => times.some(t => num(m.rows.get(t)?.[4])))).map(g => {
    const vals = times.map(t => mean(g.members.map(m => m.rows.get(t)?.[4])));
    const peaks = times.map(t => Math.max(-1, ...g.members.map(m => m.rows.get(t)?.[5]).filter(num)));
    return {id: g.id, color: g.color, name: g.name, vals, tip: i => num(vals[i]) ? `${ms(vals[i])} ms${peaks[i] >= 0 ? ` (max ${ms(peaks[i])})` : ''}` : 'no data'};
  });
  // A group in the legend is a switch: it keeps its line and fades the rest.
  if (!lines.some(l => l.id === state.pick)) state.pick = null;
  const focused = document.activeElement?.getAttribute?.('data-line');
  $('latency-legend').replaceChildren(...lines.map(l => {
    const b = el('button', {type: 'button', class: state.pick && state.pick !== l.id ? 'off' : null, style: {'--c': l.color},
      'aria-pressed': String(state.pick === l.id), 'data-line': l.id}, el('i'), el('span', {text: l.name}));
    b.addEventListener('click', () => { state.pick = state.pick === l.id ? null : l.id; render(); });
    return b;
  }));
  if (focused) [...$('latency-legend').children].find(b => b.getAttribute('data-line') === focused)?.focus({preventScroll: true});
  lineChart($('latency-chart'), times, lines, {label: 'Response time per group, last 24 hours', empty: 'Collecting response times',
    size: data.bucket_seconds || 300, fmt: axisNum});
}

// One line per group over the 24 h slots. lines: [{color, name, vals (one per slot, or null), tip(i)}].
function lineChart(box, times, lines, {label, empty, size, fmt}) {
  const W = box.clientWidth, H = box.clientHeight, phone = MOBILE.matches;
  const tv = !!document.documentElement?.classList.contains('tv'), sc = tv ? 1 : textScale(), lift = tv ? 6 : 4 * sc;
  const values = lines.flatMap(l => l.vals.filter(num));
  if (!values.length || W < 50 || H < 50) { box.replaceChildren(el('div', {class: 'empty', text: empty})); return; }
  const L = phone ? 32 : tv ? 56 : 38 * sc, R = 8, T = 6 * sc, B = tv ? 26 : 18 * sc, pw = W - L - R, ph = H - T - B;
  // Scale to the 99th percentile so one timeout spike cannot flatten the rest; spikes pin to the top.
  const sorted = values.slice().sort((a, b) => a - b), top = niceMax(sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.99))] * 1.1);
  const X = i => L + i / (times.length - 1) * pw, Y = v => T + ph - Math.min(v, top) / top * ph;
  const svg = el('svg:svg', {width: W, height: H, role: 'img', 'aria-label': label});
  for (let k = 0; k <= 2; k++) {
    const v = top * k / 2, y = Y(v);
    svg.append(el('svg:line', {class: k ? 'grid' : 'base', x1: L, x2: L + pw, y1: y, y2: y}),
      el('svg:text', {x: L - 6, y: y + lift, 'text-anchor': 'end', text: fmt(v)}));
  }
  timeLabels(svg, times, size, {L, pw, y: H - 4 * sc, tv, sc});
  for (const {id, color, vals} of lines) {
    let d = '', pen = false;
    vals.forEach((v, i) => {
      if (!num(v)) { pen = false; return; }
      // A segment starts with a zero-length stroke, so a lone point still shows as a (round-capped) dot.
      d += `${pen ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)}${pen ? '' : 'h0'}`; pen = true;
    });
    if (d) svg.append(el('svg:path', {class: 'series', d, stroke: color, 'stroke-opacity': id && state.pick && state.pick !== id ? .12 : null}));
  }
  const cross = el('svg:line', {class: 'cross', y1: T, y2: T + ph, x1: L, x2: L, visibility: 'hidden'});
  const hit = el('svg:rect', {x: L, y: T, width: pw, height: ph, fill: 'transparent'});
  svg.append(cross, hit);
  scrub(hit, e => {
    const r = svg.getBoundingClientRect(), x = (e.clientX - r.left) * W / r.width;
    const i = Math.max(0, Math.min(times.length - 1, Math.round((x - L) / pw * (times.length - 1))));
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    showTip(e, `${clock(times[i])} - ${clock(times[i] + size)}`, lines.map(l => [l.color, l.name, l.tip(i)]));
  }, () => { cross.setAttribute('visibility', 'hidden'); hideTip(); });
  box.replaceChildren(svg);
}

// CPU and memory per group (app/statuspage.py resources): the sampler's 5-minute averages, summed over
// each group's members by the server. CPU is percent of the whole PC; memory is private (committed) MB.
const mb = v => !num(v) ? '-' : v >= 1024 ? (v / 1024).toFixed(v >= 10240 ? 0 : 1) + ' GB' : Math.round(v) + ' MB';
const cpuText = v => !num(v) ? '-' : v >= 10 ? Math.round(v) + '%' : v >= 0.1 ? v.toFixed(1) + '%' : v > 0 ? '<0.1%' : '0%';

// Groups are stacked, so the top edge is the total of all public sites and each band's thickness is one group's
// share (six overlapping lines an order of magnitude apart read as noise). A slot a group has no row for is
// filled from its neighbours when the hole is short (a missed sample, a sampler restart); longer holes stay empty.
const BRIDGE = 3;
function fillShort(vals) {
  const out = vals.slice();
  for (let i = 0; i < out.length; i++) {
    if (num(out[i])) continue;
    let j = i; while (j < out.length && !num(out[j])) j++;
    if (i > 0 && j < out.length && j - i <= BRIDGE) for (let k = i; k < j; k++) out[k] = out[i - 1] + (out[j] - out[i - 1]) * (k - i + 1) / (j - i + 1);
    i = j;
  }
  return out;
}

function renderResources(list) {
  const r = state.res, panel = $('resources');
  if (!r || !r.groups) { panel.hidden = state.resGone; if (!state.resGone) ['cpu-chart', 'mem-chart'].forEach(id => $(id).replaceChildren(el('div', {class: 'empty', text: 'Resource history unavailable'}))); return; }
  panel.hidden = false;
  const colors = new Map(list.map(g => [g.id, g.color]));
  const groups = r.groups.map((g, i) => ({...g, color: colors.get(g.id) || SPARE[i % SPARE.length], rows: new Map(g.rows.map(x => [x[0], x]))}));
  let times = slots({time: r.time, bucket_seconds: r.step, window_seconds: r.window_seconds});
  // A history younger than the window starts the axis at its first row, not with an empty left half.
  const first = times.findIndex(t => groups.some(g => g.rows.has(t)));
  if (first > 0) times = times.slice(Math.min(first, times.length - Math.round(7200 / r.step)));
  const series = k => groups.map(g => ({color: g.color, name: g.name, vals: fillShort(times.map(t => g.rows.get(t)?.[k] ?? null))}));
  legend('res-legend', groups);
  const last = r.pc?.rows?.at(-1);     // the whole PC's figures are sent to the owner only
  const cpu = series(1), mem = series(2);
  const now = s => { const v = s.map(x => x.vals.at(-1)).filter(num); return v.length ? v.reduce((a, b) => a + b, 0) : null; };
  $('res-pc').textContent = [num(now(cpu)) && `${cpuText(now(cpu))} CPU`, num(now(mem)) && `${mb(now(mem))} memory`,
    last && `whole PC ${cpuText(last[1])}, ${mb(last[2])} of ${mb(r.pc.total_mb)}`].filter(Boolean).join(' · ');
  $('cpu-now').textContent = num(now(cpu)) ? cpuText(now(cpu)) + ' now' : '';
  $('mem-now').textContent = num(now(mem)) ? mb(now(mem)) + ' now' : '';
  stackChart($('cpu-chart'), times, cpu, {label: 'CPU of the public sites, stacked by group', empty: 'Collecting CPU use', size: r.step,
    fmt: v => axisNum(v) + '%', text: cpuText});
  stackChart($('mem-chart'), times, mem, {label: 'Memory of the public sites, stacked by group', empty: 'Collecting memory use', size: r.step,
    fmt: v => v >= 1024 ? (v / 1024).toFixed(1) + ' GB' : axisNum(v) + ' MB', text: mb});
}

// Stacked areas over the slots. series: [{color, name, vals}]; the largest group (by its mean) sits at the bottom
// so its band is flat and the small ones ride on top.
function stackChart(box, times, series, {label, empty, size, fmt, text}) {
  const W = box.clientWidth, H = box.clientHeight, phone = MOBILE.matches;
  const tv = !!document.documentElement?.classList.contains('tv'), sc = tv ? 1 : textScale(), lift = tv ? 6 : 4 * sc;
  const n = times.length, has = times.map((_, i) => series.some(s => num(s.vals[i])));
  if (!has.some(Boolean) || W < 50 || H < 50 || n < 2) { box.replaceChildren(el('div', {class: 'empty', text: empty})); return; }
  const order = series.map(s => ({...s, avg: mean(s.vals) || 0})).sort((a, b) => b.avg - a.avg);
  const tops = [], base = new Array(n).fill(0);
  for (const s of order) tops.push(base.map((b, i) => (base[i] = b + (num(s.vals[i]) ? s.vals[i] : 0))));
  const total = tops.at(-1);
  const L = phone ? 44 : tv ? 76 : 52 * sc, R = 8, T = 6 * sc, B = tv ? 26 : 18 * sc, pw = W - L - R, ph = H - T - B;
  // Finer steps than niceMax, so a 1.3% peak gets a 1.5% axis, not 2%.
  const peak = Math.max(...total.filter((_, i) => has[i])) * 1.05, mag = 10 ** Math.floor(Math.log10(peak || 1));
  const top = peak > 0 ? [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(f => f * mag >= peak) * mag : 1;
  const X = i => L + i / (n - 1) * pw, Y = v => T + ph - Math.min(v, top) / top * ph;
  const svg = el('svg:svg', {width: W, height: H, role: 'img', 'aria-label': label});
  for (let k = 0; k <= 2; k++) {
    const v = top * k / 2, y = Y(v);
    svg.append(el('svg:line', {class: k ? 'grid' : 'base', x1: L, x2: L + pw, y1: y, y2: y}),
      el('svg:text', {x: L - 6, y: y + lift, 'text-anchor': 'end', text: fmt(v)}));
  }
  timeLabels(svg, times, size, {L, pw, y: H - 4 * sc, tv, sc});
  // Each run of slots with data becomes one closed shape per band (its top edge forward, the band below back).
  const runs = [];
  for (let i = 0; i < n; i++) if (has[i]) { const s = i; while (i + 1 < n && has[i + 1]) i++; runs.push([s, i]); }
  const pt = (i, v) => `${X(i).toFixed(1)} ${Y(v).toFixed(1)}`;
  order.forEach((s, k) => {
    const up = tops[k], down = k ? tops[k - 1] : null;
    let area = '', edge = '';
    for (const [a, b] of runs) {
      const fwd = [], back = [];
      for (let i = a; i <= b; i++) fwd.push(pt(i, up[i]));
      for (let i = b; i >= a; i--) back.push(pt(i, down ? down[i] : 0));
      if (a === b) { fwd.push(`${(X(a) + 1.5).toFixed(1)} ${Y(up[a]).toFixed(1)}`); back.unshift(`${(X(a) + 1.5).toFixed(1)} ${Y(down ? down[a] : 0).toFixed(1)}`); }
      area += `M${fwd.join('L')}L${back.join('L')}Z`;
      edge += `M${fwd.join('L')}`;
    }
    svg.append(el('svg:path', {class: 'band', d: area, fill: s.color}), el('svg:path', {class: 'edge', d: edge, stroke: s.color}));
  });
  const cross = el('svg:line', {class: 'cross', y1: T, y2: T + ph, x1: L, x2: L, visibility: 'hidden'});
  const hit = el('svg:rect', {x: L, y: T, width: pw, height: ph, fill: 'transparent'});
  svg.append(cross, hit);
  scrub(hit, e => {
    const r = svg.getBoundingClientRect(), x = (e.clientX - r.left) * W / r.width;
    const i = Math.max(0, Math.min(n - 1, Math.round((x - L) / pw * (n - 1))));
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    const rows = order.slice().reverse().map(s => [s.color, s.name, num(s.vals[i]) ? text(s.vals[i]) : 'no data']);
    showTip(e, `${clock(times[i])} - ${clock(times[i] + size)}`, has[i] ? rows.concat([['neutral', 'Total', text(total[i])]]) : [['neutral', 'No samples', '']]);
  }, () => { cross.setAttribute('visibility', 'hidden'); hideTip(); });
  box.replaceChildren(svg);
}

// Other PCs (app/pcs.py): the machines that run part of the stack report their whole-machine figures once a
// minute. One line each (status, CPU, memory, GPU, drives), the totals of the ones reporting now, and 24 h of
// CPU (a line per PC: percent of that PC) and memory (stacked, so the top edge is all of them together).
const PC_COLORS = ['#4fb39a', '#d97757', '#5f8fd6', '#c9a227', '#a66bd6', '#d9518f', '#8a9a3a', '#2aa7d6'];
const ago = s => s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
const share = (used, total) => num(used) && total > 0 ? Math.max(0, Math.min(100, used / total * 100)) : null;

function gauge(text, pctUsed, color) {
  return el('div', {class: 'gauge'}, el('span', {}, ...text),
    el('div', {class: 'meter'}, num(pctUsed) ? el('i', {style: {width: pctUsed.toFixed(1) + '%', '--c': color}}) : null));
}

function renderPcs() {
  const v = state.pcs, panel = $('pcs');
  if (!v || !v.pcs || !v.pcs.length) { panel.hidden = true; return; }
  panel.hidden = false;
  const low = 10;   // the share of a drive left free below which it shows red (the server's default)
  const pcs = v.pcs.map((p, i) => ({...p, color: PC_COLORS[i % PC_COLORS.length]}));
  const t = v.total || {};
  const parts = pcs.length > 1 || !t.reporting ? [`${t.reporting} of ${pcs.length} reporting`] : [];
  if (t.cores > 0) parts.push(`CPU ${axisNum(t.cpu_cores_busy)} of ${Math.round(t.cores)} cores`);
  if (t.mem_total_mb > 0) parts.push(`memory ${mb(t.mem_used_mb)} of ${mb(t.mem_total_mb)}`);
  if (t.vram_total_mb > 0) parts.push(`video ${mb(t.vram_used_mb)} of ${mb(t.vram_total_mb)}`);
  if (t.disk_total_mb > 0) parts.push(`${mb(t.disk_free_mb)} free`);
  $('pcs-total').textContent = parts.join(' · ');
  const head = el('div', {class: 'pc head', role: 'row'}, ...['PC', 'CPU', 'Memory', 'GPU', 'Drives'].map(h => el('span', {role: 'columnheader', text: h})));
  $('pcs-table').replaceChildren(head, ...pcs.map(p => {
    const status = p.fresh ? 'up' : 'down';
    const gpus = p.gpus || [], gLoad = mean(gpus.map(g => g.util_percent));
    const vUsed = gpus.reduce((a, g) => a + (g.vram_used_mb || 0), 0), vTotal = gpus.reduce((a, g) => a + (g.vram_total_mb || 0), 0);
    const disks = p.disks || [], dFree = disks.reduce((a, d) => a + d.free_mb, 0), dTotal = disks.reduce((a, d) => a + d.total_mb, 0);
    const tight = disks.filter(d => d.free_mb / d.total_mb * 100 < low).map(d => d.drive + ':');
    return el('div', {class: `pc ${status}`, role: 'row'},
      el('div', {class: 'name', role: 'cell'}, icon({icon: 'status/pc.svg'}, 'ico'), shape(status), el('span', {text: p.name}),
        el('small', {text: p.fresh ? (num(p.uptime_seconds) ? `up ${ago(p.uptime_seconds).replace(' ago', '')}` : '') : `last report ${ago(p.age_seconds)}`})),
      gauge([el('b', {text: cpuText(p.cpu_percent)}), num(p.cores) ? ` of ${p.cores} cores` : ''], p.cpu_percent, p.color),
      gauge([el('b', {text: mb(p.mem_used_mb)}), ` of ${mb(p.mem_total_mb)}`], share(p.mem_used_mb, p.mem_total_mb), p.color),
      gpus.length ? gauge([el('b', {text: num(gLoad) ? cpuText(gLoad) : '-'}), vTotal ? `, ${mb(vUsed)} of ${mb(vTotal)}` : ''], gLoad, p.color)
        : el('div', {class: 'gauge'}, el('span', {text: 'none'})),
      dTotal ? gauge([el('b', {text: mb(dFree)}), ' free', tight.length ? el('span', {class: 'lowdisk', text: ` (${tight.join(' ')} low)`}) : ''],
        share(dTotal - dFree, dTotal), tight.length ? 'var(--bad)' : p.color) : el('div', {class: 'gauge'}, el('span', {text: '-'})));
  }));
  legend('pcs-legend', pcs.length > 1 ? pcs : []);
  let times = slots({time: v.time, bucket_seconds: v.step, window_seconds: v.window_seconds});
  const rows = pcs.map(p => new Map((p.rows || []).map(r => [r[0], r])));
  const first = times.findIndex(t => rows.some(m => m.has(t)));
  if (first > 0) times = times.slice(Math.min(first, times.length - Math.round(7200 / v.step)));
  const lines = pcs.map((p, i) => {
    const vals = fillShort(times.map(t => rows[i].get(t)?.[1] ?? null));
    return {color: p.color, name: p.name, vals, tip: k => num(vals[k]) ? cpuText(vals[k]) : 'no data'};
  });
  lineChart($('pcs-cpu-chart'), times, lines, {label: 'CPU of each other PC, last 24 hours', empty: 'Collecting CPU use', size: v.step,
    fmt: x => axisNum(x) + '%'});
  const mem = pcs.map((p, i) => ({color: p.color, name: p.name, vals: fillShort(times.map(t => rows[i].get(t)?.[2] ?? null))}));
  $('pcs-mem-now').textContent = t.mem_used_mb > 0 ? mb(t.mem_used_mb) + ' now' : '';
  stackChart($('pcs-mem-chart'), times, mem, {label: 'Memory used by the other PCs, stacked', empty: 'Collecting memory use', size: v.step,
    fmt: x => x >= 1024 ? (x / 1024).toFixed(1) + ' GB' : axisNum(x) + ' MB', text: mb});
}

// Tooltip: hover with a mouse; tap or drag sideways with a finger.
let lastTip = 'mouse';
function showTip(event, title, lines) {
  lastTip = event.pointerType || 'mouse';
  const tip = $('tip');
  tip.replaceChildren(el('strong', {text: title}), ...lines.map(([c, label, value]) =>
    el('div', {}, c.startsWith('#') ? el('i', {class: 'swatch', style: {'--c': c}}) : shape(c), el('span', {text: label}), el('b', {text: value}))));
  tip.hidden = false;
  const w = tip.offsetWidth || 180, h = tip.offsetHeight || 80, touch = lastTip !== 'mouse';
  let x = touch ? event.clientX - w / 2 : event.clientX + 14 + w > window.innerWidth ? event.clientX - w - 14 : event.clientX + 14;
  x = Math.max(8, Math.min(x, window.innerWidth - w - 8));
  let y = touch ? event.clientY - h - 24 : event.clientY + 14;
  if (touch && y < 8) y = event.clientY + 32;
  y = Math.max(8, Math.min(y, window.innerHeight - h - 8));
  tip.style.setProperty('left', x + 'px'); tip.style.setProperty('top', y + 'px');
}
const hideTip = () => { $('tip').hidden = true; };
const scrubHide = new Set();
function scrub(node, show, hide) {
  node.addEventListener('pointermove', show);
  node.addEventListener('pointerdown', show);
  node.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide(); });
  node.setAttribute('data-scrub', '1');
  scrubHide.add(hide);
}
document.addEventListener('pointerdown', e => { if (!e.target.closest?.('[data-scrub]')) for (const h of scrubHide) h(); });
window.addEventListener('scroll', () => { if (lastTip !== 'mouse') for (const h of scrubHide) h(); }, {passive: true});

function render() {
  if (!state.data) return;
  scrubHide.clear();
  const list = model(state.data);
  renderOverall(list);
  renderGroups(list, state.data);
  // Resources first: it is what shows or hides its panel, and the response chart (which takes the height left over
  // in embed mode) must be measured after that. The other order drew it full height on the first load, spilling
  // over the Resources panel until the next refresh 5 s later.
  renderResources(list);
  renderLatency(list, state.data);
  renderPcs();
  drawn = chartSizes();
}

// The two panels open and close as <details>; a closed one's charts have no size, and are drawn when it opens (the
// observer below).
for (const id of ['resources', 'pcs']) {
  $(id).open = open.has(id);
  $(id).addEventListener('toggle', () => setOpen(id, $(id).open));
}

// A chart box that changes size after it was drawn (a panel appearing, the frame resized) is drawn again at once.
const CHARTS = ["latency-chart", "cpu-chart", "mem-chart", "pcs-cpu-chart", "pcs-mem-chart"];
const chartSizes = () => CHARTS.map(id => { const b = $(id); return b ? b.clientWidth + "x" + b.clientHeight : ""; }).join();
let drawn = "", redraw = 0;
if (window.ResizeObserver) {
  const watch = new ResizeObserver(() => {
    cancelAnimationFrame(redraw);
    redraw = requestAnimationFrame(() => { if (chartSizes() !== drawn) render(); });
  });
  CHARTS.forEach(id => $(id) && watch.observe($(id)));
}

// The sampler's numbers move once a minute; asked for at most that often. A 404 (a server without
// the route) hides the panel for good; anything else shows it as unavailable and tries again.
async function refreshResources() {
  if (Date.now() - state.resAt < 60000) return;
  state.resAt = Date.now();
  try {
    const response = await fetch('/status/api/resources', {cache: 'no-store', signal: timeout(8000)});
    if (response.status === 404) { state.resGone = true; state.res = null; return; }
    if (!response.ok) throw Error('HTTP ' + response.status);
    state.res = await response.json();
  } catch {
    state.res = null;
  }
}

// The other PCs' panel: once a minute like the resources. A 404 (a server without it, or turned off) hides it.
async function refreshPcs() {
  if (Date.now() - state.pcsAt < 60000) return;
  state.pcsAt = Date.now();
  try {
    const response = await fetch('/status/api/pcs', {cache: 'no-store', signal: timeout(8000)});
    state.pcs = response.ok ? await response.json() : null;
  } catch {
    state.pcs = null;
  }
}

function timeout(n) {
  if (AbortSignal.timeout) return AbortSignal.timeout(n);
  const c = new AbortController(); setTimeout(() => c.abort(), n); return c.signal;
}

async function refresh() {
  const resources = Promise.all([refreshResources(), refreshPcs()]);
  try {
    const response = await fetch('/status/api', {cache: 'no-store', signal: timeout(8000)});
    if (!response.ok) throw Error('HTTP ' + response.status);
    state.data = await response.json();
    state.failed = false;
  } catch {
    state.failed = true;
  }
  await resources;
  if (!state.data) { $('overall').replaceChildren(shape('neutral'), el('span', {text: 'Connection lost'})); }
  render();
  // The page stays invisible until its first answer is drawn, then fades in (status.css html.ready): no empty frame
  // with panels jumping into place.
  document.documentElement.classList.add('ready');
}

// A hidden tab (another tab in front, a minimised window) asks nothing; it catches up the moment it is shown.
let timer, resizing;
async function loop() {
  clearTimeout(timer);
  if (document.hidden) return;
  await refresh();
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(loop, 5000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) loop(); else clearTimeout(timer); });
window.addEventListener('resize', () => { clearTimeout(resizing); resizing = setTimeout(render, 80); });
setTimeout(() => document.documentElement.classList.add('ready'), 1500);
loop();
