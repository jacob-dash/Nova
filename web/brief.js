// The morning brief page: draws /api/brief (see app/brief.py) on one screen.
// It keeps itself current: every minute it asks for the brief again (the
// server rebuilds it every five), and `!brief` in Nova's chat or on Discord
// gathers a fresh one. R refreshes now.
const $ = (id) => document.getElementById(id);
const h = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined && text !== null) el.textContent = text;
  return el;
};
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const md = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
const pct = (v) => (typeof v === 'number' ? `${v >= 0 ? '+' : ''}${v.toFixed(2)}%` : '—');
const price = (v) => (typeof v !== 'number' ? '' : Math.abs(v) >= 1000 ? v.toLocaleString(undefined, { maximumFractionDigits: 0 }) : v.toLocaleString(undefined, { maximumFractionDigits: 2 }));
let last = null;

function card(id, sec, aside = '') {
  const el = $(id);
  const body = el.querySelector('.body');
  body.replaceChildren();
  const head = el.querySelector('h2');
  head.querySelector('.aside')?.remove();
  if (aside) head.append(h('span', 'aside', aside));
  if (!sec) return null;
  if (sec.skipped) { body.append(h('p', 'note', sec.skipped)); return null; }
  if (sec.error) { body.append(h('p', 'err', `Unavailable: ${sec.error}`)); return null; }
  return body;
}

function item(tone, title, meta, gist, project, link) {
  const row = h('div', 'item');
  row.append(h('span', `dot ${tone}`));
  const t = h('span', 'title');
  if (project) t.append(h('span', 'proj', project));
  if (link && /^https?:\/\//.test(link)) { const a = h('a', '', title); a.href = link; a.target = '_blank'; a.rel = 'noopener'; t.append(a); }
  else t.append(document.createTextNode(title));
  row.append(t, h('span', 'meta', meta));
  if (gist) row.append(h('span', 'gist', gist));
  return row;
}

function group(label, rows) {
  const box = h('div', 'items');
  box.append(h('div', 'label', label), ...rows);
  return box;
}

// Rows that may be dropped when a card is too full: priority 2 goes first.
// The group's "more" line counts what was dropped.
function trimmable(el, priority, more) { el.classList.add('trim'); el.dataset.p = priority; if (more) el.moreLine = more; return el; }
function moreLine(template, already = 0) {
  const p = h('p', 'note more');
  p.dataset.n = already; p.dataset.tpl = template;
  p.textContent = template.replace('{n}', already); p.hidden = !already;
  return p;
}
function fit(body) {
  const over = () => body.scrollHeight > body.clientHeight + 2;
  const items = [...body.querySelectorAll('.trim')].sort((a, b) => a.dataset.p - b.dataset.p);
  while (over() && items.length) {
    const it = items.pop();
    const more = it.moreLine;
    it.remove();
    if (more) { more.dataset.n = Number(more.dataset.n) + 1; more.textContent = more.dataset.tpl.replace('{n}', more.dataset.n); more.hidden = false; }
  }
  body.classList.toggle('clipped', over());
}

function agents(a, since) {
  const body = card('agents', a);
  if (!body) return;
  const c = a.counts;
  const counts = h('div', 'counts');
  for (const [n, label, tone] of [[c.waiting + 0, 'waiting on you', 'warn'], [c.failed, 'failed', 'bad'], [c.finished, 'finished', 'ok'], [c.working, 'working', 'info']]) {
    const box = h('div', `count ${tone}${n ? '' : ' zero'}`);
    box.append(h('b', '', n), h('span', '', label));
    counts.append(box);
  }
  body.append(counts);
  if (a.projects?.length) {
    const chips = h('div', 'chips');
    chips.append(...a.projects.map((p) => h('span', 'chip', p)));
    if (c.started) { const s = h('span', 'chip', 'new threads'); s.append(h('b', '', c.started)); chips.append(s); }
    body.append(chips);
  }
  if (a.needs.length) body.append(group('Needs you', a.needs.map((x) => item(x.why === 'waiting on you' ? 'warn' : 'bad', x.title, `${x.why} · ${x.ago}`, x.gist, x.project, x.link))));
  if (a.working.length) body.append(group('Still working', a.working.map((x) => trimmable(item('info', x.title, `updated ${x.ago}`, '', x.project, x.link), 1))));
  if (a.done.length) {
    const more = moreLine('…and {n} more finished', a.more_done);
    body.append(group('Finished', [...a.done.map((x) => trimmable(item('ok', x.title, x.ago, x.gist, x.project, x.link), 2, more)), more]));
  }
  if (!a.needs.length && !a.done.length && !a.working.length) {
    body.append(h('p', 'quiet', `All quiet since ${since}. Nothing finished, failed or started.`));
    if (a.earlier?.length) {
      const g = group('Last finished', a.earlier.map((x) => item('ok', x.title, x.ago, x.gist, x.project, x.link)));
      g.classList.add('dim');
      body.append(g);
    }
  }
}

function today(t) {
  const body = card('today', t);
  if (!body) return;
  for (const hol of t.holidays) {
    const box = h('div', 'holiday');
    const text = h('div');
    text.append(h('b', '', hol.name), h('small', '', 'Holiday'));
    box.append(h('span', 'icon', hol.icon), text);
    body.append(box);
  }
  const rows = h('div', 'rows');
  // Calendar events and reminders (Nova's and Discord's !remind) in one timeline.
  const timeline = [
    ...t.events.map((e) => ({ at: e.at || 0, when: e.time, what: e.place ? `${e.title} · ${e.place}` : e.title, cls: '' })),
    ...t.reminders.map((r) => ({ at: r.at, when: r.time, what: r.text, cls: `${r.late ? 'late' : ''} ${r.important ? 'key' : ''}` })),
  ].sort((a, b) => a.at - b.at);
  const add = (when, what, cls = '') => { const r = h('div', `row ${cls}`); r.append(h('span', 'when', when), h('span', 'what', what)); rows.append(r); };
  for (const x of timeline) add(x.when, x.what, x.cls);
  for (const x of t.anime) add(x.time, `📺 ${x.title} — episode ${x.episode}`);
  if (rows.children.length) body.append(rows);
  else body.append(h('p', 'free', t.holidays.length ? 'Nothing else on the calendar. Enjoy the day off.' : 'Nothing on the calendar today.'));
  if (t.upcoming?.length) {
    const ahead = h('div', 'rows');
    for (const u of t.upcoming) {
      const r = h('div', `row ${u.important ? 'key' : ''}`);
      r.append(h('span', 'when', u.time ? `${u.day} · ${u.time}` : u.day), h('span', 'what', u.icon ? `${u.icon} ${u.title}` : u.title));
      ahead.append(r);
    }
    body.append(group('Coming up', [ahead]));
  }
  for (const n of t.notes || []) body.append(h('p', 'note', n));
}

// Weather icons, drawn rather than emoji: a sun (or a moon at night), clouds
// light or dark, and rain, drizzle, snow, fog or lightning under them. code is
// the WMO weather code Open-Meteo reports.
const CLOUD = 'M17 48h30a11 11 0 0 0 1.5-21.9A15 15 0 0 0 20.2 24 12 12 0 0 0 17 48z';
function wx(code, day = true) {
  code = Number(code) || 0;
  const sun = (x, y, r) => `<g transform="translate(${x} ${y})"><g stroke="#ffc53d" stroke-width="3" stroke-linecap="round">${
    [0, 45, 90, 135, 180, 225, 270, 315].map((a) => `<line x1="0" y1="${-(r + 5)}" x2="0" y2="${-(r + 10)}" transform="rotate(${a})"/>`).join('')
  }</g><circle r="${r}" fill="url(#wx-sun)"/></g>`;
  const moon = (x, y, r) => `<g transform="translate(${x} ${y}) rotate(-25)"><path d="M0 ${-r}A${r} ${r} 0 0 0 0 ${r}A${r * .32} ${r} 0 0 1 0 ${-r}z" fill="url(#wx-moon)"/></g>`;
  const orb = (x, y, r) => (day ? sun(x, y, r) : moon(x, y, r));
  const cloud = (dark = false, t = '') => `<path d="${CLOUD}" fill="url(#${dark ? 'wx-cloud-dark' : 'wx-cloud'})" ${t ? `transform="${t}"` : ''}/>`;
  const drops = (n, len = 7, color = '#58a6ff') => Array.from({ length: n }, (_, i) =>
    `<line x1="${22 + i * 9}" y1="${52 + (i % 2) * 3}" x2="${19 + i * 9}" y2="${52 + len + (i % 2) * 3}" stroke="${color}" stroke-width="3" stroke-linecap="round"/>`).join('');
  const flakes = (n) => Array.from({ length: n }, (_, i) => `<circle cx="${22 + i * 9}" cy="${56 + (i % 2) * 4}" r="2.6" fill="#e8f1ff"/>`).join('');
  let body;
  if (code === 0) body = orb(32, 32, 13);
  else if (code === 1) body = orb(day ? 28 : 30, 27, 14) + cloud(false, 'translate(24 26) scale(.55)');
  else if (code === 2) body = orb(day ? 24 : 26, 22, 12) + cloud(false, 'translate(4 6) scale(.9)');
  else if (code === 3) body = cloud(true, 'translate(-6 -8) scale(.9)') + cloud();
  else if (code === 45 || code === 48) body = cloud(false, 'translate(0 -6)') + [48, 54, 60].map((y, i) =>
    `<line x1="${14 + i * 3}" y1="${y}" x2="${50 - i * 3}" y2="${y}" stroke="#b8c2cf" stroke-width="3" stroke-linecap="round"/>`).join('');
  else if (code >= 95) body = cloud(true, 'translate(0 -6)') + '<path d="M33 44l-7 11h6l-4 10 11-14h-6l4-7z" fill="#ffc53d"/>' + drops(2, 6).replace(/x1="22/g, 'x1="18').replace(/x1="31/g, 'x1="45');
  else if ((code >= 71 && code <= 77) || code === 85 || code === 86) body = cloud(false, 'translate(0 -6)') + flakes(4);
  else if (code >= 51 && code <= 57) body = (code < 55 ? orb(24, 22, 9) : '') + cloud(false, 'translate(0 -6)') + drops(3, 5, '#7fb6ff');
  else if (code >= 61) body = cloud(code >= 63, 'translate(0 -6)') + drops(code >= 65 || code === 82 ? 4 : 3, 8);
  else body = cloud();
  return `<svg class="wx" viewBox="0 0 64 64" aria-hidden="true">${body}</svg>`;
}
const svg = (html) => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstChild; };

function weather(w) {
  const body = card('weather', w, w && !w.skipped && !w.error ? `${w.source === 'ip' ? 'Near ' : ''}${w.place}` : '');
  const glance = $('glance');
  glance.replaceChildren();
  if (!body) return;
  const today = w.days[0];
  glance.append(svg(wx(w.now.code, w.now.day)), h('span', 'big', `${w.now.temp}°`), h('span', '', `${today.hi}° / ${today.lo}°`));

  const top = h('div', 'wtop');
  const left = h('div');
  left.append(h('div', 'temp', `${w.now.temp}°`), h('div', 'sky', `${w.now.sky ? w.now.sky[0].toUpperCase() + w.now.sky.slice(1) : ''} · feels ${w.now.feels}°`));
  const facts = h('div', 'facts');
  for (const [k, v] of [['High / low', `${today.hi}° / ${today.lo}°`], ['Rain', `${today.rain ?? 0}%`], ['Wind', `${w.now.wind} mph`],
    ['Humidity', `${w.now.humidity}%`], ['Sunrise', w.sun.rise], ['Sunset', w.sun.set]]) facts.append(h('span', '', k), h('b', '', v));
  top.append(svg(wx(w.now.code, w.now.day)), left, facts);
  body.append(top);

  const hours = h('div', 'hours');
  for (const x of w.hours.slice(0, 8)) {
    const d = h('div');
    d.append(h('span', '', x.time), svg(wx(x.code, x.day)), h('b', '', `${x.temp}°`), h('span', x.rain >= 20 ? 'wet' : 'wet dry', x.rain >= 20 ? `${x.rain}%` : ' '));
    hours.append(d);
  }
  body.append(hours);

  const lo = Math.min(...w.days.map((d) => d.lo)), hi = Math.max(...w.days.map((d) => d.hi)), span = Math.max(1, hi - lo);
  const days = h('div', 'days');
  for (const d of w.days) {
    const row = h('div', 'day');
    const range = h('div', 'range');
    const bar = h('i');
    const from = ((d.lo - lo) / span) * 100, width = Math.max(4, ((d.hi - d.lo) / span) * 100);
    bar.style.left = `${from}%`;
    bar.style.width = `${width}%`;
    // The gradient spans the whole week's range, so a warm day is drawn warm.
    bar.style.setProperty('--span', `${(100 / width) * 100}%`);
    bar.style.setProperty('--from', `${(from / (100 - width || 1)) * 100}%`);
    range.append(bar);
    row.append(h('span', '', d.name), svg(wx(d.code, true)), h('span', 'lo', `${d.lo}°`), range, h('span', 'hi', `${d.hi}°`),
      h('span', d.rain >= 20 ? 'rain' : 'rain dry', d.rain >= 20 ? `${d.rain}%` : '—'));
    days.append(row);
  }
  body.append(days);
  if (w.source === 'ip') body.append(h('p', 'where', 'Away from home: showing where this PC seems to be.'));
}

function inbox(i) {
  const body = card('inbox', i, i && !i.skipped && !i.error ? `since ${i.since}` : '');
  if (!body) return;
  const head = h('div', 'inboxhead');
  head.append(h('b', '', i.total), h('span', '', `new${i.unread ? ` · ${i.unread} unread` : ''} · ${i.flagged.length + i.more_flagged} worth a look`));
  body.append(head);
  if (i.flagged.length) {
    const list = h('div');
    for (const m of i.flagged) {
      const row = h('div', 'mail open');
      row.tabIndex = 0;
      row.title = 'Read it here';
      row.addEventListener('click', () => openMail(m));
      row.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); openMail(m); } });
      const tone = m.why === 'important' ? 'warn' : 'info';
      row.append(h('span', `dot ${tone}`), h('span', 'from', m.from));
      row.append(h('span', `tag ${tone}`, `${m.why} · ${m.when}`), h('span', 'subj', m.subject));
      list.append(row);
    }
    body.append(group('Worth a look', [list]));
  }
  if (i.senders.length) {
    const more = moreLine('…and {n} more senders', i.other_senders);
    const rows = i.senders.map((s) => {
      const r = h('div', 'sender');
      r.append(h('span', 'who', s.name), h('span', 'n', s.count > 1 ? `×${s.count}` : ''), h('span', 'subj', s.subject), h('span', 'at', s.when));
      return trimmable(r, 2, more);
    });
    body.append(group('Everything else', [...rows, more]));
  }
}

// ---- the mail popup: the message itself, shown in a sandboxed frame that can
// run no scripts and load nothing from the network (no tracking pixels).
async function openMail(m) {
  closeMail();
  const shade = h('div', 'shade');
  shade.id = 'mail-shade';
  const box = h('div', 'mailbox');
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  const head = h('div', 'mailhead');
  head.append(h('h3', '', m.subject), h('p', 'mailmeta', `${m.from} · ${m.when}`));
  const frame = document.createElement('iframe');
  // This sandbox and the CSP below are what keep mail HTML from running as
  // Nova's own page (which can drive her whole API). The server's clean-up of
  // the HTML is a best effort only: never add allow-scripts, allow-same-origin
  // or allow-forms here.
  frame.setAttribute('sandbox', 'allow-popups allow-popups-to-escape-sandbox');
  frame.className = 'mailbody';
  const actions = h('div', 'mailactions');
  const close = h('button', '', 'Close');
  close.dataset.tvClose = '';   // a TV remote's Back presses it (tv.js)
  close.addEventListener('click', closeMail);
  actions.append(close);
  box.append(head, frame, actions);
  shade.append(box);
  shade.addEventListener('click', (e) => { if (e.target === shade) closeMail(); });
  document.body.append(shade);
  close.focus();
  let mail;
  try {
    const reply = await fetch(`/api/brief/mail/${encodeURIComponent(m.id)}`);
    mail = await reply.json();
    if (!reply.ok) throw new Error(mail.error || `HTTP ${reply.status}`);
  } catch (e) {
    frame.replaceWith(h('p', 'err', `Couldn't open it: ${e.message}`));
    return;
  }
  head.replaceChildren(h('h3', '', mail.subject), h('p', 'mailmeta', `From ${mail.from}`),
    h('p', 'mailmeta', `To ${mail.to}${mail.cc ? ` · Cc ${mail.cc}` : ''} · ${mail.when}`));
  if (mail.attachments?.length) head.append(h('p', 'mailmeta', `Attached: ${mail.attachments.join(', ')}`));
  const guard = "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data: cid:; font-src data:\"><base target=\"_blank\">";
  const look = '<style>html{background:#fff;color:#111;font:15px/1.5 "Segoe UI",system-ui,sans-serif}body{margin:18px;overflow-wrap:anywhere}img{max-width:100%;height:auto}pre{white-space:pre-wrap}</style>';
  // Emails are laid out for ordinary screens: scale them with the page so they read at 4K.
  const zoom = (parseFloat(getComputedStyle(document.documentElement).fontSize) / 16).toFixed(2);
  frame.srcdoc = guard + look + `<style>html{zoom:${Math.max(1, zoom)}}</style>` + (mail.html || `<pre>${esc(mail.text || mail.snippet)}</pre>`);
  if (mail.gmail) {
    const open = h('a', 'button', 'Open in Gmail');
    open.href = mail.gmail; open.target = '_blank'; open.rel = 'noopener';
    actions.prepend(open);
  }
  const seen = h('button', 'primary', 'Seen — take it off the brief');
  seen.addEventListener('click', async () => {
    seen.disabled = true;
    try { await fetch(`/api/brief/mail/${encodeURIComponent(m.id)}/seen`, { method: 'POST' }); } catch { /* the next brief will try again */ }
    closeMail();
    load();
  });
  actions.prepend(seen);
}

function closeMail() { $('mail-shade')?.remove(); }
addEventListener('keydown', (e) => { if (e.key === 'Escape') closeMail(); });

function news(n) {
  const body = card('news', n, n && !n.skipped && !n.error && n.written ? `NewsMap brief · ${n.written}` : '');
  if (!body) return;
  if (n.lead) { const p = h('p', 'lead'); p.innerHTML = md(n.lead); body.append(p); }
  const ul = h('ul', 'bullets');
  for (const b of n.bullets) { const li = h('li'); li.innerHTML = md(b); ul.append(trimmable(li, 1)); }
  body.append(ul);
  if (n.latest?.length) {
    const more = moreLine('…and {n} more on the map');
    const rows = n.latest.map((e) => {
      const r = h('div', 'story');
      r.append(h('span', `sev s${e.severity}`, e.severity), h('span', 'hl', e.headline), h('span', 'at', `${e.place ? e.place + ' · ' : ''}${e.ago}`));
      return trimmable(r, 2, more);
    });
    body.append(group('Since the brief was written', [...rows, more]));
  }
}

function markets(m) {
  const bar = $('markets');
  bar.replaceChildren();
  if (!m || m.skipped || m.error) return;
  const tick = (label, value, change) => {
    const t = h('span', 'tick');
    t.append(h('span', '', label));
    if (value !== '') t.append(h('b', '', value));
    t.append(h('b', change > 0 ? 'up' : change < 0 ? 'down' : '', pct(change)));
    return t;
  };
  for (const x of m.strip) bar.append(tick(x.label, price(x.price), x.change));
  if (m.breadth?.of) { bar.append(h('span', 'sep')); bar.append(h('span', 'tick', `${m.breadth.up} of ${m.breadth.of} up`)); }
  if (m.gainers.length) { bar.append(h('span', 'sep')); for (const x of m.gainers) bar.append(tick(x.label, '', x.change)); }
  if (m.losers.length) { for (const x of m.losers) bar.append(tick(x.label, '', x.change)); }
}

// The best confirmed fares from Flights, at the end of the ticker: green when
// a fare fell since yesterday, red when it rose.
function flights(f) {
  if (!f || f.skipped || f.error || !f.fares?.length) return;
  const bar = $('markets');
  if (bar.childElementCount) bar.append(h('span', 'sep'));
  bar.append(h('span', 'tick', f.route));
  for (const x of f.fares) {
    const t = h('span', 'tick');
    t.title = x.text;
    t.append(h('span', '', x.label + (x.tickets > 1 ? ` (${x.tickets} tickets)` : '')));
    t.append(h('b', x.was == null || x.was === x.price ? '' : x.price < x.was ? 'up' : 'down', '$' + Math.round(x.price).toLocaleString('en-US')));
    bar.append(t);
  }
}

function render(b) {
  last = b;
  const s = b.sections || {};
  $('greeting').textContent = b.greeting;
  $('date').textContent = b.date;
  $('since').innerHTML = `Since your last brief · <b>${esc(b.since_label)}</b>`;
  agents(s.agents, b.since_label);
  today(s.today);
  weather(s.weather);
  inbox(s.inbox);
  news(s.news);
  markets(s.markets);
  flights(s.flights);
  stamp();
  requestAnimationFrame(() => document.querySelectorAll('.body').forEach(fit));
}

function stamp() {
  if (!last) return;
  const mins = Math.round((Date.now() / 1000 - last.generated) / 60);
  $('updated').textContent = mins < 1 ? 'updated just now' : `updated ${mins}m ago`;
}

function tickClock() {
  $('clock').textContent = new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  stamp();
}

async function load({ fresh = false, view = false } = {}) {
  if (fresh) $('updated').textContent = 'gathering…';
  try {
    const q = new URLSearchParams();
    if (fresh) q.set('refresh', '1');
    if (view) q.set('view', '1');
    const reply = await fetch(`/api/brief?${q}`);
    if (!reply.ok) throw new Error(`HTTP ${reply.status}`);
    render(await reply.json());
  } catch (e) {
    $('updated').textContent = `couldn't update: ${e.message}`;
  }
}

const asked = new URLSearchParams(location.search);
load({ fresh: asked.has('fresh'), view: true });
if (asked.has('fresh')) history.replaceState(null, '', '/brief');
// Not while the tab is hidden; it catches up as soon as it is shown again.
setInterval(() => { if (!document.hidden && !$('mail-shade')) load(); }, 60_000);
document.addEventListener('visibilitychange', () => { if (!document.hidden && !$('mail-shade')) load(); });
setInterval(tickClock, 10_000);
tickClock();
$('updated').addEventListener('click', () => load({ fresh: true }));
$('updated').addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); load({ fresh: true }); } });
addEventListener('keydown', (e) => { if (e.key.toLowerCase() === 'r' && !e.ctrlKey && !e.metaKey && !e.altKey && !$('mail-shade')) load({ fresh: true }); });
// Nova's page opens this tab with !brief; it reuses the tab and asks it to gather afresh.
addEventListener('message', (e) => { if (e.origin === location.origin && e.data === 'brief:fresh') load({ fresh: true, view: true }); });
