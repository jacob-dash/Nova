'use strict';
// The companion panel reads persisted records; refreshing never starts AI work.
(() => {
  const byId = (id) => document.getElementById(id);
  const panel = byId('companion-panel'), content = byId('companion-content');
  const button = byId('btn-companion');
  let data = null, tab = 'recap', loading = false, quiet = false, deferred = 0, dirty = false;
  window.NovaCompanion = { get quiet() { return quiet; }, defer() { deferred++; }, refresh };

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  }
  function error(message) {
    byId('companion-error').textContent = message;
    byId('companion-error').hidden = !message;
  }
  async function api(path = '', method = 'GET', body) {
    const response = await fetch('/api/companion' + path, {
      method, headers: { 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    // A sign-in page or a proxy's error page is no answer of hers (poll.js; a page without it reads the JSON itself).
    const value = await (window.NovaPoll ? NovaPoll.json(response) : response.json().catch(() => undefined));
    if (value === undefined) throw new Error('Nova did not answer. Try again in a moment.');
    if (!response.ok) throw new Error(typeof value?.detail === 'string' ? value.detail : 'Could not save this change. Check the fields.');
    return value;
  }
  async function act(action) {
    try { error(''); await action(); await refresh(true); }
    catch (e) { error(e.message); }
  }
  function action(text, fn, refreshAfter = true) {
    const node = el('button', text);
    node.type = 'button';
    node.addEventListener('click', () => {
      if (refreshAfter) act(fn);
      else { try { fn(); } catch (e) { error(e.message); } }
    });
    return node;
  }
  function card(title, text, state) {
    const node = el('article', undefined, 'companion-card');
    const heading = el('h3', title);
    if (state) heading.append(el('span', state, 'companion-badge'));
    node.append(heading);
    if (text) node.append(el('p', text));
    return node;
  }
  function details(node, title, value) {
    const box = el('details'); box.append(el('summary', title), el('pre', value)); node.append(box);
  }
  function section(title, list, renderItem) {
    content.append(el('h2', title));
    if (!list.length) content.append(el('p', 'Nothing here yet.', 'companion-empty'));
    list.forEach((item) => content.append(renderItem(item)));
  }
  function field(form, name, title, value = '', type = 'text') {
    const label = el('label', title), input = el(type === 'textarea' ? 'textarea' : type === 'select' ? 'select' : 'input');
    if (!['textarea', 'select'].includes(type)) input.type = type;
    input.name = name; input.value = value;
    label.append(input); form.append(label); return input;
  }
  function submit(form, text, fn) {
    const node = el('button', text); node.type = 'submit'; form.append(node);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      node.disabled = true;
      act(fn).finally(() => { node.disabled = false; });
    });
  }
  function ask(text) {
    if (busy) throw new Error('Wait for the current reply, or stop it first.');
    if (!ws || ws.readyState !== WebSocket.OPEN) throw new Error('Nova is disconnected.');
    sendUser(text);
  }
  function renderRecap() {
    content.append(action('Talk me through where we left off', () => ask('Where were we? Give me a short recap of our unfinished topics and tasks, using where_were_we.')));
    section('Ongoing topics', data.recap.threads, (item) => {
      const node = card(item.title, item.detail);
      node.append(action('Mark done', () => api('/topics/' + encodeURIComponent(item.id) + '/done', 'POST')));
      return node;
    });
    section('Unfinished work', data.recap.unfinished, (item) => card(item.title, item.result, item.state));
    if (data.recap.summary) content.append(card('Earlier conversations', data.recap.summary));
    section('Last conversation', data.recap.recent.slice(-6), (item) => {
      const text = item.content.replace(/\[(?:neutral|happy|smug|angry|sad|surprised|thinking|nod|shake|wave|cheer|shy|bounce|lean|wink|dance|yawn)\]\s*/g, '');
      return card(item.role === 'user' ? 'You' : 'Nova', text.slice(0, 1800));
    });
  }
  function memoryForm(item) {
    const form = el('form');
    const text = field(form, 'text', 'Memory', item?.text || '', 'textarea');
    text.required = true; text.maxLength = 4000;
    const pinLabel = el('label', ' Keep pinned '), pin = el('input'); pin.type = 'checkbox'; pin.checked = item?.pinned || false;
    pinLabel.prepend(pin); form.append(pinLabel);
    submit(form, item ? 'Save correction' : 'Add memory', () => api('/facts' + (item ? '/' + item.id : ''), item ? 'PUT' : 'POST', { text: text.value, pinned: pin.checked }));
    return form;
  }
  function renderMemory() {
    const search = el('input'); search.placeholder = 'Search memories'; search.setAttribute('aria-label', 'Search memories'); content.append(search);
    const list = el('div'); content.append(list);
    const fill = () => {
      list.replaceChildren();
      const facts = data.facts.filter((item) => item.text.toLowerCase().includes(search.value.toLowerCase()));
      if (!facts.length) list.append(el('p', 'No matching memories.', 'companion-empty'));
      facts.forEach((item) => {
        const node = card(item.pinned ? 'Pinned memory' : 'Memory #' + item.id, item.text);
        if (item.pinned) node.classList.add('pinned');
        const actions = el('div', undefined, 'companion-actions');
        actions.append(action(item.pinned ? 'Unpin' : 'Pin', () => api('/facts/' + item.id, 'PUT', { text: item.text, pinned: !item.pinned })),
          action('Edit', () => { dirty = true; node.replaceChildren(memoryForm(item)); }, false),
          action('Forget', () => api('/facts/' + item.id, 'DELETE')));
        node.append(actions); list.append(node);
      });
    };
    search.addEventListener('input', fill); fill();
    content.append(el('h2', 'Add something to remember'), memoryForm());
  }
  function renderTasks() {
    const all = [
      ...data.activity.map((item) => ({ ...item, source: 'Conversation' })),
      ...data.tasks.map((item) => ({ ...item, source: 'Background', result: item.error || item.steps.filter((s) => s.state === 'done').length + '/' + item.steps.length + ' steps complete' })),
      ...data.watches.map((item) => ({ ...item, source: 'Watch' })),
    ].sort((a, b) => b.updated - a.updated);
    section('Working and waiting', all.filter((i) => ['running', 'waiting', 'queued', 'watching'].includes(i.state)), taskCard);
    section('Finished or interrupted', all.filter((i) => !['running', 'waiting', 'queued', 'watching'].includes(i.state)).slice(0, 40), taskCard);
    const box = el('details'); box.append(el('summary', 'Watch something for me'));
    const form = el('form');
    const kind = field(form, 'kind', 'Watch type', '', 'select');
    for (const [value, label] of [['file', 'File changes'], ['process', 'Process exits'], ['page', 'Public page changes']]) {
      const opt = el('option', label); opt.value = value; kind.append(opt);
    }
    const target = field(form, 'target', 'Full file path, PID, or URL'); target.required = true;
    const title = field(form, 'title', 'Label (optional)');
    const minutes = field(form, 'minutes', 'Stop after (minutes)', '60', 'number'); minutes.min = 1; minutes.max = 10080; minutes.required = true;
    const interval = field(form, 'interval', 'Check every (seconds)', '30', 'number'); interval.min = 15; interval.max = 3600; interval.required = true;
    submit(form, 'Start watch', () => api('/watches', 'POST', { kind: kind.value, target: target.value, title: title.value, minutes: Number(minutes.value), interval: Number(interval.value) }));
    box.append(form); content.append(box);
  }
  function taskCard(item) {
    const node = card(item.title, item.source + (item.origin ? ' · ' + item.origin : ''), item.state);
    node.append(el('small', new Date(item.updated * 1000).toLocaleString()));
    if (item.result) details(node, 'Result', item.result);
    if (item.args) details(node, 'Arguments', JSON.stringify(item.args, null, 2));
    if (item.source === 'Background') {
      details(node, 'Saved steps and results', JSON.stringify(item.steps, null, 2));
      if (['queued', 'running'].includes(item.state)) node.append(action('Cancel', () => ask('Cancel background task ' + item.id + ' using background_task.')));
      if (['failed', 'interrupted', 'cancelled'].includes(item.state)) node.append(action('Resume', () => ask('Resume background task ' + item.id + ' using background_task.')));
    }
    if (item.source === 'Watch') {
      node.append(el('p', item.target), el('small', 'Stops ' + new Date(item.expires * 1000).toLocaleString()));
      if (item.error) details(node, 'Last check error', item.error);
      if (item.state === 'watching') node.append(action('Cancel', () => api('/watches/' + item.id + '/cancel', 'POST')));
    }
    if (item.state === 'waiting') node.append(el('p', 'Use Allow / Deny on the action card.'));
    return node;
  }
  function renderRoutines() {
    section('Your routines', data.routines, (item) => {
      const node = card(item.title, item.steps.length + ' steps · current approval rules apply');
      details(node, 'Review exact steps', JSON.stringify(item.steps, null, 2));
      node.append(action('Run', () => ask('Use run_routine to run the saved routine named ' + JSON.stringify(item.title) + '.')),
                  action('Edit', () => { dirty = true; content.replaceChildren(routineForm(item)); }, false),
                  action('Delete', () => api('/routines/' + encodeURIComponent(item.id), 'DELETE')));
      return node;
    });
    content.append(el('h2', 'Teach a routine'), el('p', 'Ask Nova to do a sequence, then save its successful steps here. Review them before saving.'));
    content.append(routineForm());
  }
  function routineForm(item) {
    const form = el('form');
    const name = field(form, 'name', 'Routine name', item?.title || ''); name.required = true; name.maxLength = 100;
    const plan = field(form, 'plan', 'Exact steps (JSON)', JSON.stringify(item?.steps || data.last_steps, null, 2), 'textarea');
    submit(form, 'Save routine', async () => {
      const steps = JSON.parse(plan.value);
      await api('/routines', 'POST', { name: name.value, steps });
      if (item && name.value.trim().toLowerCase() !== item.id) await api('/routines/' + encodeURIComponent(item.id), 'DELETE');
    });
    return form;
  }
  function when(stamp) { return stamp ? new Date(stamp * 1000).toLocaleString() : 'never'; }
  function skillForm(item) {
    const form = el('form');
    const name = field(form, 'name', 'Name', item?.id || ''); name.required = true; name.maxLength = 60; name.readOnly = !!item;
    const use = field(form, 'when', 'When it applies (one sentence)', item?.when || ''); use.required = true; use.maxLength = 300;
    const body = field(form, 'body', 'Steps, pitfalls and how to check', item?.body || 'Steps:\n1. \n\nPitfalls:\n- \n\nCheck:\n- ', 'textarea');
    body.required = true; body.maxLength = 3400; body.style.minHeight = '220px';
    submit(form, item ? 'Save changes' : 'Add skill', () => api('/skills', 'POST', { name: name.value, when: use.value, body: body.value }));
    return form;
  }
  function skillCard(item) {
    const waiting = item.state === 'proposed' || !!item.pending;
    const node = card(item.id, item.when, item.state === 'active' ? (item.locked ? 'locked' : '') : item.state);
    const by = { review: 'written after a job', nova: 'written by Nova', learned: 'learned from a source', agent: 'written by a coding agent', owner: 'written by you' }[item.origin] || item.origin;
    node.append(el('small', `${by} · version ${item.version} · read ${item.uses || 0} times`
      + ((item.wins || item.misses) ? ` (${item.wins || 0} went well, ${item.misses || 0} did not)` : '') + ` · changed ${when(item.updated)}`));
    if (item.reason) node.append(el('p', 'Why: ' + item.reason));
    if (item.source) node.append(el('p', 'From: ' + item.source));
    details(node, 'Read it', item.body);
    if (item.pending) details(node, 'Proposed new text' + (item.pending.reason ? ' (' + item.pending.reason + ')' : ''), item.pending.body);
    (item.history || []).forEach((old) => details(node, `Version ${old.version}, ${when(old.at)}`, old.body));
    const actions = el('div', undefined, 'companion-actions'), path = '/skills/' + encodeURIComponent(item.id);
    if (waiting) actions.append(action(item.pending ? 'Use the new text' : 'Approve', () => api(path + '/approve', 'POST')),
                                action(item.pending ? 'Keep the old text' : 'Reject', () => api(path + '/reject', 'POST')));
    if (item.state === 'archived') actions.append(action('Put back', () => api(path, 'PUT', { state: 'active' })));
    if (item.state === 'active') {
      actions.append(action('Edit', () => { dirty = true; node.replaceChildren(skillForm(item)); }, false),
                     action(item.locked ? 'Unlock' : 'Lock', () => api(path, 'PUT', { locked: !item.locked })),
                     action('Retire', () => api(path, 'PUT', { state: 'archived' })));
      (item.history || []).slice(0, 1).forEach((old) => actions.append(action('Back to version ' + old.version, () => api(path + '/restore/' + old.version, 'POST'))));
    }
    actions.append(action('Delete', () => api(path, 'DELETE')));
    node.append(actions);
    return node;
  }
  function renderSkills() {
    const all = data.skills || [];
    const waiting = all.filter((i) => i.state === 'proposed' || i.pending);
    content.append(el('p', 'Procedures Nova wrote for herself. After a job with several steps, a failure or a correction, she reviews it and writes or fixes a skill. Lock one to stop her changing it.', 'companion-empty'));
    if (waiting.length) section('Waiting for your OK', waiting, skillCard);
    section('In use', all.filter((i) => i.state === 'active' && !i.pending), skillCard);
    const retired = all.filter((i) => i.state === 'archived');
    if (retired.length) section('Retired', retired, skillCard);
    const box = el('details'); box.append(el('summary', 'Write a skill yourself'), skillForm()); content.append(box);
  }
  function renderSchedule() {
    content.append(el('p', 'Jobs Nova runs by herself. Ask her to set one up: "every weekday at 9, check the status page and tell me what needs me."', 'companion-empty'));
    section('Scheduled jobs', (data.schedules || []).filter((i) => i.state !== 'done'), (item) => {
      const node = card(item.title, item.prompt, item.state === 'on' ? '' : item.state);
      node.append(el('small', `${item.when} · next ${when(item.next)} · reports: ${item.deliver}` + (item.tools.length ? ' · may use ' + item.tools.join(', ') : '')));
      (item.history || []).forEach((run) => details(node, `${when(run.at)} · ${run.ok ? 'ok' : 'failed'} · ${run.steps} steps`, run.text));
      const actions = el('div', undefined, 'companion-actions'), path = '/schedules/' + encodeURIComponent(item.id);
      actions.append(action('Run now', () => api(path + '/run', 'POST')),
                     action(item.state === 'on' ? 'Pause' : 'Resume', () => api(path, 'PUT', { state: item.state === 'on' ? 'paused' : 'on' })),
                     action('Delete', () => api(path, 'DELETE')));
      node.append(actions);
      return node;
    });
    const rules = data.approvals || { allow: [], deny: [], config_deny: [] };
    content.append(el('h2', 'Standing approvals'));
    if (!rules.allow.length) content.append(el('p', 'Nothing is always allowed. "Always allow" on an approval card adds that exact action here.', 'companion-empty'));
    rules.allow.forEach((rule) => {
      const node = card(rule.tool, rule.args, 'always allowed');
      node.append(action('Ask again from now on', () => api('/approvals/' + rule.index, 'DELETE')));
      content.append(node);
    });
    [...rules.config_deny, ...rules.deny].forEach((rule) => content.append(card(rule, '', 'never run')));
  }
  function render() {
    if (!data) return;
    content.replaceChildren();
    dirty = false;
    ({ recap: renderRecap, memory: renderMemory, tasks: renderTasks, routines: renderRoutines, skills: renderSkills, schedule: renderSchedule })[tab]();
  }
  // Answers true when the server was read and false when it could not be, for the poll's backoff.
  async function refresh(force = false) {
    if (loading) return undefined;
    loading = true;
    try {
      const next = await api();
      const wasQuiet = quiet; quiet = next.quiet.active;
      if (wasQuiet !== quiet && typeof armIdleTimer === 'function') armIdleTimer();
      button.classList.toggle('quiet', quiet);
      byId('quiet-company').checked = next.quiet.manual;
      byId('auto-quiet').checked = next.quiet.automatic;
      byId('quiet-reason').textContent = next.quiet.reason || 'Ready when you are. Watches and reminders wait quietly while this is on.';
      if (wasQuiet && !quiet && deferred) { addNote(`${deferred} updates arrived while quiet. Open the task shelf to catch up.`, 'notice', 12000); deferred = 0; }
      const different = JSON.stringify(next) !== JSON.stringify(data); data = next;
      // Never erase a draft, selected text, or an expanded result while polling.
      if (!panel.hidden && (force || (different && !dirty && !panel.contains(document.activeElement) && !content.querySelector('details[open]')))) render();
      return true;
    } catch (e) { if (!panel.hidden) error(e.message); return false; }
    finally { loading = false; }
  }
  function open(value) {
    panel.hidden = !value; button.setAttribute('aria-expanded', String(value));
    if (value) { button.classList.remove('has-return'); render(); refresh(); }
  }
  button.addEventListener('click', () => open(panel.hidden));
  content.addEventListener('input', () => { dirty = true; });
  byId('close-companion').addEventListener('click', () => { open(false); button.focus(); });
  panel.addEventListener('keydown', (event) => { if (event.key === 'Escape') { event.stopPropagation(); open(false); button.focus(); } });
  document.querySelectorAll('[data-companion-tab]').forEach((node) => node.addEventListener('click', () => {
    tab = node.dataset.companionTab;
    document.querySelectorAll('[data-companion-tab]').forEach((other) => other.setAttribute('aria-pressed', String(other === node)));
    render();
  }));
  for (const id of ['quiet-company', 'auto-quiet']) byId(id).addEventListener('change', () => act(() => api('/quiet', 'PUT', { enabled: byId('quiet-company').checked, automatic: byId('auto-quiet').checked })));
  const previous = Number(localStorage.getItem('companion-last-here') || 0);
  if (previous && Date.now() - previous > 30 * 60 * 1000) button.classList.add('has-return');
  function returned() {
    if (document.hidden) return;
    const previous = Number(localStorage.getItem('companion-last-here') || 0);
    if (previous && Date.now() - previous > 30 * 60 * 1000) button.classList.add('has-return');
    localStorage.setItem('companion-last-here', Date.now()); refresh();
  }
  document.addEventListener('visibilitychange', returned);
  returned();
  // Every 8 s while the tab is shown; a server that does not answer is asked less and less often (poll.js).
  const tick = () => { if (!document.hidden) { localStorage.setItem('companion-last-here', Date.now()); return refresh(); } };
  if (window.NovaPoll) NovaPoll.every(tick, 8000); else setInterval(tick, 8000);
})();
