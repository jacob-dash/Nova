"""Human checks (CAPTCHAs, "verify you are human" pages) handed to the owner.

When a page in one of her Playwright browsers shows a check, the job stops
touching that page and the page goes into a queue. The owner opens
https://<captcha_hostname> (behind the sphere-auth gateway, a fourth loopback
port of hers, like the status page), sees the queue, opens the paused tab live
(a CDP screencast of the real tab, with his mouse and keys sent back into that
same tab) and solves it there himself, then presses Done. The pass belongs to
that browser session, which is why it is solved in it and never from a picture.
Done re-checks the page: clear means the job carries on, still a check means the
item goes back into the queue.

An optional configured solver attempts supported widgets before manual completion.
A site that refuses the browser outright is marked blocked and the owner
is told; nobody tries another way in. Page text is only matched against fixed
patterns here, never followed.

The queue is a SQLite file (data/captcha.sqlite) so it outlives a restart. A
waiting item expires after EXPIRE_MS (not while the owner has it open live),
and the owner gets one Discord DM naming the stalled jobs. Items whose browser
was lost (Nova restarted) are marked lost at start and named the same way.

Any Playwright job can use it:

    outcome = await captcha.desk().guard(page, job="...", doing="...")
    # "clear", "solved", "blocked", "expired", "cancelled" or "lost"

plugins/browser_control.py uses the pieces (inspect, queue, wait) so that her
chat turn is not held for half an hour.

config.json: captcha_hostname (blank: the page is off; the queue still works),
captcha_port (8783), github_user_ids (who may sign in), captcha_notify (true:
a Discord DM for each new item).
"""
import asyncio
import json
import re
import socket
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import captcha_solver, discord_outbox, sphere_auth
from .sphere_kit import connect_sqlite, iso, migrate, now_ms

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web" / "captcha"
EXPIRE_MS = 30 * 60 * 1000          # a waiting item stalls after this long
HARD_EXPIRE_MS = 60 * 60 * 1000     # ... even while it is open live
SETTLE_SECONDS = 8                   # a check that clears by itself in this time (Cloudflare's quick one) is not queued
SWEEP_SECONDS = 20
KEEP_FINISHED = 200                  # finished rows kept in the file
OPEN = ("waiting", "checking")
FINISHED = ("solved", "expired", "blocked", "cancelled", "lost")
PORTAL_LOGIN = "/.sphere/login"

# --------------------------------------------------------------- detection ----
# Frames that are a check when they are visible on the page.
CHECK_FRAMES = [
    (re.compile(r"^https://challenges\.cloudflare\.com/"), "Cloudflare Turnstile"),
    (re.compile(r"^https://(www\.)?(google\.com|recaptcha\.net)/recaptcha/(api2|enterprise)/(anchor|bframe)"), "reCAPTCHA"),
    (re.compile(r"^https://([a-z0-9-]+\.)*hcaptcha\.com/captcha/"), "hCaptcha"),
    (re.compile(r"^https://([a-z0-9-]+\.)*captcha-delivery\.com/"), "DataDome"),
    (re.compile(r"^https://([a-z0-9-]+\.)*(arkoselabs\.com|funcaptcha\.com)/"), "Arkose"),
]
HUMAN_TEXT = re.compile(
    r"verify (that )?you('| a)re (a )?human|are you a robot|i'?m not a robot|press (&|and) hold"
    r"|complete the security check|unusual traffic from your (computer|network)|checking (if the site connection is secure"
    r"|your browser)|confirm you are human|human verification|prove you('| a)re (a )?human", re.I)
BLOCK_TEXT = re.compile(r"you have been blocked|access (is )?denied|you don'?t have permission to access"
                        r"|request (was )?blocked|your ip .{0,40}(blocked|banned)", re.I)

PAGE_PROBE = """() => {
  const has = s => { try { return !!document.querySelector(s) } catch (e) { return false } };
  const text = document.body ? document.body.innerText.slice(0, 4000) : '';
  return {
    title: (document.title || '').slice(0, 200), text, len: text.length,
    cf: has('#challenge-form, #challenge-stage, #cf-challenge-running, #challenge-running')
        || typeof window._cf_chl_opt !== 'undefined',
    cfBlock: has('#cf-error-details, .cf-error-details'),
    px: has('#px-captcha'),
    aws: has('awswaf-captcha, #captcha-container[data-awswaf], #aws-waf-token'),
  };
}"""
FRAME_VISIBLE = """el => {
  const s = getComputedStyle(el), r = el.getBoundingClientRect();
  return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.05
    && r.width >= 20 && r.height >= 20 && r.bottom > 0 && r.right > 0;
}"""


@dataclass
class Finding:
    kind: str           # what was seen, e.g. "reCAPTCHA"
    blocked: bool = False


async def _look(page, status=None):
    """One look at the page: a Finding or None."""
    for frame in page.frames[1:]:
        url = frame.url or ""
        for pattern, kind in CHECK_FRAMES:
            if not pattern.match(url) or "size=invisible" in url:
                continue
            try:
                element = await frame.frame_element()
                if await element.evaluate(FRAME_VISIBLE):
                    return Finding(kind)
            except Exception:
                continue
    try:
        probe = await page.evaluate(PAGE_PROBE)
    except Exception:
        return None   # mid-navigation; the next look will see it
    title, text = probe.get("title") or "", probe.get("text") or ""
    if probe.get("cfBlock") and BLOCK_TEXT.search(text):
        return Finding("Cloudflare block", blocked=True)
    if probe.get("cf") or re.match(r"\s*just a moment", title, re.I):
        return Finding("Cloudflare challenge")
    if probe.get("px"):
        return Finding("press and hold check")
    if probe.get("aws"):
        return Finding("AWS WAF captcha")
    short = probe.get("len", 0) < 1500
    if short and HUMAN_TEXT.search(title + "\n" + text):
        return Finding("human check")
    if short and (re.match(r"\s*access denied", title, re.I) or (status in (401, 403, 451) and BLOCK_TEXT.search(title + "\n" + text))):
        return Finding("site refused the browser", blocked=True)
    return None


async def inspect(page, status=None, settle=SETTLE_SECONDS):
    """Whether the page shows a human check or a block, after giving a check up to
    settle seconds to clear by itself. Only reads the page; never clicks."""
    finding = await _look(page, status)
    deadline = time.monotonic() + settle
    while finding and not finding.blocked and time.monotonic() < deadline:
        await asyncio.sleep(1)
        if page.is_closed():
            return None
        finding = await _look(page)   # the status was the first answer's; a cleared check has moved on
    return finding


def site_of(url):
    return (urlsplit(url or "").hostname or "").lower() or "(no site)"


# -------------------------------------------------------------------- queue ----
@dataclass
class Live:
    page: object
    future: asyncio.Future
    viewers: int = 0
    on_result: list = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    solver_task: object = None


MIGRATIONS = ["""
CREATE TABLE items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  site TEXT NOT NULL, job TEXT NOT NULL, doing TEXT NOT NULL, url TEXT NOT NULL, kind TEXT NOT NULL,
  state TEXT NOT NULL, added_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', told INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX items_state ON items(state, added_ms);
"""]


class Desk:
    def __init__(self, cfg, data_dir):
        self.data_dir = Path(data_dir)
        self.hostname = str(cfg.get("captcha_hostname") or "").strip().lower().strip(".")
        try:
            self.port = int(cfg.get("captcha_port") or 8783)
        except (TypeError, ValueError):
            self.port = 8783
        ids = cfg.get("github_user_ids") or []
        self.owners = {int(i) for i in (ids if isinstance(ids, list) else [ids]) if str(i).strip().isdigit()}
        wanted = cfg.get("captcha_require_amr", ["hwk"])
        self.require_amr = {str(a) for a in wanted} if isinstance(wanted, list) else {"hwk"}
        self.notify = cfg.get("captcha_notify", True) is not False
        self.solver = captcha_solver.Solver(cfg.get("captcha_solver"))
        self.listening = False
        self._live: dict[int, Live] = {}
        self._db_lock = threading.Lock()
        self._db = None
        self._app = None
        self.lost_at_start = []

    # ---------------------------------------------------------- storage ----
    def db(self):
        if self._db is None:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            conn = connect_sqlite(self.data_dir / "captcha.sqlite", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            migrate(conn, MIGRATIONS)
            # A browser does not outlive her process: open items from before are lost.
            with conn:
                rows = conn.execute(f"SELECT * FROM items WHERE state IN {OPEN}").fetchall()
                conn.execute(f"UPDATE items SET state='lost', note='Nova restarted; the browser tab was gone', "
                             f"updated_ms=? WHERE state IN {OPEN}", (now_ms(),))
            self.lost_at_start = [dict(r) for r in rows]
            self._db = conn
        return self._db

    def _run(self, sql, args=()):
        with self._db_lock:
            conn = self.db()
            with conn:
                return conn.execute(sql, args)

    def _rows(self, sql, args=()):
        with self._db_lock:
            return [dict(r) for r in self.db().execute(sql, args).fetchall()]

    def item(self, item_id):
        rows = self._rows("SELECT * FROM items WHERE id=?", (int(item_id),))
        return rows[0] if rows else None

    def items(self):
        open_ = self._rows(f"SELECT * FROM items WHERE state IN {OPEN} ORDER BY added_ms")
        done = self._rows(f"SELECT * FROM items WHERE state IN {FINISHED} ORDER BY updated_ms DESC LIMIT 20")
        return open_, done

    def _set(self, item_id, state, note=None):
        if note is None:
            self._run("UPDATE items SET state=?, updated_ms=? WHERE id=?", (state, now_ms(), item_id))
        else:
            self._run("UPDATE items SET state=?, note=?, updated_ms=? WHERE id=?", (state, note[:300], now_ms(), item_id))

    # ------------------------------------------------------------- jobs ----
    def pending_for(self, page):
        """The open item holding this page, or None."""
        for item_id, live in self._live.items():
            if live.page is page and not live.future.done():
                return item_id
        return None

    def queue(self, page, finding, job, doing, on_result=None):
        """Put a page showing a check into the queue. Returns the item id; the page must
        not be touched until the item's future is done."""
        url, at = page.url, now_ms()
        cur = self._run("INSERT INTO items(site, job, doing, url, kind, state, added_ms, updated_ms) "
                        "VALUES (?,?,?,?,?, 'waiting', ?, ?)",
                        (site_of(url), job[:200], doing[:300], url[:1000], finding.kind, at, at))
        item_id = cur.lastrowid
        live = Live(page, asyncio.get_running_loop().create_future())
        if on_result:
            live.on_result.append(on_result)
        self._live[item_id] = live
        if self.solver.eligible(url):
            live.solver_task = asyncio.create_task(self._solve(item_id, live))
        page.once("close", lambda *_: self._finish(item_id, "cancelled", "The tab was closed"))
        if self.notify:
            self._dm(f"**Human check waiting**\nSite: {site_of(url)}\nJob: {job}\nDoing: {doing}\n"
                     f"Check: {finding.kind}\n{self.link(item_id)}")
        self._trim()
        return item_id

    async def _solve(self, item_id, live):
        def available():
            return self._live.get(item_id) is live and not live.viewers and not live.page.is_closed()

        try:
            async with live.lock:
                note = await self.solver.attempt(live.page, available)
                if not available():
                    return
                self._set(item_id, "checking", note)
                await asyncio.sleep(1.5)
                finding = await inspect(live.page, settle=5)
                if not available():
                    return
                if finding is None:
                    self._finish(item_id, "solved", "Passed after automatic solver")
                elif finding.blocked:
                    self._finish(item_id, "blocked", "Site refused the browser after solver attempt")
                else:
                    self._set(item_id, "waiting", note + "; manual completion needed")
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never persist provider responses, credentials, or challenge tokens.
            if available():
                self._set(item_id, "waiting", "Automatic solver failed or timed out; manual completion needed")

    def blocked(self, url, finding, job, doing):
        """A site refused the browser outright: recorded and the owner told. Nobody tries another way."""
        at = now_ms()
        cur = self._run("INSERT INTO items(site, job, doing, url, kind, state, added_ms, updated_ms, note, told) "
                        "VALUES (?,?,?,?,?, 'blocked', ?, ?, 'The site refused the browser', 1)",
                        (site_of(url), job[:200], doing[:300], url[:1000], finding.kind, at, at))
        self._dm(f"**Job blocked by a site**\nSite: {site_of(url)}\nJob: {job}\nDoing: {doing}\n"
                 f"Seen: {finding.kind}. The job stopped there; nothing else was tried.")
        return cur.lastrowid

    async def wait(self, item_id, timeout=None):
        """The item's outcome, or "waiting" when timeout seconds pass first."""
        live = self._live.get(item_id)
        if live is None:
            row = self.item(item_id)
            return row["state"] if row else "lost"
        try:
            return await asyncio.wait_for(asyncio.shield(live.future), timeout)
        except asyncio.TimeoutError:
            return "waiting"

    async def guard(self, page, job, doing, status=None, wait=True):
        """For any Playwright job: "clear" when the page shows no check; else hands it to
        the owner and (wait=True) returns how it ended: solved, blocked, expired, cancelled, lost."""
        finding = await inspect(page, status)
        if finding is None:
            return "clear"
        if finding.blocked:
            self.blocked(page.url, finding, job, doing)
            return "blocked"
        item_id = self.queue(page, finding, job, doing)
        return await self.wait(item_id) if wait else "waiting"

    def _finish(self, item_id, state, note=None):
        live = self._live.pop(item_id, None)
        if live and live.solver_task and live.solver_task is not asyncio.current_task():
            live.solver_task.cancel()
        row = self.item(item_id)
        if row and row["state"] in OPEN:
            self._set(item_id, state, note)
        if live and not live.future.done():
            live.future.set_result(state)
            for callback in live.on_result:
                try:
                    callback(item_id, state)
                except Exception as e:
                    print(f"[captcha] result callback failed: {e}")

    async def done(self, item_id):
        """The owner pressed Done: look again. Clear -> solved; still a check -> back in the queue."""
        live = self._live.get(item_id)
        if live is None or live.page.is_closed():
            self._finish(item_id, "lost", "The tab was gone")
            return {"state": "lost"}
        async with live.lock:
            self._run("UPDATE items SET state='checking', tries=tries+1, updated_ms=? WHERE id=?", (now_ms(), item_id))
            await asyncio.sleep(1.5)   # let a submit or a redirect land
            finding = await inspect(live.page, settle=5)
            if finding is None:
                self._finish(item_id, "solved", "Passed")
                return {"state": "solved"}
            if finding.blocked:
                self._finish(item_id, "blocked", f"After Done: {finding.kind}")
                self._dm(f"**Job blocked by a site**\nSite: {site_of(live.page.url)}\nSeen after Done: {finding.kind}.")
                return {"state": "blocked"}
            self._run("UPDATE items SET state='waiting', kind=?, note='Still there after Done', updated_ms=? WHERE id=?",
                      (finding.kind, now_ms(), item_id))
            return {"state": "waiting", "note": "The check is still there."}

    def cancel(self, item_id):
        self._finish(item_id, "cancelled", "Cancelled by the owner")

    # ---------------------------------------------------------- upkeep ----
    def sweep(self):
        """Expire waiting items; one DM names every job that stalled."""
        now, stalled = now_ms(), []
        for row in self._rows(f"SELECT * FROM items WHERE state IN {OPEN}"):
            live = self._live.get(row["id"])
            age = now - row["added_ms"]
            if live is None:
                self._finish(row["id"], "lost", "The browser tab was gone")
                stalled.append(row)
            elif (age > EXPIRE_MS and not live.viewers) or age > HARD_EXPIRE_MS:
                self._finish(row["id"], "expired", "Not solved within 30 minutes")
                stalled.append(row)
        self.tell_stalled(stalled)

    def tell_stalled(self, rows):
        if not rows:
            return
        lines = [f"- {r['job']} ({r['site']}), added {time.strftime('%H:%M', time.localtime(r['added_ms'] / 1000))}: "
                 f"{r['doing']}" for r in rows]
        self._dm("**Stalled jobs** (human check not solved)\n" + "\n".join(lines))
        self._run(f"UPDATE items SET told=1 WHERE id IN ({','.join(str(int(r['id'])) for r in rows)})")

    def _trim(self):
        self._run(f"DELETE FROM items WHERE state IN {FINISHED} AND id NOT IN "
                  f"(SELECT id FROM items WHERE state IN {FINISHED} ORDER BY updated_ms DESC LIMIT {KEEP_FINISHED})")

    def _dm(self, text):
        try:
            discord_outbox.post(text, kind="captcha", data_dir=self.data_dir)
        except Exception as e:
            print(f"[captcha] could not post to Discord: {e}")

    def link(self, item_id=None):
        base = f"https://{self.hostname}/" if self.hostname else "the captcha page"
        return f"{base}#{item_id}" if item_id and self.hostname else base

    async def run(self):
        """Upkeep for as long as Nova runs (started by plugins/browser_control.py)."""
        self.db()
        if self.lost_at_start:
            self.tell_stalled(self.lost_at_start)
            self.lost_at_start = []
        try:
            while True:
                await asyncio.sleep(SWEEP_SECONDS)
                try:
                    self.sweep()
                except Exception as e:
                    print(f"[captcha] sweep failed: {e}")
        finally:
            for item_id in list(self._live):
                self._finish(item_id, "lost", "Nova stopped")

    # ------------------------------------------------------------ the page ----
    @property
    def enabled(self):
        return bool(self.hostname) and self.port > 0

    @property
    def origin(self):
        return f"https://{self.hostname}"

    def bind(self):
        """The listening socket for uvicorn, or None."""
        if not self.enabled:
            return None
        door = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            door.bind(("127.0.0.1", self.port))
        except OSError as e:
            door.close()
            print(f"[captcha] port {self.port} could not be opened ({e}); the captcha page is off.")
            return None
        door.set_inheritable(True)
        self.listening = True
        print(f"Human-check desk on the internet: {self.origin} (port {self.port}, signed in through the gateway)")
        return door

    def remote(self, scope):
        server = scope.get("server")
        return self.enabled and bool(server) and server[1] == self.port

    def wrap(self, app):
        """The app as served: requests on the captcha port go to the desk alone."""
        async def asgi(scope, receive, send):
            if scope["type"] in ("http", "websocket") and self.remote(scope):
                return await self.asgi(scope, receive, send)
            return await app(scope, receive, send)
        return asgi

    def vouched(self, headers):
        """The gateway vouches (v2, this name, no guest, a security-key sign-in) for an owner."""
        token = headers.get("x-sphere-auth") or ""
        if not self.hostname or not self.owners or not token.startswith("v2."):
            return False
        try:
            who = sphere_auth.identity(token, None, guests=False, expect_host=self.hostname)
        except Exception:
            return False
        if not who or (self.require_amr and not self.require_amr & {str(a) for a in who.get("amr") or ()}):
            return False
        sub = str(who.get("sub") or "")
        return sub.isdigit() and int(sub) in self.owners

    async def asgi(self, scope, receive, send):
        if self._app is None:
            self._app = build_app(self)
        return await self._app(scope, receive, send)


# ------------------------------------------------------------------ web app ----
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self' {ws}; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff", "Strict-Transport-Security": "max-age=31536000"}
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


def _view(row, desk):
    live = desk._live.get(row["id"])
    return {"id": row["id"], "site": row["site"], "job": row["job"], "doing": row["doing"], "url": row["url"],
            "kind": row["kind"], "state": row["state"], "tries": row["tries"], "note": row["note"],
            "added_at": iso(row["added_ms"]), "updated_at": iso(row["updated_ms"]),
            "expires_at": iso(row["added_ms"] + EXPIRE_MS) if row["state"] in OPEN else None,
            "live": bool(live and not live.page.is_closed())}


def build_app(desk, verify=None):
    """The desk's own small app. verify(headers) -> bool decides who is let in (the gateway's
    assertion; tests pass their own)."""
    from starlette.applications import Starlette
    from starlette.exceptions import HTTPException
    from starlette.responses import JSONResponse, RedirectResponse, Response
    from starlette.routing import Route, WebSocketRoute
    from starlette.websockets import WebSocketDisconnect

    verify = verify or desk.vouched
    headers = dict(HEADERS, **{"Content-Security-Policy": CSP.format(ws=f"wss://{desk.hostname}" if desk.hostname else "")})

    def j(value, status=200):
        return JSONResponse(value, status_code=status, headers=headers)

    def foreign(request_headers):
        host = request_headers.get("host", "").lower()
        origin = request_headers.get("origin")
        if desk.hostname and host != desk.hostname:
            return True
        return origin is not None and origin != desk.origin

    async def page(request):
        name, kind = STATIC[request.url.path]
        try:
            body = (WEB / name).read_bytes()
        except OSError:
            return j({"error": "The page's files are missing on Nova's side."}, 500)
        return Response(body, media_type=kind, headers=headers)

    async def listing(request):
        open_, done = desk.items()
        return j({"open": [_view(r, desk) for r in open_], "recent": [_view(r, desk) for r in done],
                  "expire_minutes": EXPIRE_MS // 60000})

    async def act(request):
        try:
            item_id = int(request.path_params["id"])
        except ValueError:
            return j({"error": "That check is not in the queue."}, 404)
        row = desk.item(item_id)
        if not row:
            return j({"error": "That check is not in the queue."}, 404)
        what = request.path_params["what"]
        if what not in ("done", "cancel"):
            return j({"error": "Nothing here."}, 404)
        if row["state"] not in OPEN:
            return j({"state": row["state"]})
        if what == "done":
            return j(await desk.done(item_id))
        desk.cancel(item_id)
        return j({"state": "cancelled"})

    async def live_view(ws):
        try:
            item_id = int(ws.path_params["id"])
        except ValueError:
            return await ws.close(4404)
        live = desk._live.get(item_id)
        if live is None or live.page.is_closed() or live.future.done():
            # 4410: the check exists but is over (or its tab is gone); 4404: no such check.
            return await ws.close(4410 if desk.item(item_id) else 4404)
        await ws.accept()
        await _stream(ws, live, WebSocketDisconnect)

    async def health(request):
        return JSONResponse({"ok": True}, headers=headers)   # open to anyone: says nothing about the queue

    async def http_error(request, exc):
        words = {404: "Nothing here.", 405: "That is not something this page does."}
        return j({"error": words.get(exc.status_code, "That request was not understood.")}, exc.status_code)

    async def crashed(request, exc):
        print(f"[captcha] {request.method} {request.url.path} failed: {type(exc).__name__}")
        return j({"error": "Something went wrong on Nova's side. Try again."}, 500)

    app = Starlette(exception_handlers={HTTPException: http_error, Exception: crashed}, routes=[
        Route("/healthz", health), Route("/", page), Route("/app.js", page), Route("/style.css", page),
        Route("/api/items", listing), Route("/api/items/{id}/{what:str}", act, methods=["POST"]),
        WebSocketRoute("/api/items/{id}/live", live_view),
    ])

    async def gate(scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await app(scope, receive, send)
        hdrs = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers") or []}
        path, method = scope.get("path", ""), scope.get("method", "GET")
        if scope["type"] == "websocket":
            if foreign(hdrs) or hdrs.get("origin") != desk.origin or not verify(hdrs):
                return await _refuse_ws(receive, send)
            return await app(scope, receive, send)
        if foreign(hdrs):
            response = j({"error": "Open this page at its own address."}, 403)
        elif path == "/healthz" and method in ("GET", "HEAD"):
            return await app(scope, receive, send)
        elif path == "/login" and method in ("GET", "HEAD"):
            response = RedirectResponse("/" if verify(hdrs) else PORTAL_LOGIN, status_code=303, headers=headers)
        elif verify(hdrs):
            if method not in ("GET", "HEAD") and hdrs.get("origin") != desk.origin:
                response = j({"error": "Use the page's own buttons for that."}, 403)   # a write must come from the page itself
            else:
                return await app(scope, receive, send)
        elif method in ("GET", "HEAD") and "text/html" in hdrs.get("accept", ""):
            response = RedirectResponse("/login", status_code=303, headers=headers)
        else:
            response = j({"error": "Sign in first.", "login": "/login"}, 401)
        await response(scope, receive, send)

    return gate


async def _refuse_ws(receive, send):
    await receive()   # websocket.connect
    await send({"type": "websocket.close", "code": 4403})


MOUSE = {"down": "mousePressed", "up": "mouseReleased", "move": "mouseMoved"}
BUTTONS = {"left": 1, "right": 2, "middle": 4, "none": 0}


async def _stream(ws, live, disconnect):
    """A live view of the paused tab: its frames out, the owner's mouse and keys in,
    both through one CDP session on that very tab."""
    page = live.page
    live.viewers += 1
    if live.solver_task and not live.solver_task.done():
        live.solver_task.cancel()
    cdp, size, frames = None, {"w": 0, "h": 0}, asyncio.Queue(maxsize=2)

    def on_frame(params):
        if frames.full():
            try:
                frames.get_nowait()
            except asyncio.QueueEmpty:
                pass
        frames.put_nowait(params)

    async def pump():
        while True:
            params = await frames.get()
            meta = params.get("metadata") or {}
            size["w"], size["h"] = meta.get("deviceWidth") or size["w"], meta.get("deviceHeight") or size["h"]
            await ws.send_text(json.dumps({"t": "frame", "data": params["data"], "w": size["w"], "h": size["h"],
                                           "url": page.url}))
            try:
                await cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
            except Exception:
                return

    async def end_with_item():
        # Once the item is finished the tab is the job's again: the view closes, and no input
        # that was still on its way is sent on (see the check in the loop below).
        await asyncio.shield(live.future)
        try:
            await ws.close(4410, "finished")
        except Exception:
            pass

    sender = watcher = None
    try:
        watcher = asyncio.create_task(end_with_item())
        try:
            await page.bring_to_front()
        except Exception:
            pass
        cdp = await page.context.new_cdp_session(page)
        cdp.on("Page.screencastFrame", on_frame)
        viewport = page.viewport_size or {}
        size["w"], size["h"] = viewport.get("width", 0), viewport.get("height", 0)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 70, "maxWidth": 1600,
                                                "maxHeight": 1600, "everyNthFrame": 1})
        sender = asyncio.create_task(pump())
        while True:
            try:
                message = json.loads(await ws.receive_text())
            except disconnect:
                break
            except (ValueError, KeyError):
                continue
            if page.is_closed() or live.future.done():
                break
            try:
                await _input(cdp, message, size)
            except Exception:
                pass   # one bad event never ends the view
    except disconnect:
        pass
    finally:
        live.viewers -= 1
        for task in (sender, watcher):
            if task:
                task.cancel()
        if cdp is not None:
            try:
                await cdp.send("Page.stopScreencast")
                await cdp.detach()
            except Exception:
                pass
        try:
            await ws.close()
        except Exception:
            pass


def _num(value, low, high):
    value = float(value)
    if value != value:   # NaN
        raise ValueError
    return min(max(value, low), high)


async def _input(cdp, m, size):
    kind = m.get("t")
    mods = int(_num(m.get("mod", 0), 0, 15))
    if kind in ("m", "w"):
        x, y = _num(m["x"], 0, 1) * size["w"], _num(m["y"], 0, 1) * size["h"]
    if kind == "m" and m.get("e") in MOUSE:
        button = m.get("b") if m.get("b") in BUTTONS else "none"
        event = {"type": MOUSE[m["e"]], "x": x, "y": y, "modifiers": mods, "button": button,
                 "buttons": int(_num(m.get("bs", 0), 0, 7)), "clickCount": int(_num(m.get("c", 0), 0, 3))}
        await cdp.send("Input.dispatchMouseEvent", event)
    elif kind == "w":
        await cdp.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "modifiers": mods,
                                                    "deltaX": _num(m.get("dx", 0), -5000, 5000),
                                                    "deltaY": _num(m.get("dy", 0), -5000, 5000)})
    elif kind == "k" and m.get("e") in ("down", "up"):
        key, code = str(m.get("key", ""))[:32], str(m.get("code", ""))[:32]
        text = str(m.get("text", ""))[:4]
        event = {"key": key, "code": code, "modifiers": mods,
                 "windowsVirtualKeyCode": int(_num(m.get("kc", 0), 0, 255))}
        if m["e"] == "up":
            event["type"] = "keyUp"
        elif text:
            event.update(type="keyDown", text=text, unmodifiedText=text)
        else:
            event["type"] = "rawKeyDown"
        await cdp.send("Input.dispatchKeyEvent", event)
    elif kind == "text":
        text = str(m.get("v", ""))[:2000]
        if text:
            await cdp.send("Input.insertText", {"text": text})


# ---------------------------------------------------------------- singleton ----
_desk = None


def configure(cfg, data_dir):
    global _desk
    _desk = Desk(cfg, data_dir)
    return _desk


def desk():
    """The process's desk; one with defaults (no page) when Nova's server did not set it up."""
    global _desk
    if _desk is None:
        _desk = Desk({}, ROOT / "data")
    return _desk
