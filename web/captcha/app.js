// Human-check desk: the queue, and a live view of one paused tab (frames in, mouse and keys out).
'use strict';
const $ = id => document.getElementById(id);
let current = null, socket = null, frame = { w: 0, h: 0 }, timer = null;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function ago(iso) {
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  return s < 60 ? 'just now' : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`;
}
function left(iso) {
  const m = Math.round((Date.parse(iso) - Date.now()) / 60000);
  return m > 0 ? `expires in ${m} min` : 'expiring';
}
async function api(path, method = 'GET') {
  const r = await fetch(path, { method, headers: { Accept: 'application/json' }, credentials: 'same-origin' });
  if (r.status === 401) { location.href = '/login'; throw new Error('signed out'); }
  return r.json();
}

function row(item, open) {
  const r = el('div', 'row');
  const top = el('div');
  top.append(el('span', 'site', item.site), ' ', el('span', `state ${item.state}`, item.state));
  r.append(top);
  r.append(el('div', 'meta', `${item.job} - ${item.doing}`));
  const meta = `${item.kind} - added ${ago(item.added_at)}` + (open && item.expires_at ? ` - ${left(item.expires_at)}` : '')
    + (item.note ? ` - ${item.note}` : '');
  r.append(el('div', 'meta', meta));
  if (open) {
    const acts = el('div', 'acts');
    const go = el('button', 'go', 'Open');
    go.disabled = !item.live;
    go.onclick = () => openLive(item);
    acts.append(go);
    r.append(acts);
  }
  return r;
}

async function refresh() {
  if (current) return;
  let data;
  try { data = await api('/api/items'); } catch (e) { return; }
  const open = $('open'), recent = $('recent');
  open.replaceChildren(...(data.open.length ? data.open.map(i => row(i, true)) : [el('div', 'empty', 'Nothing waiting.')]));
  recent.replaceChildren(...(data.recent.length ? data.recent.map(i => row(i, false)) : [el('div', 'empty', 'None yet.')]));
  $('count').textContent = data.open.length ? `${data.open.length} waiting` : '';
  document.title = data.open.length ? `(${data.open.length}) Human checks` : 'Human checks';
  const want = Number(location.hash.slice(1));
  if (want) {
    const item = data.open.find(i => i.id === want && i.live);
    history.replaceState(null, '', '/');
    if (item) openLive(item);
  }
}

function note(text) { $('note').textContent = text || ''; $('note').hidden = !text; }

function openLive(item) {
  current = item;
  $('queue').hidden = true; $('live').hidden = false;
  $('l-site').textContent = item.site; $('l-job').textContent = `${item.job} - ${item.doing}`;
  $('l-url').textContent = item.url;
  note(item.note && item.tries ? item.note : '');
  $('done').disabled = false;
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  socket = new WebSocket(`${proto}//${location.host}/api/items/${item.id}/live`);
  socket.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.t === 'frame') {
      frame = { w: m.w, h: m.h };
      $('screen').src = `data:image/jpeg;base64,${m.data}`;
      if (m.url) $('l-url').textContent = m.url;
    }
  };
  socket.onclose = () => { if (current && current.id === item.id) note('The live view closed. The tab may be gone; go back to the queue.'); };
  $('screen').focus();
}

function closeLive() {
  current = null;
  if (socket) { socket.onclose = null; socket.close(); socket = null; }
  $('screen').removeAttribute('src');
  $('live').hidden = true; $('queue').hidden = false;
  refresh();
}

function send(m) { if (socket && socket.readyState === 1) socket.send(JSON.stringify(m)); }
function mods(e) { return (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0); }
function at(e) {
  const r = $('screen').getBoundingClientRect();
  return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height };
}
const BUTTON = ['left', 'middle', 'right'];
let lastMove = 0, clicks = { t: 0, n: 0, x: 0, y: 0 };

const view = $('screen');
view.addEventListener('pointerdown', e => {
  e.preventDefault(); view.focus(); view.setPointerCapture(e.pointerId);
  const p = at(e), now = Date.now();
  const near = Math.abs(p.x - clicks.x) < 0.01 && Math.abs(p.y - clicks.y) < 0.01;
  clicks = { t: now, n: now - clicks.t < 400 && near ? Math.min(clicks.n + 1, 3) : 1, x: p.x, y: p.y };
  send({ t: 'm', e: 'move', ...p, b: 'none', mod: mods(e) });
  send({ t: 'm', e: 'down', ...p, b: BUTTON[e.button] || 'left', bs: e.buttons, c: clicks.n, mod: mods(e) });
});
view.addEventListener('pointerup', e => {
  e.preventDefault();
  send({ t: 'm', e: 'up', ...at(e), b: BUTTON[e.button] || 'left', bs: e.buttons, c: clicks.n, mod: mods(e) });
});
view.addEventListener('pointermove', e => {
  const now = Date.now();
  if (now - lastMove < 33) return;
  lastMove = now;
  send({ t: 'm', e: 'move', ...at(e), b: e.buttons & 1 ? 'left' : 'none', bs: e.buttons, mod: mods(e) });
});
view.addEventListener('contextmenu', e => e.preventDefault());
view.addEventListener('wheel', e => {
  e.preventDefault();
  send({ t: 'w', ...at(e), dx: e.deltaX, dy: e.deltaY, mod: mods(e) });
}, { passive: false });
view.addEventListener('keydown', e => {
  if (e.key === 'Tab' || e.key.length === 1 || /^(Enter|Backspace|Delete|Escape|Arrow|Home|End|Page)/.test(e.key)) e.preventDefault();
  const text = e.key === 'Enter' ? '\r' : (e.key.length === 1 && !e.ctrlKey && !e.metaKey ? e.key : '');
  send({ t: 'k', e: 'down', key: e.key, code: e.code, kc: e.keyCode, text, mod: mods(e) });
});
view.addEventListener('keyup', e => send({ t: 'k', e: 'up', key: e.key, code: e.code, kc: e.keyCode, mod: mods(e) }));
view.addEventListener('paste', e => {
  e.preventDefault();
  send({ t: 'text', v: (e.clipboardData || window.clipboardData).getData('text') });
});

$('typebar').addEventListener('submit', e => {
  e.preventDefault();
  const v = $('typed').value;
  if (v) send({ t: 'text', v });
  $('typed').value = '';
});
$('enter').onclick = () => {
  send({ t: 'k', e: 'down', key: 'Enter', code: 'Enter', kc: 13, text: '\r', mod: 0 });
  send({ t: 'k', e: 'up', key: 'Enter', code: 'Enter', kc: 13, mod: 0 });
};
$('back').onclick = closeLive;
$('cancel').onclick = async () => {
  if (!current || !confirm('Give up on this check? The job stops.')) return;
  await api(`/api/items/${current.id}/cancel`, 'POST');
  closeLive();
};
$('done').onclick = async () => {
  if (!current) return;
  $('done').disabled = true;
  note('Checking the page...');
  let r;
  try { r = await api(`/api/items/${current.id}/done`, 'POST'); } catch (e) { $('done').disabled = false; return; }
  if (r.state === 'waiting') {
    note('The check is still there. Finish it, then press Done again.');
    $('done').disabled = false;
  } else {
    closeLive();
  }
};

refresh();
timer = setInterval(refresh, 5000);
window.addEventListener('hashchange', refresh);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
