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
  let missed = false;          // the last read failed
  let project = kept('jobs-project', '');
  let hours = RANGES.some(([h]) => h === Number(kept('jobs-hours', 24))) ? Number(kept('jobs-hours', 24)) : 24;
  const open = new Set(), unfolded = new Set(), asking = new Set();
  const details = new Map();   // thread id -> {stamp, value}: what was read, and for which state of the thread
  const drafts = new Map();    // thread id -> a reply being written, kept across redraws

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
    window.NovaPoll?.seen(response);   // signed out over the internet: to the sign-in page (poll.js)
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
  // ---- acting on a job: the owner's own clicks (app/t3_jobs.py's POST routes) ----
  async function act(path, payload) {
    const response = await fetch('/api/t3/jobs' + path, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify(payload || {}),
    });
    let body = null;
    try { body = await response.json(); } catch { /* nothing */ }
    if (!response.ok || !body) throw new Error((body && body.error) || 'Nova could not do that.');
    return body.message || 'Done.';
  }
  function btn(label, className, onClick) {
    const node = el('button', label, className);
    node.type = 'button';
    node.addEventListener('click', onClick);
    return node;
  }
  // Runs one action from inside a card: buttons off while it runs, then the answer in place and a fresh look.
  async function run(box, work) {
    const buttons = box.querySelectorAll('button, textarea, input');
    buttons.forEach((b) => { b.disabled = true; });
    box.querySelector('.job-said')?.remove();
    try {
      const said = await work();
      box.append(el('p', said, 'job-said'));
      return true;
    } catch (e) {
      box.append(el('p', e.message, 'job-said bad'));
      return false;
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
    }
  }
  function settle(jobId) {
    details.delete(jobId);
    setTimeout(() => load(true), 1200);   // T3 Code takes a moment to move the thread on
  }
  const CHOICE = { accept: 'Approve', acceptForSession: 'Approve for session', acceptAlways: 'Approve always', decline: 'Decline', cancel: 'Cancel' };
  const KIND = { command: 'run a command', 'file-read': 'read a file', 'file-change': 'change files', permission: 'get a permission', 'mcp-elicitation': 'get an answer for a tool' };
  function requestBox(job, request) {
    const box = el('div', undefined, 'job-ask');
    if (request.kind === 'question') {
      box.append(el('p', 'It asks', 'job-label'));
      for (const q of request.questions) {
        box.append(el('p', q.question, 'job-message'));
        if (q.options.length) {
          const row = el('div', undefined, 'job-actions');
          for (const label of q.options) row.append(btn(label, '', () => answer(label)));
          box.append(row);
        }
      }
      if (request.user_only) { box.append(el('p', 'Only you can answer this one, in T3 Code itself.', 'job-note')); return box; }
      const input = el('textarea');
      input.rows = 2; input.placeholder = request.questions.length > 1 ? 'Answers as JSON keyed by question id' : 'Your answer';
      const row = el('div', undefined, 'job-actions');
      row.append(btn('Answer', 'primary', () => answer(input.value)), btn('Dismiss', '', () =>
        run(box, () => act(`/${encodeURIComponent(job.id)}/respond`, { decision: 'decline', ref: request.ref })).then((ok) => ok && settle(job.id))));
      box.append(input, row);
      function answer(text) {
        if (!String(text).trim()) return;
        run(box, () => act(`/${encodeURIComponent(job.id)}/respond`, { answer: text, ref: request.ref })).then((ok) => ok && settle(job.id));
      }
      return box;
    }
    box.append(el('p', 'It wants to ' + (KIND[request.request_kind] || 'do something'), 'job-label'));
    if (request.prompt) box.append(el('p', request.prompt, 'job-message job-code'));
    if (request.reason) box.append(el('p', request.reason, 'job-note'));
    if (request.user_only) { box.append(el('p', 'Only you can answer this one, in T3 Code itself.', 'job-note')); return box; }
    const choices = request.options.length ? request.options.map((o) => o.decision) : ['accept', 'acceptForSession', 'decline'];
    const row = el('div', undefined, 'job-actions');
    for (const decision of choices) {
      const label = (request.options.find((o) => o.decision === decision) || {}).label || CHOICE[decision] || decision;
      row.append(btn(label, decision.startsWith('accept') ? 'primary' : '', () =>
        run(box, () => act(`/${encodeURIComponent(job.id)}/respond`, { decision, ref: request.ref })).then((ok) => ok && settle(job.id))));
    }
    box.append(row);
    return box;
  }
  function replyBox(job) {
    const box = el('div', undefined, 'job-reply');
    const input = el('textarea');
    input.rows = 1; input.placeholder = 'Message the agent';
    input.value = drafts.get(job.id) || '';
    input.addEventListener('input', () => { drafts.set(job.id, input.value); });
    const row = el('div', undefined, 'job-actions');
    row.append(btn('Send', 'primary', () => {
      const text = input.value.trim();
      if (!text) { input.focus(); return; }
      run(box, () => act(`/${encodeURIComponent(job.id)}/send`, { message: text })).then((ok) => {
        if (ok) { drafts.delete(job.id); input.value = ''; settle(job.id); }
      });
    }));
    if (job.state === 'working' || job.state === 'needs') {
      row.append(btn('Stop', 'danger', () => run(box, () => act(`/${encodeURIComponent(job.id)}/stop`)).then((ok) => ok && settle(job.id))));
    }
    box.append(input, row);
    return box;
  }

  function fillDetail(body, job, value) {
    body.replaceChildren();
    if (value.request) body.append(requestBox(job, value.request));
    else if (value.pending) body.append(el('p', value.pending === 1 ? 'It is waiting for you to answer or approve something in T3 Code.' : `It is waiting on ${value.pending} answers or approvals from you in T3 Code.`, 'job-alert'));
    if (value.error) body.append(el('p', value.error, 'job-alert bad'));
    if (value.asked) message(body, job, 'Asked', value.asked, 'asked');
    if (value.said) message(body, job, 'Agent', value.said, 'said');
    else body.append(el('p', job.state === 'working' ? 'The agent has not reported anything yet.' : 'The agent left no message.', 'job-note'));
    body.append(replyBox(job));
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
  // Answers true when the list was read and false when it could not be, for the poll's backoff.
  async function load(fresh = false) {
    if (loading) return undefined;
    loading = true;
    byId('jobs-refresh').classList.add('busy');
    try {
      data = await read(`?hours=${hours}${fresh ? '&refresh=1' : ''}`);
      badge();
      if (!panel.hidden) render();
      missed = false;
      return true;
    } catch (e) {
      if (!panel.hidden) problem(e.message);
      missed = true;
      return false;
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

  // ---- a new job ----
  const form = byId('jobs-new'), toggle = byId('jobs-new-toggle');
  let projectsRead = false;
  async function fillProjects() {
    if (projectsRead) return;
    const select = byId('jobs-new-project');
    try {
      const response = await fetch('/api/t3/projects', { headers: { Accept: 'application/json' } });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || 'Could not read the projects.');
      const last = kept('jobs-new-project', '');
      select.replaceChildren(...body.projects.map((name) => { const o = el('option', name); o.value = name; return o; }));
      if (body.projects.includes(last)) select.value = last;
      projectsRead = true;
    } catch (e) {
      byId('jobs-new-said').textContent = e.message;
    }
  }
  function showForm(value) {
    form.hidden = !value;
    toggle.setAttribute('aria-expanded', String(value));
    toggle.classList.toggle('on', value);
    if (value) { fillProjects(); byId('jobs-new-message').focus(); }
  }
  if (form && toggle) {
    byId('jobs-new-message').value = kept('jobs-new-draft', '');
    byId('jobs-new-message').addEventListener('input', (e) => keep('jobs-new-draft', e.target.value));
    toggle.addEventListener('click', () => showForm(form.hidden));
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const said = byId('jobs-new-said'), go = form.querySelector('button[type=submit]');
      const project = byId('jobs-new-project').value, message = byId('jobs-new-message').value.trim();
      if (!project || !message) { said.textContent = 'Pick a project and say what the job is.'; return; }
      go.disabled = true; said.textContent = 'Starting...';
      try {
        const response = await fetch('/api/t3/jobs/new', {
          method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ project, message, model: byId('jobs-new-model').value.trim() }),
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.error || 'Nova could not start it.');
        said.textContent = body.message;
        keep('jobs-new-project', project); keep('jobs-new-draft', '');
        byId('jobs-new-message').value = '';
        setTimeout(() => load(true), 1500);
      } catch (e) {
        said.textContent = e.message;
      } finally {
        go.disabled = false;
      }
    });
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
  // A server that does not answer is asked less and less often (poll.js), and then at every tick, sheet
  // open or not, so the wait between tries is the backoff's and no longer.
  const tick = () => {
    if (document.hidden) return undefined;
    ticks++;
    if (!panel.hidden) stamp();
    return !panel.hidden || missed || ticks % CLOSED_EVERY === 0 ? load() : undefined;
  };
  if (window.NovaPoll) NovaPoll.every(tick, OPEN_POLL); else setInterval(tick, OPEN_POLL);
  window.NovaJobs = { load, show };
  load();
})();
