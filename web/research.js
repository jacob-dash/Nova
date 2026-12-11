'use strict';
const $ = (id) => document.getElementById(id);
const Poll = typeof NovaPoll === 'undefined' ? null : NovaPoll;   // poll.js, loaded before this file
let selected = '', nextOffset = 0, loading = false;
function node(tag, text, cls) { const n = document.createElement(tag); if (text != null) n.textContent = String(text); if (cls) n.className = cls; return n; }
function message(text, error = false) { $('message').textContent = text; $('message').classList.toggle('error', error); }
async function api(path = '', body) {
  const r = await fetch('/api/research' + path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
  // A sign-in page or a proxy's error page is no answer of hers (poll.js; a page without it reads the JSON itself).
  const data = await (Poll ? Poll.json(r) : r.json().catch(() => undefined));
  if (data === undefined) throw new Error('Nova did not answer. Try again in a moment.');
  if (!r.ok) throw new Error(typeof data?.detail === 'string' ? data.detail : 'Request failed'); return data;
}
async function action(tool, args) { return api('/action', {tool, args, user_action: true}); }
function values(form) { const v = Object.fromEntries(new FormData(form)); for (const input of form.querySelectorAll('[type=checkbox]')) v[input.name] = input.checked; return v; }
function button(label, callback) { const b = node('button', label); b.type = 'button'; b.onclick = async () => { b.disabled = true; try { await callback(); await refresh(); } catch (e) { message(e.message, true); } finally { b.disabled = false; } }; return b; }
function link(url, label = 'Open source') { try { const u = new URL(url); if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password) return node('span', 'Source unavailable'); const a = node('a', label); a.href = u.href; a.target = '_blank'; a.rel = 'noopener noreferrer'; return a; } catch { return node('span', 'Source unavailable'); } }
function card(item) {
  const c = node('article', null, 'card'); c.append(node('h3', item.title || item.kind || item.id));
  for (const text of [item.kind, item.confidence, item.status]) if (text) c.append(node('span', text, 'badge'));
  if (item.id) c.append(node('p', 'ID: ' + item.id, 'muted'));
  if (item.retrieved_at) c.append(node('small', 'Retrieved ' + new Date(item.retrieved_at).toLocaleString()));
  if (item.source_url) { const p = node('p'); p.append(link(item.source_url)); c.append(p); }
  if (item.excerpt || item.progress) c.append(node('p', item.excerpt || item.progress));
  if (item.result || item.diff || item.sources || item.steps) { const d = node('details'); d.append(node('summary', item.diff ? 'What changed' : 'Source details')); d.append(node('pre', item.diff?.unified_diff ?? JSON.stringify(item.result || item.diff || item.sources || item.steps, null, 2))); if (item.diff?.truncated) d.append(node('p', 'Diff shortened.', 'muted')); if (item.before_evidence_id && item.evidence_id) d.append(node('p', 'Evidence IDs ' + item.before_evidence_id + ' and ' + item.evidence_id, 'muted')); c.append(d); }
  if (item.kind === 'question' && item.status !== 'resolved') c.append(button('Mark resolved', () => action('investigation_item', {...item, investigation: item.investigation, item_id: item.id, text: item.excerpt, status: 'resolved'})));
  return c;
}
function render(id, items, extra) { const parent = $(id); parent.replaceChildren(); if (!items.length) parent.append(node('p', 'Nothing here yet.', 'muted')); for (const item of items) { const c = card(item); if (extra) extra(c, item); parent.append(c); } }
async function showCase(append = false) {
  if (!selected) return;
  const data = await api('/items/' + encodeURIComponent(selected) + '?offset=' + (append ? nextOffset : 0));
  $('case-title').textContent = data.case.title; $('export').disabled = $('archive').disabled = false;
  if (!append) $('items').replaceChildren();
  for (const item of data.items) $('items').append(card(item));
  if (!data.items.length && !append) $('items').append(node('p', 'No findings saved yet. Start research or add a note.', 'muted'));
  nextOffset = data.next_offset; $('more').hidden = data.items.length < 30;
}
// Answers true when the server was read and false when it could not be, for the poll's backoff.
async function refresh() {
  if (loading) return undefined; loading = true;
  try {
    const d = await api(); $('cases').replaceChildren();
    for (const c of d.investigations) { const b = button(c.title + (c.status === 'archived' ? ' · archived' : ''), async () => { selected = c.id; await showCase(); }); b.className = 'case' + (selected === c.id ? ' selected' : ''); $('cases').append(b); }
    $('services').replaceChildren(); for (const [name, s] of Object.entries(d.services)) { const p = node('p', `${s.ready ? '●' : '○'} ${name}: ${s.ready ? 'configured' : 'setup needed'}`); p.title = s.setup; $('services').append(p); }
    render('jobs', d.jobs, (c, j) => {
      if (['queued', 'running'].includes(j.status)) c.append(button('Cancel', () => action('research_job', {action: 'cancel', job_id: j.id})));
      else c.append(button('Resume / retry', () => action('research_job', {action: 'resume', job_id: j.id})));
    });
    render('watches', d.watches, (c, w) => { if (w.selector) c.append(node('p', 'CSS selector ' + w.selector, 'muted')); c.append(node('p', `Last check: ${w.last_status || 'waiting'}${w.last_checked ? ' · ' + new Date(w.last_checked * 1000).toLocaleString() : ''}`)); if (w.last_error) c.append(node('p', w.last_error, 'error')); c.append(button(w.status === 'active' ? 'Pause' : 'Resume', () => action('research_watch', {action: w.status === 'active' ? 'pause' : 'resume', watch_id: w.id}))); c.append(button('Check now', () => action('research_watch', {action: 'check', watch_id: w.id}))); });
    render('alerts', d.alerts); render('briefings', d.briefings);
    const schedule = d.schedules.find(s => s.id === 'daily_briefing_schedule');
    if (schedule && !$('schedule').contains(document.activeElement)) { $('schedule').elements.enabled.checked = schedule.enabled; $('schedule').elements.at.value = schedule.at; $('schedule').elements.include_calendar.checked = schedule.include_calendar; }
    if (selected) await showCase();
    return true;
  } catch (e) { message(e.message, true); return false; } finally { loading = false; }
}
function form(id, tool, transform = (x) => x) { $(id).onsubmit = async (e) => { e.preventDefault(); const b = e.submitter; if (b) b.disabled = true; try { const args = transform(values(e.target)); const result = await action(tool, args); if (tool === 'investigation' && args.action === 'create') selected = result.id; message('Saved.'); await refresh(); } catch (err) { message(err.message, true); } finally { if (b) b.disabled = false; } }; }
function inCase(v) { if (!selected) throw new Error('Choose an investigation first.'); return {...v, investigation: selected}; }
form('create-case', 'investigation', v => ({...v, action: 'create'}));
form('start-job', 'start_research', inCase); form('add-item', 'investigation_item', inCase);
form('add-watch', 'research_watch', v => ({...inCase(v), action: 'create', interval_hours: Number(v.interval_hours)}));
const watchForm = $('add-watch');
watchForm.elements.provider.onchange = () => {
  const webpage = watchForm.elements.provider.value === 'webpage';
  $('watch-section').hidden = !webpage;
  watchForm.elements.selector.disabled = !webpage;
  if (webpage) watchForm.elements.target_type.value = 'url';
};
watchForm.elements.provider.onchange();
form('brief-now', 'daily_briefing'); form('schedule', 'briefing_schedule');
$('search').onsubmit = async e => { e.preventDefault(); try { const d = await action('search_research', {...values(e.target), investigation: selected}); const found = new Map([...d.full_text, ...d.semantic].map(i => [i.id, i])); render('items', [...found.values()]); $('more').hidden = true; message('Search results · semantic: ' + d.semantic_status); } catch (err) { message(err.message, true); } };
$('clear-search').onclick = () => showCase().catch(e => message(e.message, true));
$('refresh').onclick = refresh; $('more').onclick = () => showCase(true).catch(e => message(e.message, true));
$('archive').onclick = async () => { try { await action('investigation', {action: 'archive', investigation: selected}); await refresh(); } catch (e) { message(e.message, true); } };
$('export').onclick = async () => { try { const data = await api('/export/' + encodeURIComponent(selected)); const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'})); const a = document.createElement('a'); a.href = url; a.download = 'nova-investigation-' + selected + '.json'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); } catch (e) { message(e.message, true); } };
refresh();
// Refresh only while visible; explicit searches stay visible until the user changes them.
// A server that does not answer is asked less and less often (poll.js).
const tick = () => { if (!document.hidden && !$('message').textContent.startsWith('Search results') && !document.querySelector('form:focus-within')) return refresh(); };
if (Poll) Poll.every(tick, 10000); else setInterval(tick, 10000);
