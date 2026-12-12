"""Optional, bounded 2Captcha adapter for declarative v2/Turnstile widgets."""
import asyncio
import os
from urllib.parse import urlsplit

import httpx


DISCOVER = """() => {
  const nodes = [...document.querySelectorAll('.g-recaptcha[data-sitekey], .cf-turnstile[data-sitekey]')];
  if (nodes.length !== 1 || window._cf_chl_opt) return null;
  const el = nodes[0];
  if (el.dataset.size === 'invisible' || el.dataset.action || el.dataset.cdata) return null;
  return {kind: el.classList.contains('cf-turnstile') ? 'turnstile' : 'recaptcha',
          key: el.dataset.sitekey, callback: el.dataset.callback || ''};
}"""

APPLY = """({widget, token}) => {
  const selector = widget.kind === 'turnstile' ? '.cf-turnstile[data-sitekey]' : '.g-recaptcha[data-sitekey]';
  const el = document.querySelector(selector);
  if (!el || el.dataset.sitekey !== widget.key) return false;
  const name = widget.kind === 'turnstile' ? 'cf-turnstile-response' : 'g-recaptcha-response';
  const fields = [...document.getElementsByName(name)];
  let cb = window;
  for (const part of widget.callback.split('.')) cb = cb && cb[part];
  if (!fields.length && typeof cb !== 'function') return false;
  for (const field of fields) {
    field.value = token;
    field.dispatchEvent(new Event('input', {bubbles:true}));
    field.dispatchEvent(new Event('change', {bubbles:true}));
  }
  if (typeof cb === 'function') cb(token);
  return true;
}"""


class Solver:
    def __init__(self, cfg):
        cfg = cfg if isinstance(cfg, dict) else {}
        self.enabled = cfg.get('enabled') is True
        self.provider = cfg.get('provider', '2captcha')
        self.key = os.environ.get(str(cfg.get('api_key_env') or 'TWOCAPTCHA_API_KEY'), '')
        hosts = cfg.get('allowed_hosts', [])
        self.hosts = {str(h).lower().rstrip('.') for h in hosts} if isinstance(hosts, list) else set()
        self.timeout = 120
        self.slots = asyncio.Semaphore(1)

    def eligible(self, url):
        parsed = urlsplit(url)
        return (self.enabled and self.provider == '2captcha' and bool(self.key)
                and parsed.scheme in ('http', 'https') and parsed.hostname in self.hosts)

    async def token(self, url, widget):
        task_type = 'TurnstileTaskProxyless' if widget['kind'] == 'turnstile' else 'RecaptchaV2TaskProxyless'
        async with httpx.AsyncClient(timeout=20) as client:
            async def post(path, payload):
                response = await client.post('https://api.2captcha.com/' + path,
                                             json={'clientKey': self.key, **payload})
                response.raise_for_status()
                result = response.json()
                if result.get('errorId', 0):
                    raise ValueError('Provider rejected the task')
                return result

            created = await post('createTask', {'task': {'type': task_type, 'websiteURL': url,
                                                       'websiteKey': widget['key']}})
            task_id = created['taskId']
            while True:
                await asyncio.sleep(5)
                result = await post('getTaskResult', {'taskId': task_id})
                if result.get('status') == 'ready':
                    solution = result.get('solution', {})
                    token = solution.get('token') or solution.get('gRecaptchaResponse')
                    if not isinstance(token, str) or not token:
                        raise ValueError('Provider returned no token')
                    return token

    async def attempt(self, page, can_apply):
        url = page.url
        if not self.eligible(url):
            return 'Automatic solver is not configured for this site'
        async with self.slots:
            async with asyncio.timeout(self.timeout):
                if not can_apply() or page.url != url:
                    return 'Manual handoff or page changed'
                widget = await page.evaluate(DISCOVER)
                if not widget or not widget.get('key'):
                    return 'This widget needs manual solving'
                token = await self.token(url, widget)
                if not can_apply() or page.url != url or await page.evaluate(DISCOVER) != widget:
                    return 'Manual handoff or page changed'
                applied = await page.evaluate(APPLY, {'widget': widget, 'token': token})
                return 'Token delivered; checking page' if applied else 'Widget needs manual completion'
