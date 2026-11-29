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
    const value = await response.json();
    if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : 'Could not save this change. Check the fields.');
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
  function render() {
    if (!data) return;
    content.replaceChildren();
    dirty = false;
    ({ recap: renderRecap, memory: renderMemory, tasks: renderTasks, routines: renderRoutines })[tab]();
  }
  async function refresh(force = false) {
    if (loading) return;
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
    } catch (e) { if (!panel.hidden) error(e.message); }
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
  setInterval(() => { if (!document.hidden) { localStorage.setItem('companion-last-here', Date.now()); refresh(); } }, 8000);
})();
