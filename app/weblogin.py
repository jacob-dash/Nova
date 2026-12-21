"""Her page from the internet (https://<web_hostname>), behind the sphere-auth gateway.

Her ordinary port trusts whatever reaches it, which is right for 127.0.0.1 and
wrong for the internet. So the server listens on a second loopback port
(web_port) and the gateway (which the Cloudflare Tunnel points at) is the only
thing in front of that one. Everything arriving there is treated as a stranger
unless the gateway vouches for it.

Signing in happens only at the gateway's portal (GitHub plus a security key);
Nova has no sign-in of her own, no cookie and no sessions. For a visitor signed
in there the gateway adds X-Sphere-Auth to every request, a v2 assertion signed
with Ed25519 over {sub, host, amr, iat, exp} (public key in
%LOCALAPPDATA%\\sphere-auth\\signing.pub; app/sphere_auth.py is the gateway's
reference verifier). It counts only when it is v2, names web_hostname (the Host
header is not consulted), lives at most about 60 seconds, carries an amr list
without "guest" (Nova has no guest access), and sub is in github_user_ids. It
must also name a sign-in made with a security key ("hwk" in amr; web_require_amr
in config.json lists what counts, [] for any): the gateway asks for that already
("requireAmr"), and here it keeps out a TV or enrolment session. The "api"
assertions the gateway makes for its API keys (api.spherein.space, scope nova) count
only on the few GETs in API_ROUTES, whatever web_require_amr says. The
gateway strips one a visitor sends. /login sends the browser on to the portal
(/.sphere/login), and signing out is done at the portal.

!weblogin in the Discord DM answers with the link (POST /api/weblogin, answered
on the local port only); !weblogin off closes every page open over the internet.

Which port a request came in on is a fact about the socket, not a header, so
nothing a visitor sends can make a tunnel request look local.

config.json: web_hostname (blank: all of this is off), web_port (8778),
github_user_ids (the numeric GitHub account ids let in; empty lets nobody in).
"""
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse

from app import sphere_auth

PORTAL_LOGIN = "/.sphere/login"   # answered by the gateway, not by Nova
# Never served through the tunnel, signed in or not: the CLI's tool channel and
# the door the Discord bridge uses.
LOCAL_ONLY_PATHS = ("/mcp", "/api/weblogin")
# Served to anyone: her icon and the home-screen manifest. A phone fetches these
# without credentials when the page is saved to its home screen. /healthz: {"ok": true, "boot": ...} for monitors.
PUBLIC_PATHS = ("/healthz", "/manifest.json", "/icons/icon-192.png", "/icons/icon-512.png",
                "/icons/apple-touch-icon.png", "/icons/favicon-32.png")
# What the gateway's api.spherein.space may read for an API key with scope "nova" (amr ["api"], no
# security key): these GETs, exact paths, any query. The gateway picks the fields it passes on
# (no chat, memory, mail or prompt text). Everything else, and every socket, still needs "hwk",
# whatever web_require_amr says. Checked with sphere_auth.amr_allows.
API_ROUTES = ("/api/status", "/api/usage", "/api/plan-usage", "/api/t3/jobs", "/api/schedule", "/api/brief/text")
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


class Gate:
    def __init__(self, cfg):
        self.hostname = str(cfg.get("web_hostname") or "").strip().lower().strip(".")
        try:
            self.port = int(cfg.get("web_port") or 8778)
        except (TypeError, ValueError):
            self.port = 8778
        ids = cfg.get("github_user_ids") or []
        self.allowed = {int(i) for i in (ids if isinstance(ids, list) else [ids])
                        if str(i).strip().isdigit()}
        wanted = cfg.get("web_require_amr", ["hwk"])
        self.require_amr = {str(a) for a in wanted} if isinstance(wanted, list) else {"hwk"}
        self.listening = False   # set once the second port is really open (see server.main)

    @property
    def enabled(self):
        return bool(self.hostname) and self.port > 0

    @property
    def ready(self):
        """Anyone can get in only when there is an account to let in."""
        return bool(self.allowed)

    @property
    def origin(self):
        return f"https://{self.hostname}"

    def vouched(self, headers, method=None, path=None):
        """Whether the gateway vouches (v2, for this name, not a guest) for an allowed account.
        An API-key assertion (amr has "api") counts only for a method and path in API_ROUTES;
        without them (a websocket) it never does."""
        if not self.hostname:
            return False
        token = headers.get(sphere_auth.HEADER) or ""
        if not token.startswith("v2."):
            return False
        # Pinned to her own name (not the Host header); guests and tokens without amr are refused.
        who = sphere_auth.identity(token, None, guests=False, expect_host=self.hostname)
        sub = str(who.get("sub") or "") if who else ""
        if not who:
            return False
        if sphere_auth.is_api(who):
            if method is None or not sphere_auth.amr_allows(who, method, path or "", API_ROUTES):
                return False
        elif self.require_amr and not self.require_amr & {str(a) for a in who.get("amr") or ()}:
            return False
        return sub.isdigit() and int(sub) in self.allowed

    # --------------------------------------------------------- requests ----
    def remote(self, scope):
        """Whether a request or socket came in on the tunnel's port."""
        if not self.enabled:
            return False
        server = scope.get("server")
        return bool(server) and server[1] == self.port

    def socket_ok(self, ws):
        """A websocket on the tunnel's port: her own page, vouched for by the gateway."""
        return (ws.headers.get("host", "").lower() == self.hostname
                and ws.headers.get("origin") == self.origin
                and self.vouched(ws.headers))

    async def guard(self, request: Request):
        """What a tunnel request gets instead of the page: a step towards the portal,
        or a refusal. None when the gateway vouches for it and it may pass."""
        origin = request.headers.get("origin")
        if request.headers.get("host", "").lower() != self.hostname or (origin is not None and origin != self.origin):
            return JSONResponse({"error": "forbidden"}, status_code=403, headers=HEADERS)
        path, method = request.url.path, request.method
        signed_in = self.vouched(request.headers, method, path)
        if path == "/login" and method in ("GET", "HEAD"):
            return RedirectResponse("/" if signed_in else PORTAL_LOGIN, status_code=303, headers=HEADERS)
        if path in LOCAL_ONLY_PATHS:
            return JSONResponse({"error": "not found"}, status_code=404, headers=HEADERS)
        if signed_in or (path in PUBLIC_PATHS and method in ("GET", "HEAD")):
            return None
        if method in ("GET", "HEAD") and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse("/login", status_code=303, headers=HEADERS)
        return JSONResponse({"error": "sign in first", "login": "/login"}, status_code=401, headers=HEADERS)
