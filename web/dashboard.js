// Live monitor for NewsMap, MarketWall, Nova, StreamWall, the game link and whatever else
// Nova's service registry lists. Polls the local read-only /api/dashboard every 5 s;
// history is 24 h of 5-minute buckets kept by Nova (see app/dashboard.py). No controls:
// it is always live. Each tile also shows the automatic repair of its service
// (app/repair.py): the open job, why none was sent yet, or how the last one ended.
'use strict';
// The services shown, in order. Replaced by the list the server sends, so a service
// added to the registry gets its tile, health strip and line with no change here.
let APPS = ['newsmap', 'marketwall', 'nova', 'streamwall', 'hytale'];
const NAMES = {newsmap: 'NewsMap', marketwall: 'MarketWall', nova: 'Nova', streamwall: 'StreamWall', hytale: 'Hytale'};
const SPARE = ['#7a6ff0', '#2aa7b8', '#d9518f', '#8a9a3a', '#c26b3d', '#5f8fd6'];  // for services with no color of their own
const STATUS = {up: 'Up', degraded: 'Degraded', down: 'Down', unknown: 'Unknown'};
const FAULT = {down: 'Down', disconnected: 'Disconnected', unhealthy: 'Unhealthy'};
const JOB = {starting: 'sending to T3 Code', working: 'agent working', waiting: 'agent is waiting on you', verifying: 'checking the fix'};
const SVG = 'http://www.w3.org/2000/svg';
const $ = id => document.getElementById(id);
const state = {data: null, failed: false};
// The phone layout (see the end of dashboard.css; keep the two queries in step).
const MOBILE = window.matchMedia?.('(max-width:640px) and (orientation:portrait),(pointer:coarse) and (max-width:1000px)') ?? {matches: false};
// Short, wide windows (not phones), chiefly the Stream Wall's tile (laid out at 960x540, then shrunk): the tiles
// give way to one row per service in the health panel, so every service's uptime strip, status, response
// time and stats fit on one screen. Set as html.compact so the stylesheet follows the same decision.
const SHORT = window.matchMedia?.('(max-height:640px) and (min-width:720px)') ?? {matches: false};
function useRows() {
  const root = document.documentElement, on = SHORT.matches && !MOBILE.matches && !root.classList.contains('tv');
  root.classList.toggle('compact', on);
  return on;
}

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
const color = id => `var(--${id}, ${SPARE[Math.max(0, APPS.indexOf(id)) % SPARE.length]})`;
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
  if (app.id === 'hytale') return [[num(m.tps) ? m.tps.toFixed(1) : '-', 'TPS'], [num(m.online) ? String(m.online) : '-', 'online'], [duration(m.connected_seconds), 'connected']];
  if (app.id === 'nova' && 'tokens_today' in m) return [[compact(m.calls_today), 'calls today'], [compact(m.tokens_today), 'tokens today'], [duration(m.uptime_seconds), 'uptime']];
  if (app.id !== 'streamwall') return [[app.detail || '-', 'check'], [num(m.http) ? String(m.http) : '-', 'http status'], [STATUS[app.status] || '-', 'now']];
  return [[num(m.live) ? `${m.live}/${m.capacity}` : num(m.filled) ? `${m.filled}/${m.capacity}` : '-', num(m.live) ? 'live' : 'filled'],
    [compact(m.topics), 'topics'], [app.status === 'up' ? (d.auto ? 'auto' : 'manual') : '-', 'mode']];
}

function uptime(rows) {
  let up = 0, n = 0;
  for (const r of rows || []) { up += r[1] + r[2] * 0.5; n += r[1] + r[2] + r[3]; }
  return n ? up / n * 100 : null;
}
const bucketStatus = r => !r ? 'neutral' : r[3] ? 'down' : r[2] ? 'degraded' : r[1] ? 'up' : 'neutral';

// The repair line of a tile: [text, kind, hover text], or null when there is nothing to say.
function repairLine(app) {
  const r = app.repair;
  if (!r || state.failed) return null;
  if (r.job) return [`Repair ${r.job.id}: ${JOB[r.job.status] || r.job.status}`, 'busy', r.job.thread ? `T3 Code thread ${r.job.thread}` : ''];
  if (r.fault && r.hold) return [`Repair: ${r.hold}`, 'held', ''];
  if (r.last) return [`Last repair ${r.last.id}: ${r.last.outcome}, ${duration(Math.max(0, state.data.time - r.last.closed))} ago`,
    r.last.outcome === 'fixed' ? 'good' : 'bad', r.last.summary || ''];
  return null;
}

// Nova's tile: human checks waiting in her browser (app/captcha.py summary), when there are any.
function checksLine(app) {
  const c = (app.data || {}).captcha;
  if (state.failed || !c || !c.waiting) return '';
  const oldest = num(c.oldest_minutes) ? `, oldest ${c.oldest_minutes} min` : '';
  return `Human checks: ${c.waiting} waiting${oldest}`;
}

function renderTiles(apps, series) {
  $('app-cards').style.setProperty('--n', String(Math.min(APPS.length, 6)));
  const auto = state.data.repair;
  $('repair-state').textContent = !auto ? '' : !auto.enabled ? 'Auto-repair off' : auto.paused ? 'Auto-repair paused'
    : `Auto-repair on, ${auto.open} of ${auto.max_jobs} jobs running`;
  $('app-cards').replaceChildren(...APPS.map(id => {
    const app = apps.find(a => a.id === id) || {id, status: 'unknown', metrics: {}, data: {}};
    const status = state.failed ? 'unknown' : app.status;
    const fix = repairLine(app), fault = !state.failed && app.repair && FAULT[app.repair.fault];
    return el('article', {class: `tile ${status}`, style: {'--c': color(id)}},
      el('div', {class: 'tile-top'}, el('i', {class: 'dot'}), el('h2', {text: NAMES[id]}),
        el('span', {class: 'state'}, el('i', {class: `shape ${status === 'unknown' ? 'neutral' : status}`}), el('span', {text: fault || STATUS[status] || status}))),
      el('div', {class: 'headline'}, el('strong', {text: state.failed ? '-' : ms(app.latency_ms)}), el('small', {text: 'ms'}),
        el('span', {class: 'uptime'}, el('b', {text: pct(uptime(series[id]))}), el('small', {text: ' uptime 24h'}))),
      status === 'degraded' && app.detail ? el('div', {class: 'detail', text: app.detail, title: app.detail}) : null,
      fix ? el('div', {class: `repair ${fix[1]}`, text: fix[0], title: fix[2] || fix[0]}) : null,
      checksLine(app) ? el('div', {class: 'repair held', text: checksLine(app)}) : null,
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
  lastTip = event.pointerType || 'mouse';
  const tip = $('tip');
  tip.replaceChildren(el('strong', {text: title}), ...lines.map(([c, label, value]) =>
    el('div', {style: c ? {'--c': c} : {}}, c ? el('i') : null, el('span', {text: label}), el('b', {text: value}))));
  tip.hidden = false;
  const w = tip.offsetWidth || 180, h = tip.offsetHeight || 80;
  const touch = lastTip !== 'mouse';
  let x = event.clientX + 14 + w > window.innerWidth ? event.clientX - w - 14 : event.clientX + 14;
  if (touch) x = event.clientX - w / 2;
  x = Math.max(8, Math.min(x, window.innerWidth - w - 8));
  let y = touch ? event.clientY - h - 24 : event.clientY + 14;
  if (touch && y < 8) y = event.clientY + 32;
  y = Math.max(8, Math.min(y, window.innerHeight - h - 8));
  tip.style.setProperty('left', x + 'px'); tip.style.setProperty('top', y + 'px');
}
const hideTip = () => { $('tip').hidden = true; };
let lastTip = 'mouse';
// Hover with a mouse; tap or drag sideways with a finger. A finger lifting fires
// pointerleave at once, so a touch tip stays until the next tap elsewhere or a scroll.
function scrub(node, show, hide) {
  node.addEventListener('pointermove', show);
  node.addEventListener('pointerdown', show);
  node.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide(); });
  node.setAttribute('data-scrub', '1');
  scrubHide.add(hide);
}
const scrubHide = new Set();
const hideAll = () => { for (const hide of scrubHide) hide(); };
document.addEventListener('pointerdown', e => { if (!e.target.closest?.('[data-scrub]')) hideAll(); });
window.addEventListener('scroll', () => { if (lastTip !== 'mouse') hideAll(); }, {passive: true});

// The last cell of a compact health row: [text, class, hover text]. What needs attention (a degraded
// check, a repair under way or held, a repair that failed in the last day) takes the place of the stats.
function rowInfo(app) {
  const fix = repairLine(app), line = stats(app).map(([v, l]) => `${v} ${l}`).join(' · ');
  if (!state.failed && app.status === 'degraded' && app.detail) return [app.detail, 'detail', app.detail];
  if (fix && (fix[1] === 'busy' || fix[1] === 'held')) return [fix[0], `repair ${fix[1]}`, fix[2] || fix[0]];
  if (fix && fix[1] === 'bad' && state.data.time - app.repair.last.closed < 86400) return [fix[0], 'repair bad', fix[2] || fix[0]];
  if (app.id !== 'streamwall' && !['newsmap', 'marketwall', 'hytale', 'nova'].includes(app.id)) {
    const m = app.metrics || {}, text = [app.detail, num(m.http) ? `HTTP ${m.http}` : null].filter(Boolean).join(' · ') || '-';
    return [text, 'info', fix ? fix[0] : text];
  }
  return [line, 'info', fix ? `${line}\n${fix[0]}` : line];
}

function renderHealth(data) {
  const times = slots(data), n = times.length, size = data.bucket_seconds || 300;
  const rows = [], small = useRows(), apps = data.apps || [];
  if (small) {
    let up = 0, bad = 0;
    for (const id of APPS) { const s = apps.find(a => a.id === id)?.status; if (s === 'up') up++; else if (s === 'down' || s === 'degraded') bad++; }
    const worst = state.failed ? 'neutral' : apps.some(a => a.status === 'down') ? 'down' : bad ? 'degraded' : 'up';
    $('overall').replaceChildren(el('i', {class: `shape ${worst}`}),
      el('span', {text: state.failed ? 'Connection lost' : up === APPS.length ? `All ${up} up` : `${up} of ${APPS.length} up`}));
  }
  for (const id of APPS) {
    const map = indexed(data.series?.[id]);
    const svg = el('svg:svg', {class: 'strip', viewBox: `0 0 ${n} 1`, preserveAspectRatio: 'none', role: 'img', 'aria-label': `${NAMES[id]} health, last 24 hours`});
    times.forEach((t, i) => svg.append(el('svg:rect', {x: i + 0.1, y: 0, width: 0.8, height: 1, fill: `var(--${bucketStatus(map.get(t)) === 'neutral' ? 'none' : bucketStatus(map.get(t))})`})));
    scrub(svg, e => {
      const box = svg.getBoundingClientRect(), i = Math.max(0, Math.min(n - 1, Math.floor((e.clientX - box.left) / box.width * n)));
      const r = map.get(times[i]), total = r ? r[1] + r[2] + r[3] : 0;
      showTip(e, `${NAMES[id]}  ${clock(times[i])} - ${clock(times[i] + size)}`, r ? [
        [null, 'Up checks', `${r[1]} of ${total}`], [null, 'Degraded', String(r[2])], [null, 'Down', String(r[3])], [null, 'Avg response', `${ms(r[4])} ms`]]
        : [[null, 'No measurement', 'Nova was not sampling']]);
    }, hideTip);
    const share = el('span', {class: 'pct', text: pct(uptime(data.series?.[id]))});
    if (!small) { rows.push(el('span', {class: 'name', text: NAMES[id]}), svg, share); continue; }
    const app = apps.find(a => a.id === id) || {id, status: 'unknown', metrics: {}, data: {}};
    const status = state.failed ? 'unknown' : app.status, fault = !state.failed && app.repair && FAULT[app.repair.fault];
    const [info, kind, hover] = rowInfo(app);
    rows.push(el('span', {class: 'name', style: {'--c': color(id)}, title: NAMES[id]}, el('i', {class: 'dot'}), el('span', {text: NAMES[id]})),
      el('span', {class: 'now'}, el('i', {class: `shape ${status === 'unknown' ? 'neutral' : status}`}), el('span', {text: fault || STATUS[status] || status})),
      el('span', {class: 'ms'}, el('b', {text: state.failed ? '-' : String(ms(app.latency_ms))}), el('small', {text: ' ms'})),
      svg, share, el('span', {class: `info ${kind}`, text: info, title: hover}));
  }
  const axis = el('div', {class: 'axis-row'}, ...[24, 18, 12, 6].map(h => el('span', {text: `-${h}h`})), el('span', {text: 'now'}));
  const pad = k => Array.from({length: k}, () => el('span'));
  $('health-chart').classList.toggle('rows', small);
  $('health-chart').replaceChildren(...rows, ...pad(small ? 3 : 1), axis, ...pad(small ? 2 : 1));
}

function niceMax(v) {
  if (!(v > 0)) return 10;
  const step = 10 ** Math.floor(Math.log10(v)), f = v / step;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * step;
}

function renderLatency(data) {
  // Compact: the health rows' colour dots and response times stand in for the legend and end labels.
  const box = $('latency-chart'), W = box.clientWidth, H = box.clientHeight, phone = MOBILE.matches, small = useRows();
  // A TV (tv.js) draws the chart's labels at 16 px instead of 11: wider margins and spacing to match.
  const tv = !!document.documentElement?.classList.contains('tv'), line = tv ? 20 : 13, lift = tv ? 6 : 4;
  const times = slots(data), maps = Object.fromEntries(APPS.map(id => [id, indexed(data.series?.[id])]));
  // The latest bucket with a value, per app: right-edge labels, or in the legend on a phone.
  const latest = id => { for (let i = times.length - 1; i >= 0; i--) { const v = maps[id].get(times[i])?.[4]; if (num(v)) return v; } return null; };
  $('latency-legend').replaceChildren(...APPS.map(id => el('span', {style: {'--c': color(id)}}, el('i'), el('span', {text: NAMES[id]}),
    phone && num(latest(id)) ? el('b', {text: `${ms(latest(id))}`}) : null)));
  const values = APPS.flatMap(id => [...maps[id].values()].map(r => r[4]).filter(num));
  if (!values.length || W < 50 || H < 50) { box.replaceChildren(el('div', {class: 'empty', text: 'Collecting response times'})); return; }
  const L = phone ? 34 : tv ? 58 : 40, R = phone ? 6 : small ? 10 : tv ? 150 : 84, T = 6, B = tv ? 28 : 20, pw = W - L - R, ph = H - T - B;
  // Scale to the 99th percentile so one timeout spike cannot flatten the rest; spikes pin to the top edge.
  const sorted = values.slice().sort((a, b) => a - b), top = niceMax(sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.99))] * 1.1);
  const X = i => L + i / (times.length - 1) * pw, Y = v => T + ph - Math.min(v, top) / top * ph;
  const svg = el('svg:svg', {width: W, height: H, 'data-h': H, role: 'img', 'aria-label': 'Response time per app, last 24 hours'});
  for (let k = 0; k <= 4; k++) {
    const v = top * k / 4, y = Y(v);
    svg.append(el('svg:line', {class: k ? 'grid' : 'base', x1: L, x2: L + pw, y1: y, y2: y}), el('svg:text', {x: L - 6, y: y + lift, 'text-anchor': 'end', text: v >= 10 || !v ? String(Math.round(v)) : v.toFixed(1)}));
  }
  // Time ticks on whole hours of buckets, spaced so the labels never run into each other or 'now'.
  const perHour = Math.max(1, Math.round(3600 / (data.bucket_seconds || 300))), gap = pw / Math.max(1, times.length - 1);
  const step = perHour * ([1, 2, 3, 4, 6, 8, 12].find(h => h * perHour * gap >= (tv ? 100 : 64)) || 12);
  for (let i = 0; i < times.length; i += step) {
    if (X(times.length - 1) - X(i) < (tv ? 80 : 48)) break;
    svg.append(el('svg:text', {x: X(i), y: H - 4, 'text-anchor': i ? 'middle' : 'start', text: clock(times[i])}));
  }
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
  for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + line);
  for (let i = ends.length - 1; i >= 0; i--) ends[i].y = Math.min(ends[i].y, T + ph - (ends.length - 1 - i) * line);
  if (!phone && !small) for (const e of ends) svg.append(el('svg:text', {class: 'end', x: L + pw + 8, y: e.y + lift, text: `${NAMES[e.id]} ${ms(e.v)}`}));
  const cross = el('svg:line', {class: 'cross', y1: T, y2: T + ph, x1: L, x2: L, visibility: 'hidden'});
  const hit = el('svg:rect', {x: L, y: T, width: pw, height: ph, fill: 'transparent'});
  svg.append(cross, hit);
  scrub(hit, e => {
    const r = svg.getBoundingClientRect(), x = (e.clientX - r.left) * W / r.width;
    const i = Math.max(0, Math.min(times.length - 1, Math.round((x - L) / pw * (times.length - 1))));
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    showTip(e, `${clock(times[i])} - ${clock(times[i] + (data.bucket_seconds || 300))}`,
      APPS.map(id => { const row = maps[id].get(times[i]); return [color(id), NAMES[id], row && num(row[4]) ? `${ms(row[4])} ms (max ${ms(row[5])})` : 'no data']; }));
  }, () => { cross.setAttribute('visibility', 'hidden'); hideTip(); });
  box.replaceChildren(svg);
}

// The tab title names what is wrong first, so it reads even when the title is cut short.
function renderTitle(apps) {
  const counts = {up: 0, degraded: 0, down: 0};
  for (const id of APPS) { const a = apps.find(x => x.id === id); if (a && a.status in counts) counts[a.status]++; }
  const worst = counts.down ? 'down' : counts.degraded ? 'degraded' : counts.up ? 'up' : 'neutral';
  const text = counts.down || counts.degraded
    ? [counts.down && `${counts.down} down`, counts.degraded && `${counts.degraded} degraded`].filter(Boolean).join(', ')
    : counts.up === APPS.length ? `All ${APPS.length} up` : `${counts.up} of ${APPS.length} up`;
  document.title = state.failed ? 'Connection lost' : worst === 'up' ? 'All systems up' : text;
}

function render() {
  if (!state.data) return;
  renderTitle(state.data.apps || []);
  const series = state.data.series || {};
  renderTiles(state.data.apps || [], series);
  renderHealth(state.data);
  renderLatency(state.data);
}

// AbortSignal.timeout arrived in Safari 16; older iPhones get the same with a controller.
function timeout(ms) {
  if (AbortSignal.timeout) return AbortSignal.timeout(ms);
  const c = new AbortController(); setTimeout(() => c.abort(), ms); return c.signal;
}

async function refresh() {
  try {
    const response = await fetch('/api/dashboard', {cache: 'no-store', signal: timeout(8000)});
    if (typeof NovaPoll !== 'undefined') NovaPoll.seen(response);   // signed out over the internet: to the sign-in page (poll.js)
    if (!response.ok) throw Error('HTTP ' + response.status);
    state.data = await response.json();   // a sign-in page instead of JSON throws, and counts as a failed check
    state.failed = false;
    misses = 0;
    const listed = (state.data.apps || []).filter(a => a && /^[a-z][a-z0-9_-]*$/.test(a.id));
    if (listed.length) {
      APPS = listed.map(a => a.id);
      for (const a of listed) if (!NAMES[a.id]) NAMES[a.id] = String(a.name || a.id);
    }
  } catch {
    state.failed = true;
    misses++;
  }
  render();
}

// A hidden tab asks nothing; it catches up the moment it is shown. A server that does not answer is
// asked less and less often: every failure in a row doubles the wait, up to a minute.
let timer, misses = 0;
async function loop() {
  clearTimeout(timer);
  if (document.hidden) return;
  await refresh();
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(loop, Math.min(60000, 5000 * 2 ** misses));
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) loop(); else clearTimeout(timer); });
let resizing;
const redraw = () => { clearTimeout(resizing); resizing = setTimeout(() => state.data && renderLatency(state.data), 80); };
window.addEventListener('resize', redraw);
SHORT.addEventListener?.('change', () => render());  // switches between tiles and compact rows
MOBILE.addEventListener?.('change', () => render());
if (typeof ResizeObserver === 'function') new ResizeObserver(redraw).observe($('latency-chart'));
loop();
