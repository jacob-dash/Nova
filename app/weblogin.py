"""Signing in to her page from the internet (https://<web_hostname>).

Her ordinary port trusts whatever reaches it, which is right for 127.0.0.1 and
wrong for the internet. So the server listens on a second loopback port
(web_port) and the Cloudflare Tunnel is pointed at that one only. Everything
arriving there is treated as a stranger until it carries a session cookie:

  1. The owner writes !weblogin in the Discord DM. The bridge asks the local
     port for a one-time password (POST /api/weblogin) and posts it in the DM.
  2. The password is typed at https://<web_hostname>/login within ten minutes.
     It works once and buys a session cookie for web_session_days.
  3. !weblogin off signs every browser out and cancels a waiting password.

Which port a request came in on is a fact about the socket, not a header, so
nothing a visitor sends can make a tunnel request look local. Only hashes of
passwords and session tokens are kept; sessions survive a restart in
data/web-sessions.json.

config.json: web_hostname (blank: all of this is off), web_port (8778),
web_session_days (30).
"""
import hashlib
import hmac
import json
import secrets
import time
from collections import deque
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # nothing that reads two ways (no i, l, o, 0, 1)
GROUPS, GROUP = 4, 4          # xxxx-xxxx-xxxx-xxxx, about 79 bits
PASSWORD_MINUTES = 10
COOKIE = "__Host-nova"        # the prefix makes browsers insist on Secure, Path=/ and no Domain
WINDOW = 600                  # seconds over which wrong passwords are counted
PER_ADDRESS = 5
# Wrong passwords are counted per address only. A limit for everyone together
# would let any stranger lock the owner out by guessing wrong 100 times, and
# guessing gains nothing: 79 bits, one password at a time, for ten minutes.
# The record is capped so a flood of guesses cannot grow it without end.
WRONG_KEPT = 5000
MAX_BODY = 2000               # bytes; a sign-in is one short JSON object
MAX_SESSIONS = 20
# Never served through the tunnel, signed in or not: the CLI's tool channel and
# the door that hands out passwords.
LOCAL_ONLY_PATHS = ("/mcp", "/api/weblogin")
# Served to anyone: her icon and the home-screen manifest. A phone fetches these
# without the cookie when the page is saved to its home screen.
PUBLIC_PATHS = ("/manifest.json", "/icons/icon-192.png", "/icons/icon-512.png",
                "/icons/apple-touch-icon.png", "/icons/favicon-32.png", "/login.js")
# Scripts only from her own files: an injected <script> or inline handler does not
# run. PixiJS 6 compiles shaders with new Function and the Cubism core uses
# WebAssembly, hence the two eval allowances; nothing else needs them.
SCRIPTS = "script-src 'self' 'unsafe-eval' 'wasm-unsafe-eval'; object-src 'none'; base-uri 'none'"
PAGE_CSP = SCRIPTS + "; frame-ancestors 'self'"          # her page (app/server.py adds it)
HSTS = "max-age=31536000"
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": SCRIPTS + "; form-action 'self'; frame-ancestors 'none'",
    "Strict-Transport-Security": HSTS,
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clean(password):
    return "".join(c for c in str(password or "").lower() if c.isalnum())


class Gate:
    def __init__(self, cfg, data_dir, page=None):
        self.hostname = str(cfg.get("web_hostname") or "").strip().lower().strip(".")
        try:
            self.port = int(cfg.get("web_port") or 8778)
            self.days = min(max(float(cfg.get("web_session_days") or 30), 0.01), 365)
        except (TypeError, ValueError):
            self.port, self.days = 8778, 30
        self.file = Path(data_dir) / "web-sessions.json"
        self.page = Path(page) if page else Path(__file__).resolve().parent.parent / "web" / "login.html"
        self.listening = False   # set once the second port is really open (see server.main)
        self.pending = None      # (hash of the waiting password, when it lapses)
        self.wrong = deque(maxlen=WRONG_KEPT)   # (time, address) of wrong passwords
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
        now = time.time()
        return {k: v for k, v in saved.items()
                if isinstance(v, dict) and isinstance(v.get("expires"), (int, float)) and v["expires"] > now
                } if isinstance(saved, dict) else {}

    def _save(self):
        self.file.parent.mkdir(exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.sessions, indent=1), encoding="utf-8")
        tmp.replace(self.file)

    # -------------------------------------------------------- passwords ----
    def new_password(self):
        """A fresh one-time password; one asked for earlier stops working."""
        password = "-".join("".join(secrets.choice(ALPHABET) for _ in range(GROUP)) for _ in range(GROUPS))
        self.pending = (_hash(_clean(password)), time.time() + PASSWORD_MINUTES * 60)
        return password

    def throttled(self, address):
        now = time.time()
        while self.wrong and now - self.wrong[0][0] >= WINDOW:
            self.wrong.popleft()
        return sum(a == address for _, a in self.wrong) >= PER_ADDRESS

    def sign_in(self, password, address="", agent=""):
        """The session token for a right password, else None. A password works once."""
        pending, self.pending = self.pending, None
        given = _hash(_clean(password))
        if not pending or time.time() > pending[1]:
            self.wrong.append((time.time(), address))
            return None
        if not hmac.compare_digest(given, pending[0]):
            self.pending = pending              # a wrong guess does not spend it
            self.wrong.append((time.time(), address))
            return None
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.sessions = dict(sorted(self._load_live().items(), key=lambda kv: kv[1].get("created", 0))[-(MAX_SESSIONS - 1):])
        self.sessions[_hash(token)] = {"created": now, "expires": now + self.days * 86400,
                                      "address": str(address)[:60], "agent": str(agent)[:200]}
        self._save()
        return token

    def _load_live(self):
        now = time.time()
        return {k: v for k, v in self.sessions.items() if v["expires"] > now}

    def valid(self, token):
        if not token or len(token) > 200:
            return False
        session = self.sessions.get(_hash(token))
        return bool(session) and session["expires"] > time.time()

    def sign_out(self, token):
        if token and self.sessions.pop(_hash(token), None):
            self._save()

    def sign_out_all(self):
        """Every browser is signed out and a waiting password cancelled. Returns how many."""
        count, self.sessions, self.pending = len(self._load_live()), {}, None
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
                and self.valid(ws.cookies.get(COOKIE)))

    def _cookie(self, response, token, age):
        response.set_cookie(COOKIE, token, max_age=age, path="/", secure=True, httponly=True, samesite="strict")
        return response

    async def guard(self, request: Request):
        """What a tunnel request gets instead of the page: the sign-in page, the
        answer to a sign-in, or a refusal. None when it is signed in and may pass."""
        origin = request.headers.get("origin")
        if request.headers.get("host", "").lower() != self.hostname or (origin is not None and origin != self.origin):
            return JSONResponse({"error": "forbidden"}, status_code=403, headers=HEADERS)
        path, method = request.url.path, request.method
        signed_in = self.valid(request.cookies.get(COOKIE))
        if path == "/login" and method in ("GET", "HEAD"):
            if signed_in:
                return RedirectResponse("/", status_code=303, headers=HEADERS)
            return FileResponse(self.page, headers=HEADERS)
        if path == "/auth/login" and method == "POST":
            return await self._answer_sign_in(request)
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

    async def _answer_sign_in(self, request):
        address = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
        if self.throttled(address):
            return JSONResponse({"error": "Too many wrong passwords. Wait ten minutes, then ask for a new one with !weblogin."},
                                status_code=429, headers=HEADERS)
        try:
            body = json.loads(await self._small_body(request))
            password = body.get("password") if isinstance(body, dict) else None
        except ValueError:      # too long, not JSON, or not text
            password = None
        token = self.sign_in(password, address, request.headers.get("user-agent", "")) if isinstance(password, str) else None
        stamp = time.strftime("%H:%M:%S")
        if not token:
            print(stamp, f"[weblogin] wrong or expired password from {address}", flush=True)
            return JSONResponse({"error": "That password is wrong or has expired. Send !weblogin in the Discord DM for a new one."},
                                status_code=401, headers=HEADERS)
        print(stamp, f"[weblogin] signed in from {address}", flush=True)
        return self._cookie(JSONResponse({"ok": True}, headers=HEADERS), token, int(self.days * 86400))

    @staticmethod
    async def _small_body(request):
        """The request body, read no further than MAX_BODY bytes. Content-Length
        alone is not enough: a chunked request has none and could send anything."""
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            raise ValueError("too long")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                raise ValueError("too long")
        return body
