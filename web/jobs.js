'use strict';
// The T3 Code jobs sheet: what the coding agents are doing, for a phone, where
// T3 Code itself is not at hand. A button beside the gear carries the number of
// jobs under way; the sheet sorts every project's threads into needs you,
// working, stopped or failed, and finished, and a tap on one shows what was
// asked and what the agent said last. It only reads (app/t3_jobs.py), and
// everything from a thread is put on the page as plain text.
(() => {
  const byId = (id) => document.getElementById(id);
  const button = byId('btn-jobs'), panel = byId('jobs-panel'), list = byId('jobs-list');
  if (!button || !panel || !list) return;
  const GROUPS = [['needs', 'Needs you'], ['working', 'Working'], ['failed', 'Stopped'], ['done', 'Finished']];
  const RANGES = [[24, 'Last 24 hours'], [72, 'Last 3 days'], [168, 'Last week']];
  const OPEN_POLL = 20000, CLOSED_EVERY = 3;   // the badge alone is refreshed every third tick
  const LONG = 520;                            // a message longer than this starts folded
  const kept = (key, fallback) => { try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; } };
  const keep = (key, value) => { try { localStorage.setItem(key, value); } catch { /* private mode */ } };
  let data = null, drawn = '', loading = false, ticks = 0;
  let project = kept('jobs-project', '');
  let hours = RANGES.some(([h]) => h === Number(kept('jobs-hours', 24))) ? Number(kept('jobs-hours', 24)) : 24;
  const open = new Set(), unfolded = new Set(), asking = new Set();
  const details = new Map();   // thread id -> {stamp, value}: what was read, and for which state of the thread

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  }
  function ago(stamp) {
    const minutes = (Date.now() / 1000 - stamp) / 60;
    if (minutes < 1) return 'just now';
    if (minutes < 60) return Math.round(minutes) + 'm ago';
    return minutes < 48 * 60 ? Math.round(minutes / 60) + 'h ago' : Math.round(minutes / 1440) + 'd ago';
  }
  function problem(message) {
    byId('jobs-error').textContent = message;
    byId('jobs-error').hidden = !message;
  }
  async function read(path) {
    const response = await fetch('/api/t3/jobs' + path, { headers: { Accept: 'application/json' } });
    let body = null;
    try { body = await response.json(); } catch { /* a sign-in page, or nothing */ }
    if (!response.ok || !body) throw new Error((body && body.error) || 'Could not reach Nova for the job list.');
    return body;
  }

  // ---- the button's number ----
  function badge() {
    const needs = data ? data.counts.needs : 0, working = data ? data.counts.working : 0;
    const count = byId('jobs-count');
    count.textContent = needs + working;
    count.hidden = !(needs + working);
    button.classList.toggle('has-count', needs + working > 0);
    button.classList.toggle('needs', needs > 0);
    const said = [needs && needs + ' waiting on you', working && working + ' working'].filter(Boolean).join(', ');
    button.title = 'T3 Code jobs' + (said ? ': ' + said : '');
    button.setAttribute('aria-label', button.title);
  }

  // ---- one job ----
  function message(body, job, label, text, key) {
    body.append(el('p', label, 'job-label'));
    const node = el('p', text, 'job-message');
    body.append(node);
    if (text.length <= LONG && text.split('\n').length <= 8) return;
    const id = job.id + ':' + key, toggle = el('button');
    toggle.type = 'button';
    const set = () => { node.classList.toggle('clipped', !unfolded.has(id)); toggle.textContent = unfolded.has(id) ? 'Show less' : 'Show all'; };
    toggle.addEventListener('click', () => { if (!unfolded.delete(id)) unfolded.add(id); set(); });
    set();
    body.append(toggle);
  }
  function fillDetail(body, job, value) {
    body.replaceChildren();
    if (value.pending) body.append(el('p', value.pending === 1 ? 'It is waiting for you to answer or approve something in T3 Code.' : `It is waiting on ${value.pending} answers or approvals from you in T3 Code.`, 'job-alert'));
    if (value.error) body.append(el('p', value.error, 'job-alert bad'));
    if (value.asked) message(body, job, 'Asked', value.asked, 'asked');
    if (value.said) message(body, job, 'Agent', value.said, 'said');
    else body.append(el('p', job.state === 'working' ? 'The agent has not reported anything yet.' : 'The agent left no message.', 'job-note'));
    const foot = el('div', undefined, 'job-foot');
    for (const part of [value.branch && 'Branch ' + value.branch, value.runs > 1 && value.runs + ' turns', 'Started ' + ago(job.created)]) {
      if (part) foot.append(el('span', part));
    }
    if (job.link) {
      const link = el('a', 'Open in T3 Code');
      link.href = job.link; link.target = '_blank'; link.rel = 'noopener noreferrer';
      foot.append(link);
    }
    body.append(foot);
  }
  function bodyOf(id) {
    return [...list.querySelectorAll('.job')].find((node) => node.dataset.job === id)?.querySelector('.job-body');
  }
  function detail(body, job) {
    const known = details.get(job.id);
    if (known) fillDetail(body, job, known.value);
    else body.replaceChildren(el('p', 'Reading the thread...', 'job-note'));
    if ((known && known.stamp === job.updated) || asking.has(job.id)) return;
    asking.add(job.id);
    read('/' + encodeURIComponent(job.id)).then((value) => {
      details.set(job.id, { stamp: job.updated, value });
      const live = bodyOf(job.id);
      if (live && !live.hidden) fillDetail(live, job, value);
    }).catch((e) => {
      const live = bodyOf(job.id);
      if (live && !known) live.replaceChildren(el('p', e.message, 'job-alert bad'));
    }).finally(() => asking.delete(job.id));
  }
  function card(job) {
    const node = el('article', undefined, 'job ' + job.state);
    node.dataset.job = job.id;
    const head = el('button', undefined, 'job-head'), text = el('span', undefined, 'job-text');
    head.type = 'button';
    const meta = el('span', undefined, 'job-meta'), when = el('span', ago(job.updated));
    when.dataset.at = job.updated;
    meta.append([job.project, job.model].filter(Boolean).join(' · ') + ' · ', when);
    text.append(el('span', job.title, 'job-title'), meta);
    head.append(el('i', undefined, 'job-dot'), text);
    if (job.state === 'failed') head.append(el('span', job.status, 'job-status'));
    const body = el('div', undefined, 'job-body');
    const set = () => {
      const shown = open.has(job.id);
      node.classList.toggle('open', shown);
      head.setAttribute('aria-expanded', String(shown));
      body.hidden = !shown;
      if (shown) detail(body, job);
    };
    head.addEventListener('click', () => { if (!open.delete(job.id)) open.add(job.id); set(); });
    node.append(head, body);
    set();
    return node;
  }

  // ---- the sheet ----
  function groupsShown() {
    const mine = (job) => !project || job.project === project;
    return GROUPS.map(([key, title]) => ({ key, title, jobs: data.groups[key].filter(mine) }));
  }
  function stamp() {
    if (data) byId('jobs-when').textContent = 'checked ' + ago(data.at);
    list.querySelectorAll('[data-at]').forEach((node) => { node.textContent = ago(Number(node.dataset.at)); });
  }
  function render() {
    if (!data) { if (!list.children.length) list.replaceChildren(el('p', 'Reading T3 Code...', 'jobs-empty')); return; }
    if (project && !data.projects.includes(project)) project = '';
    stamp();
    const groups = groupsShown();
    const now = JSON.stringify([groups, data.counts, data.projects, data.problems, project, hours]);
    if (now === drawn) return;   // nothing moved: leave what is being read alone
    drawn = now;

    const tiles = byId('jobs-tiles');
    tiles.replaceChildren(...groups.map((group) => {
      const count = project ? group.jobs.length : data.counts[group.key];
      const tile = el('button', undefined, group.key + (count ? '' : ' none'));
      tile.type = 'button';
      tile.append(el('b', count), el('span', group.title));
      tile.addEventListener('click', () => byId('jobs-group-' + group.key)?.scrollIntoView({ block: 'start', behavior: 'smooth' }));
      return tile;
    }));

    const chips = byId('jobs-projects');
    chips.replaceChildren(...(data.projects.length > 1 ? ['', ...data.projects] : []).map((name) => {
      const chip = el('button', name || 'All');
      chip.type = 'button';
      chip.setAttribute('aria-pressed', String(name === project));
      chip.addEventListener('click', () => { project = name; keep('jobs-project', name); render(); });
      return chip;
    }));

    list.replaceChildren();
    for (const group of groups) {
      if (!group.jobs.length) continue;
      const heading = el('h2', group.title);
      heading.id = 'jobs-group-' + group.key;
      heading.append(el('span', group.jobs.length));
      list.append(heading, ...group.jobs.map(card));
      const hidden = data.counts[group.key] - data.groups[group.key].length;
      if (hidden > 0 && !project) list.append(el('p', `${hidden} older ones are not listed.`, 'jobs-more'));
    }
    if (!list.children.length) {
      const range = RANGES.find(([h]) => h === hours)[1].toLowerCase();
      list.append(el('p', `Nothing is running, and nothing finished in the ${range}${project ? ' in ' + project : ''}.`, 'jobs-empty'));
    }
    problem(data.problems.length ? 'Some projects could not be read: ' + data.problems.join('; ') : '');
  }
  async function load(fresh = false) {
    if (loading) return;
    loading = true;
    byId('jobs-refresh').classList.add('busy');
    try {
      data = await read(`?hours=${hours}${fresh ? '&refresh=1' : ''}`);
      badge();
      if (!panel.hidden) render();
    } catch (e) {
      if (!panel.hidden) problem(e.message);
    } finally {
      loading = false;
      byId('jobs-refresh').classList.remove('busy');
    }
  }
  function show(value) {
    panel.hidden = !value;
    button.classList.toggle('open', value);
    button.setAttribute('aria-expanded', String(value));
    if (value) { problem(''); render(); load(); }
  }

  const range = byId('jobs-hours');
  for (const [value, label] of RANGES) { const option = el('option', label); option.value = value; range.append(option); }
  range.value = hours;
  range.addEventListener('change', () => { hours = Number(range.value); keep('jobs-hours', hours); load(); });
  button.addEventListener('click', () => show(panel.hidden));
  byId('jobs-close').addEventListener('click', () => { show(false); button.focus(); });
  byId('jobs-refresh').addEventListener('click', () => load(true));
  byId('btn-settings')?.addEventListener('click', () => show(false));   // the two share a corner
  panel.addEventListener('keydown', (event) => { if (event.key === 'Escape') { event.stopPropagation(); show(false); button.focus(); } });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
  setInterval(() => {
    if (document.hidden) return;
    ticks++;
    if (!panel.hidden) { stamp(); load(); } else if (ticks % CLOSED_EVERY === 0) load();
  }, OPEN_POLL);
  window.NovaJobs = { load, show };
  load();
})();
