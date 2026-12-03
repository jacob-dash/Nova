// The sign-in page's form (web/login.html). A file of its own, not inline, so the
// page's Content-Security-Policy can refuse every inline script (app/weblogin.py).
'use strict';
const form = document.getElementById('form'), go = document.getElementById('go'), problem = document.getElementById('problem');
form.addEventListener('submit', async (e) => {
  e.preventDefault();
  go.disabled = true;
  problem.textContent = '';
  try {
    const reply = await fetch('/auth/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
      body: JSON.stringify({ password: document.getElementById('password').value }),
    });
    if (reply.ok) return location.replace('/');
    problem.textContent = (await reply.json().catch(() => ({}))).error || 'Could not sign in.';
  } catch {
    problem.textContent = 'Could not reach Nova. Is the PC on?';
  }
  go.disabled = false;
});
