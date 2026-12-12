# Optional automatic CAPTCHA completion

The existing captcha.spherein.space desk supports an optional 2Captcha adapter.
It attempts one solve per queued challenge, one request at a time, with a
120-second deadline once the attempt starts. Failures remain in the manual queue.
Opening the live view cancels the automatic attempt. Already submitted provider
tasks may still be billed even if Nova cancels or times out.

To enable it, set `TWOCAPTCHA_API_KEY` in the environment of the process that
starts Nova, then add this to `config.json` and restart Nova:

```json
"captcha_solver": {
  "enabled": true,
  "provider": "2captcha",
  "api_key_env": "TWOCAPTCHA_API_KEY",
  "allowed_hosts": ["example.com"]
}
```

Replace example.com with each exact challenge-page hostname (subdomains must be
listed separately). The default is disabled. The API key stays out of the config,
queue, and browser. The provider receives the challenge page URL and widget site
key; configure only sites whose URLs you intend to share. No cookies are sent.

This initial adapter supports a single declarative, standard reCAPTCHA v2 or
Turnstile widget in the top-level page, with a response field or named callback.
It does not automatically submit forms. A token alone does not mark a job solved:
the existing detector must find the page clear. Forms needing submission stay
in the manual queue. Invisible widgets, managed Cloudflare challenges, action or
cdata widgets, embedded widgets, hCaptcha, and other challenge types stay manual.
Explicit access-denied pages keep their existing blocked behavior.

`provider` currently accepts only `2captcha`; other values disable attempts.
The adapter lives in `app/captcha_solver.py` and can be extended for more providers.
Local tests use mocked provider results and real Chromium; no paid requests are
made by the tests. Provider integration has not been validated with a live key.
