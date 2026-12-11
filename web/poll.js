'use strict';
// For her pages that keep asking the server: the companion panel, the jobs sheet, the research page
// and the monitor. Loaded before them (index.html, research.html, dashboard.html).
//
// NovaPoll.seen(response): over the internet a 401 means the sign-in has lapsed or was ended at the
//   portal, so the page goes to /login, once. On this PC a 401 is about her local key, not a sign-in,
//   and is left to the caller.
// NovaPoll.json(response): the answer as JSON, or undefined when it is something else (a sign-in
//   page, a proxy's error page), so the caller can say "no answer" instead of showing a parse error.
// NovaPoll.every(tick, ms): tick() every ms. It answers true (it worked), false (it failed) or
//   nothing (it skipped, as while the tab is hidden). Each failure in a row doubles the wait, up to
//   a minute; the first success puts it back.
(() => {
  const LONGEST = 60000;
  const here = ['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname);
  let leaving = false;

  function seen(response) {
    if (response.status === 401 && !here && !leaving) {
      leaving = true;
      location.replace('/login');
    }
    return response;
  }

  async function json(response) {
    seen(response);
    try { return await response.json(); } catch { return undefined; }
  }

  const wait = (ms, misses) => Math.min(LONGEST, ms * 2 ** misses);

  function every(tick, ms) {
    let misses = 0;
    const run = async () => {
      let ok;
      try { ok = await tick(); } catch { ok = false; }
      if (ok === false) misses++; else if (ok === true) misses = 0;
      setTimeout(run, wait(ms, misses));
    };
    setTimeout(run, ms);
  }

  window.NovaPoll = { seen, json, wait, every };
})();
