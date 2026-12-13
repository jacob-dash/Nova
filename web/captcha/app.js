// Human-check desk: the queue, and a live view of one paused tab (frames in, mouse and keys out).
'use strict';
const $ = id => document.getElementById(id);
let current = null, socket = null, gotFrame = false;

const OUTCOME = {
  solved: 'Passed. The job carries on.',
  blocked: 'The site refused the browser. The job stopped there and Nova was told.',
  lost: 'The tab was gone, so the job could not carry on.',
  cancelled: 'Cancelled. The job stops there.',
  expired: 'This check waited too long and was given up.',
};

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
  return m > 1 ? `expires in ${m} min` : 'about to expire';
}
const GOOD = new Set([OUTCOME.solved]);
function flash(text) {
  $('flash').textContent = text || '';
  $('flash').hidden = !text;
  $('flash').classList.toggle('good', GOOD.has(text));
}
function badge(state) {
  $('l-state').textContent = state;
  $('l-state').className = `state ${state}`;
}
function note(text, reconnect = false) {
  $('note-text').textContent = text || '';
  $('note').hidden = !text;
  $('reconnect').hidden = !reconnect;
}

// Every call answers {ok, status, data} and never throws: errors become words on the page.
async function api(path, method = 'GET') {
  let r;
  try {
    r = await fetch(path, { method, headers: { Accept: 'application/json' }, credentials: 'same-origin' });
  } catch (e) {
    return { ok: false, status: 0, error: 'No connection to the desk. Check your network and try again.' };
  }
  if (r.status === 401) { location.href = '/login'; return { ok: false, status: 401, error: 'Signed out.' }; }
  let data = null;
  try { data = await r.json(); } catch (e) { /* the gateway's own error pages are HTML */ }
  if (!r.ok) {
    const error = (data && data.error) || (r.status >= 500 ? 'Nova is not answering right now (she may be restarting).'
      : `The desk refused that (${r.status}).`);
    return { ok: false, status: r.status, error };
  }
  return { ok: true, status: r.status, data };
}

async function later(item) {
  const say = current ? note : flash;
  const res = await api(`/api/items/${item.id}/later`, 'POST');
  if (!res.ok) return say(res.error);
  say(`Put off: ${left(res.data.expires_at)}.`);
  if (!current) refresh();
}

async function retry(item, button) {
  button.disabled = true;
  flash('Opening the page again...');
  const res = await api(`/api/items/${item.id}/retry`, 'POST');
  if (!res.ok) { flash(res.error); return refresh(); }
  const d = res.data;
  flash(d.state === 'waiting' ? `Opened again in tab ${d.tab}, and it shows a check again (below).`
    : d.state === 'blocked' ? 'Opened again, but the site refused the browser. Nothing else is tried.'
    : `Opened again in tab ${d.tab}. Nova was told to carry on there.`);
  refresh();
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
    if (item.live) {
      const go = el('button', 'go', 'Open');
      go.onclick = () => openLive(item);
      acts.append(go);
    } else {
      acts.append(el('span', 'muted', 'Tab gone'));
    }
    if (item.can_later) {
      const put = el('button', 'quiet', 'Later');
      put.title = 'Put off the expiry by 30 minutes';
      put.onclick = () => later(item);
      acts.append(put);
    }
    r.append(acts);
  } else if (item.can_retry) {
    const acts = el('div', 'acts');
    const again = el('button', 'quiet', 'Retry');
    again.title = 'Open this job\'s page again in Nova\'s browser and tell her to carry on';
    again.onclick = () => retry(item, again);
    acts.append(again);
    r.append(acts);
  }
  return r;
}

let statsAt = 0;
async function loadStats(force = false) {
  if (!$('by-site').open || (!force && Date.now() - statsAt < 30000)) return;
  statsAt = Date.now();
  const res = await api('/api/stats');
  if (!res.ok) return $('sites').replaceChildren(el('div', 'empty', res.error));
  const sites = res.data.sites;
  if (!sites.length) return $('sites').replaceChildren(el('div', 'empty', 'No checks in that time.'));
  const table = el('table');
  const head = el('tr');
  for (const h of ['Site', 'Checks', 'Solved', 'Gave up', 'Blocked', 'Median to solve', 'Last']) head.append(el('th', '', h));
  table.append(head);
  for (const s of sites) {
    const tr = el('tr');
    tr.append(el('td', '', s.site), el('td', '', String(s.checks)), el('td', '', String(s.solved)),
      el('td', '', String(s.gave_up)), el('td', '', String(s.blocked)),
      el('td', '', s.median_minutes === null ? '-' : `${s.median_minutes} min`), el('td', '', ago(s.last_at)));
    table.append(tr);
  }
  $('sites').replaceChildren(table);
}
$('by-site').addEventListener('toggle', () => loadStats(true));

async function refresh() {
  const res = await api('/api/items');
  if (!res.ok) { if (current) note(res.error); else flash(res.error); return null; }
  const data = res.data;
  document.title = data.open.length ? `(${data.open.length}) Human checks` : 'Human checks';
  if (current) { watchCurrent(data); return data; }
  loadStats();
  $('open').replaceChildren(...(data.open.length ? data.open.map(i => row(i, true)) : [el('div', 'empty', 'Nothing waiting.')]));
  $('recent').replaceChildren(...(data.recent.length ? data.recent.map(i => row(i, false)) : [el('div', 'empty', 'None yet.')]));
  $('count').textContent = data.open.length ? `${data.open.length} waiting` : '';
  const want = Number(location.hash.slice(1));
  if (want) {
    history.replaceState(null, '', '/');
    const item = data.open.find(i => i.id === want);
    if (item && item.live) openLive(item);
    else if (!item) flash('That check is no longer waiting.');
  }
  return data;
}

// While a tab is open live: follow its state, so an expiry or an outcome shows here too.
function watchCurrent(data) {
  const item = data.open.find(i => i.id === current.id);
  if (!item) {
    const done = data.recent.find(i => i.id === current.id);
    return closeLive(done ? (OUTCOME[done.state] || `This check ended: ${done.state}.`) : 'This check is no longer waiting.');
  }
  current = item;
  badge(item.state);
  if (item.note && $('note').hidden && item.tries) note(item.note);
}

function openLive(item) {
  current = item;
  flash('');
  $('queue').hidden = true; $('live').hidden = false;
  $('l-site').textContent = item.site;
  $('l-job').textContent = `${item.job} - ${item.doing}`;
  $('l-url').textContent = item.url;
  badge(item.state);
  note(item.note && item.tries ? item.note : '');
  $('done').disabled = false; $('cancel').disabled = false;
  $('later').hidden = !item.can_later;
  connect();
}

function connect() {
  if (!current) return;
  const item = current;
  gotFrame = false;
  $('screen').hidden = true; $('waiting').hidden = false;
  $('waiting').textContent = 'Connecting to the tab...';
  note('');
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  socket = new WebSocket(`${proto}//${location.host}/api/items/${item.id}/live`);
  socket.onmessage = ev => {
    let m;
    try { m = JSON.parse(ev.data); } catch (e) { return; }
    if (m.t !== 'frame') return;
    if (!gotFrame) { gotFrame = true; $('waiting').hidden = true; $('screen').hidden = false; $('screen').focus(); }
    $('screen').src = `data:image/jpeg;base64,${m.data}`;
    if (m.url) $('l-url').textContent = m.url;
  };
  socket.onclose = ev => {
    if (!current || current.id !== item.id) return;
    socket = null;
    if (ev.code === 4410) return closeLive('This check just ended.', item.id);
    if (ev.code === 4404) return closeLive('That check is gone.');
    if (ev.code === 4403 || (!gotFrame && ev.code === 1006)) {
      // Refused at the door: usually a sign-in that ran out. A page load goes through sign-in again.
      $('waiting').textContent = 'Not signed in any more.';
      return note('Your sign-in ran out. Reload the page to sign in again.');
    }
    $('waiting').hidden = false; $('screen').hidden = true;
    $('waiting').textContent = 'The live view dropped.';
    note('The live view dropped. The check is still waiting.', true);
  };
}

// ended: the id of a check that ended under the view; its outcome replaces the message once known.
async function closeLive(message, ended) {
  const was = current;
  current = null;
  if (socket) { socket.onclose = null; socket.close(); socket = null; }
  $('screen').removeAttribute('src');
  $('live').hidden = true; $('queue').hidden = false;
  note('');
  flash(message || '');
  if (!was) return;
  const data = await refresh();
  const done = ended && data && data.recent.find(i => i.id === ended);
  if (done && OUTCOME[done.state]) flash(OUTCOME[done.state]);
}

function send(m) { if (socket && socket.readyState === 1) socket.send(JSON.stringify(m)); }
// Each shown frame is acked, so the desk sends the next only then and can lower the picture on a slow link.
$('screen').addEventListener('load', () => { if ($('screen').src) send({ t: 'ack' }); });
function tap(key, code, kc) {
  send({ t: 'k', e: 'down', key, code, kc, mod: 0 });
  send({ t: 'k', e: 'up', key, code, kc, mod: 0 });
}
function mods(e) { return (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0); }
// Only where on the picture, as a fraction: the tab never learns this screen's size.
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
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') return;   // the paste event sends it
  if (e.key === 'Tab' || e.key.length === 1 || /^(Enter|Backspace|Delete|Escape|Arrow|Home|End|Page)/.test(e.key)) e.preventDefault();
  const text = e.key === 'Enter' ? '\r' : (e.key.length === 1 && !e.ctrlKey && !e.metaKey ? e.key : '');
  send({ t: 'k', e: 'down', key: e.key, code: e.code, kc: e.keyCode, text, mod: mods(e) });
});
view.addEventListener('keyup', e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') return;
  send({ t: 'k', e: 'up', key: e.key, code: e.code, kc: e.keyCode, mod: mods(e) });
});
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
$('backspace').onclick = () => tap('Backspace', 'Backspace', 8);
$('tabkey').onclick = () => tap('Tab', 'Tab', 9);
$('later').onclick = () => { if (current) later(current); };
$('reconnect').onclick = connect;
$('back').onclick = () => closeLive();
$('cancel').onclick = async () => {
  if (!current || !confirm('Give up on this check? The job stops there.')) return;
  $('cancel').disabled = true;
  const res = await api(`/api/items/${current.id}/cancel`, 'POST');
  if (!res.ok) { $('cancel').disabled = false; return note(res.error); }
  closeLive(OUTCOME[res.data.state] || OUTCOME.cancelled);
};
$('done').onclick = async () => {
  if (!current) return;
  $('done').disabled = true;
  note('Checking the page...');
  badge('checking');
  const res = await api(`/api/items/${current.id}/done`, 'POST');
  $('done').disabled = false;
  if (!res.ok) { badge(current.state); return note(res.error); }
  if (res.data.state === 'waiting') {
    badge('waiting');
    return note('The check is still there. Finish it, then press Done again.');
  }
  closeLive(OUTCOME[res.data.state] || `This check ended: ${res.data.state}.`);
};

refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 5000);
window.addEventListener('hashchange', refresh);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
