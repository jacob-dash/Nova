// Her local key (app/local_token.py): the server writes it into the page as <meta name="nova-key">
// and loads this file first. Every fetch to her own address then carries it as X-Nova-Page-Key, and
// every socket to her as the subprotocol nova-key.<key> (beside "nova", which the server answers
// with), so the key is never in a URL. Nothing here on her internet page, where no key is written.
(() => {
  const key = document.querySelector('meta[name="nova-key"]')?.content;
  if (!key) return;
  const mine = (url) => { try { return new URL(url, location.href).origin === location.origin; } catch { return false; } };
  const fetchFirst = window.fetch;
  window.fetch = function (input, init) {
    const url = input instanceof Request ? input.url : String(input);
    if (mine(url)) {
      const headers = new Headers((init && init.headers) || (input instanceof Request ? input.headers : undefined));
      headers.set('X-Nova-Page-Key', key);
      init = { ...(init || {}), headers };
    }
    return fetchFirst.call(this, input, init);
  };
  const SocketFirst = window.WebSocket;
  window.WebSocket = class extends SocketFirst {
    constructor(url, protocols) {
      const u = new URL(url, location.href);
      if (u.host !== location.host) { super(url, protocols); return; }
      const asked = protocols == null ? [] : [].concat(protocols);
      super(u.href, ['nova', `nova-key.${key}`, ...asked.filter((p) => p !== 'nova' && !String(p).startsWith('nova-key.'))]);
    }
  };
})();
