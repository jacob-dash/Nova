"""Signing in to her page from the internet (https://<web_hostname>).

Her ordinary port trusts whatever reaches it, which is right for 127.0.0.1 and
wrong for the internet. So the server listens on a second loopback port
(web_port) and the Cloudflare Tunnel is pointed at that one only. Everything
arriving there is treated as a stranger until it carries a session cookie, and
the only way to get one is signing in with GitHub:

  1. https://<web_hostname>/login has one button, to /auth/github, which sends
     the browser to GitHub with a random state (kept here and in a short-lived
     cookie, so the way back is tied to a sign-in this browser started).
  2. GitHub sends it back to /auth/github/callback with a code. The code is
     traded for a token (with the client secret, from github_key_file), the
     token is used once to ask GitHub who this is, and is not kept.
  3. Only a numeric account id in github_user_ids gets a session cookie, for
     web_session_days. Ids, not logins: a GitHub username can be renamed and
     then taken by someone else.

The sphere-auth gateway in front of every *.spherein.space site may also vouch
for a visitor already signed in at its portal: it adds X-Sphere-Auth, signed
over {sub, host, amr, iat, exp} (v1 HMAC with %LOCALAPPDATA%\\sphere-auth\\shared.key,
or v2 Ed25519 with signing.pub; app/sphere_auth.py is the gateway's reference
verifier). It counts as signed in only when it names web_hostname (the Host
header is not consulted), lives at most about 60 seconds, carries an amr list
without "guest", and sub is in github_user_ids, the same list as above. No cookie is issued:
the gateway sends it again on every request, and strips one a visitor sends.
/login offers /.sphere/login, which the gateway answers. Signing out here ends
only Nova's own session; the portal's is signed out at the portal.

!weblogin off in the Discord DM signs every browser out (POST /api/weblogin,
answered on the local port only); plain !weblogin answers with the link.

Which port a request came in on is a fact about the socket, not a header, so
nothing a visitor sends can make a tunnel request look local. Only hashes of
session tokens are kept; sessions survive a restart in data/web-sessions.json.

config.json: web_hostname (blank: all of this is off), web_port (8778),
web_session_days (30), github_client_id (blank: nobody can sign in),
github_user_ids (the accounts let in; empty lets nobody in), github_key_file
(default %LOCALAPPDATA%\\waifu\\github-oauth.key).
"""
import hashlib
import hmac
import html
import json
import os
import secrets
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import sphere_auth

COOKIE = "__Host-nova"        # the prefix makes browsers insist on Secure, Path=/ and no Domain
WINDOW = 600                  # seconds over which failed sign-ins are counted
PER_ADDRESS = 5
# Failed sign-ins are counted per address only: a limit for everyone together
# would let any stranger lock the owner out by failing on purpose. The record is
# capped so a flood cannot grow it without end.
WRONG_KEPT = 5000
MAX_SESSIONS = 20
GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"
GITHUB_USER = "https://api.github.com/user"
GITHUB_COOKIE = "__Host-nova-github"   # the state of a sign-in this browser started
GITHUB_MINUTES = 10
GITHUB_PENDING = 200                   # sign-ins started and not yet back, at most
# ...and from any one address. Starting one needs no session, so without this a
# stranger could start sign-ins in a loop and push the owner's out of the list
# while he is at GitHub.
GITHUB_PENDING_PER_ADDRESS = 3
# Never served through the tunnel, signed in or not: the CLI's tool channel and
# the door that signs every browser out.
LOCAL_ONLY_PATHS = ("/mcp", "/api/weblogin")
# Served to anyone: her icon and the home-screen manifest. A phone fetches these
# without the cookie when the page is saved to its home screen.
PUBLIC_PATHS = ("/manifest.json", "/icons/icon-192.png", "/icons/icon-512.png",
                "/icons/apple-touch-icon.png", "/icons/favicon-32.png")
# Scripts only from her own files: an injected <script> or inline handler does not
# run. PixiJS 6 compiles shaders with new Function and the Cubism core uses
# WebAssembly, hence the two eval allowances; nothing else needs them.
SCRIPTS = "script-src 'self' 'unsafe-eval' 'wasm-unsafe-eval'; object-src 'none'; base-uri 'none'"
PAGE_CSP = SCRIPTS + "; frame-ancestors 'self'"          # her page (app/server.py adds it)
HSTS = "max-age=31536000"
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": SCRIPTS + "; form-action 'none'; frame-ancestors 'none'",
    "Strict-Transport-Security": HSTS,
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Gate:
    def __init__(self, cfg, data_dir, page=None):
        self.hostname = str(cfg.get("web_hostname") or "").strip().lower().strip(".")
        try:
            self.port = int(cfg.get("web_port") or 8778)
            self.days = min(max(float(cfg.get("web_session_days") or 30), 0.01), 365)
        except (TypeError, ValueError):
            self.port, self.days = 8778, 30
        self.github_id = str(cfg.get("github_client_id") or "").strip()
        ids = cfg.get("github_user_ids") or []
        self.github_users = {int(i) for i in (ids if isinstance(ids, list) else [ids])
                             if str(i).strip().isdigit()}
        self.github_key = Path(os.path.expandvars(os.path.expanduser(str(
            cfg.get("github_key_file") or Path(os.environ.get("LOCALAPPDATA", "")) / "waifu" / "github-oauth.key"))))
        self.github_states = {}  # hash of a state -> when it lapses
        self.github_from = {}    # hash of a state -> the address that started it
        self.github_http = None  # for tests: an httpx transport standing in for GitHub
        self.file = Path(data_dir) / "web-sessions.json"
        self.page = Path(page) if page else Path(__file__).resolve().parent.parent / "web" / "login.html"
        self.listening = False   # set once the second port is really open (see server.main)
        self.wrong = deque(maxlen=WRONG_KEPT)   # (time, address) of failed sign-ins
        self.sessions = self._load()

    # ------------------------------------------------------------ state ----
    @property
    def enabled(self):
        return bool(self.hostname) and self.port > 0

    @property
    def origin(self):
        return f"https://{self.hostname}"

    def _load(self):
        try:
            saved = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in saved.items()
                if isinstance(v, dict) and isinstance(v.get("expires"), (int, float)) and self._allowed(v)
                } if isinstance(saved, dict) else {}

    def _save(self):
        self.file.parent.mkdir(exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.sessions, indent=1), encoding="utf-8")
        tmp.replace(self.file)

    # --------------------------------------------------------- sessions ----
    def throttled(self, address):
        now = time.time()
        while self.wrong and now - self.wrong[0][0] >= WINDOW:
            self.wrong.popleft()
        return sum(a == address for _, a in self.wrong) >= PER_ADDRESS

    def _new_session(self, address, agent, via):
        """A new session token; only its hash is kept. The oldest go past MAX_SESSIONS."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.sessions = dict(sorted(self._load_live().items(), key=lambda kv: kv[1].get("created", 0))[-(MAX_SESSIONS - 1):])
        self.sessions[_hash(token)] = {"created": now, "expires": now + self.days * 86400, "via": via,
                                      "address": str(address)[:60], "agent": str(agent)[:200]}
        self._save()
        return token

    def _load_live(self):
        now = time.time()
        return {k: v for k, v in self.sessions.items() if v["expires"] > now and self._allowed(v)}

    def _allowed(self, session):
        """A session counts only if GitHub signed it in as an account still in
        github_users. Sessions from before GitHub sign-in (the old passwords) carry
        no such tag, and taking an id out of the list ends its sessions too."""
        via = str(session.get("via") or "")
        return (via.startswith("github:") and via[7:].isdigit()
                and int(via[7:]) in self.github_users and session["expires"] > time.time())

    def valid(self, token):
        if not token or len(token) > 200:
            return False
        session = self.sessions.get(_hash(token))
        return bool(session) and self._allowed(session)

    def vouched(self, headers):
        """Whether the sphere-auth gateway vouches for an allowed account, for this Host."""
        # Pinned to her own name (not the Host header); guest links and tokens without amr are refused.
        if not self.hostname:
            return False
        who = sphere_auth.identity(headers.get(sphere_auth.HEADER), None, guests=False, expect_host=self.hostname)
        sub = str(who.get("sub") or "") if who else ""
        return sub.isdigit() and int(sub) in self.github_users

    def sign_out(self, token):
        if token and self.sessions.pop(_hash(token), None):
            self._save()

    def sign_out_all(self):
        """Every browser is signed out and sign-ins on their way back cancelled. Returns how many."""
        count, self.sessions, self.github_states, self.github_from = len(self._load_live()), {}, {}, {}
        self._save()
        return count

    # --------------------------------------------------------- requests ----
    def remote(self, scope):
        """Whether a request or socket came in on the tunnel's port."""
        if not self.enabled:
            return False
        server = scope.get("server")
        return bool(server) and server[1] == self.port

    def socket_ok(self, ws):
        """A websocket on the tunnel's port: her own page, signed in."""
        return (ws.headers.get("host", "").lower() == self.hostname
                and ws.headers.get("origin") == self.origin
                and (self.valid(ws.cookies.get(COOKIE)) or self.vouched(ws.headers)))

    def _cookie(self, response, token, age):
        response.set_cookie(COOKIE, token, max_age=age, path="/", secure=True, httponly=True, samesite="strict")
        return response

    async def guard(self, request: Request):
        """What a tunnel request gets instead of the page: the sign-in page, a step
        of signing in with GitHub, or a refusal. None when it is signed in and may pass."""
        origin = request.headers.get("origin")
        if request.headers.get("host", "").lower() != self.hostname or (origin is not None and origin != self.origin):
            return JSONResponse({"error": "forbidden"}, status_code=403, headers=HEADERS)
        path, method = request.url.path, request.method
        signed_in = self.valid(request.cookies.get(COOKIE)) or self.vouched(request.headers)
        if path == "/login" and method in ("GET", "HEAD"):
            if signed_in:
                return RedirectResponse("/", status_code=303, headers=HEADERS)
            return HTMLResponse(self.login_page(), headers=HEADERS)
        if path == "/auth/github" and method == "GET" and self.github_ready:
            return self._github_start(request)
        if path == "/auth/github/callback" and method == "GET" and self.github_ready:
            return await self._github_callback(request)
        if path == "/auth/logout" and method == "POST":
            self.sign_out(request.cookies.get(COOKIE))
            return self._cookie(JSONResponse({"ok": True}, headers=HEADERS), "", 0)
        if path in LOCAL_ONLY_PATHS:
            return JSONResponse({"error": "not found"}, status_code=404, headers=HEADERS)
        if signed_in or (path in PUBLIC_PATHS and method in ("GET", "HEAD")):
            return None
        if method in ("GET", "HEAD") and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse("/login", status_code=303, headers=HEADERS)
        return JSONResponse({"error": "sign in first", "login": "/login"}, status_code=401, headers=HEADERS)

    # ----------------------------------------------------------- GitHub ----
    @property
    def github_ready(self):
        """Sign-in works only when there is an app to ask and an account to let in."""
        return bool(self.github_id) and bool(self.github_users)

    @property
    def github_callback(self):
        return self.origin + "/auth/github/callback"

    def login_page(self):
        """login.html with the GitHub button, or with the note that sign-in is not set up;
        the spherein.space link whenever there is an account to let in."""
        page = self.page.read_text(encoding="utf-8")
        for block, keep in (("github", self.github_ready), ("off", not self.github_ready),
                            ("sphere", bool(self.github_users))):
            if not keep:
                start, end = page.find(f"<!-- {block} -->"), page.find(f"<!-- /{block} -->")
                if start >= 0 and end > start:
                    page = page[:start] + page[end + len(f"<!-- /{block} -->"):]
        return page

    def _address(self, request):
        return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")

    def _github_start(self, request):
        """Off to GitHub, with a fresh state kept here and in this browser."""
        address = self._address(request)
        if self.throttled(address):
            return self._github_problem("Too many failed sign-ins from here. Wait ten minutes.", status=429)
        now = time.time()
        self.github_states = {k: v for k, v in self.github_states.items() if v > now}
        self.github_from = {k: a for k, a in self.github_from.items() if k in self.github_states}
        mine = [k for k, a in self.github_from.items() if a == address]
        while len(mine) >= GITHUB_PENDING_PER_ADDRESS:   # an address only ever pushes out its own
            oldest = min(mine, key=self.github_states.get)
            mine.remove(oldest)
            self.github_states.pop(oldest, None)
            self.github_from.pop(oldest, None)
        while len(self.github_states) >= GITHUB_PENDING:
            oldest = min(self.github_states, key=self.github_states.get)
            self.github_states.pop(oldest)
            self.github_from.pop(oldest, None)
        state = secrets.token_urlsafe(32)
        self.github_states[_hash(state)] = now + GITHUB_MINUTES * 60
        self.github_from[_hash(state)] = address
        query = urlencode({"client_id": self.github_id, "redirect_uri": self.github_callback,
                           "state": state, "allow_signup": "false"})
        response = RedirectResponse(f"{GITHUB_AUTHORIZE}?{query}", status_code=303, headers=HEADERS)
        # Lax, not Strict: the way back is a navigation from github.com, which must carry it.
        response.set_cookie(GITHUB_COOKIE, state, max_age=GITHUB_MINUTES * 60, path="/",
                            secure=True, httponly=True, samesite="lax")
        return response

    async def _github_callback(self, request):
        address, query = self._address(request), request.query_params
        if self.throttled(address):
            return self._github_problem("Too many failed sign-ins from here. Wait ten minutes.", status=429)
        state, cookie = query.get("state") or "", request.cookies.get(GITHUB_COOKIE) or ""
        lapses = self.github_states.pop(_hash(state), None) if state else None   # a state works once
        self.github_from.pop(_hash(state), None)
        stamp = time.strftime("%H:%M:%S")
        if not (state and cookie and hmac.compare_digest(state, cookie) and lapses and lapses > time.time()):
            # Counted only when this browser did start a sign-in: any web page can
            # make the owner's browser fetch this address (an <img>), but it cannot
            # send the Lax cookie along, so it cannot lock him out by failing.
            if cookie:
                self.wrong.append((time.time(), address))
            print(stamp, f"[weblogin] GitHub sign-in with an unknown or lapsed state from {address}", flush=True)
            return self._github_problem("This sign-in was not started in this browser, or took longer than ten minutes.")
        code = query.get("code") or ""
        if query.get("error") or not code or len(code) > 200:
            return self._github_problem("GitHub did not sign you in (it was cancelled or refused).")
        try:
            user_id, login = await self._github_who(code)
        except Exception as e:     # never the secret: it is only ever in a request body
            print(stamp, f"[weblogin] GitHub sign-in failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
            return self._github_problem("Could not finish signing in with GitHub. Try again.", status=502)
        if user_id not in self.github_users:
            self.wrong.append((time.time(), address))
            print(stamp, f"[weblogin] GitHub account {login} ({user_id}) is not allowed, from {address}", flush=True)
            return self._github_problem("That GitHub account is not allowed here.")
        token = self._new_session(address, request.headers.get("user-agent", ""), f"github:{user_id}")
        print(stamp, f"[weblogin] signed in with GitHub as {login} from {address}", flush=True)
        # A page, not a redirect: a redirect would still count as the navigation that
        # came from github.com, and the browser would hold back the Strict cookie on
        # it. A page of our own that moves on is a same-site navigation.
        response = self._github_page("Signed in", "Signed in. Opening Nova...", refresh=True)
        response.delete_cookie(GITHUB_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return self._cookie(response, token, int(self.days * 86400))

    async def _github_who(self, code):
        """(account id, login) for a code GitHub handed back. The token is used for
        this one question and not kept."""
        secret = self.github_key.read_text(encoding="utf-8-sig").strip()
        if not secret:
            raise RuntimeError(f"no client secret in {self.github_key}")
        async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False,
                                     transport=self.github_http) as client:
            r = await client.post(GITHUB_TOKEN, headers={"Accept": "application/json"}, data={
                "client_id": self.github_id, "client_secret": secret,
                "code": code, "redirect_uri": self.github_callback})
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            token = body.get("access_token") if isinstance(body, dict) else None
            if not token:
                raise RuntimeError(f"no token from GitHub ({body.get('error') if isinstance(body, dict) else r.status_code})")
            r = await client.get(GITHUB_USER, headers={
                "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "nova-weblogin"})
            r.raise_for_status()
            user = r.json()
            return int(user["id"]), str(user.get("login") or "?")[:40]

    def _github_problem(self, text, status=403):
        response = self._github_page("Not signed in", text, status=status)
        response.delete_cookie(GITHUB_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return response

    def _github_page(self, title, text, status=200, refresh=False):
        meta = '<meta http-equiv="refresh" content="0;url=/">' if refresh else ""
        link = '<a href="/">Open Nova</a>' if refresh else '<a href="/login">Back to sign-in</a>'
        page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}'
                f'<meta name="robots" content="noindex, nofollow"><title>Nova - {html.escape(title)}</title>'
                '<style>body{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:#12131a;'
                'color:#e8e8f0;font:16px/1.5 system-ui,sans-serif}a{color:#f0b95a}</style></head>'
                f'<body><main><p>{html.escape(text)}</p><p>{link}</p></main></body></html>')
        return HTMLResponse(page, status_code=status, headers=HEADERS)
