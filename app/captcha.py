"""Human checks (CAPTCHAs, "verify you are human" pages) handed to the owner.

When a page in one of her Playwright browsers shows a check, the job stops
touching that page and the page goes into a queue. The owner opens
https://<captcha_hostname> (behind the sphere-auth gateway, a fourth loopback
port of hers, like the status page), sees the queue, opens the paused tab live
(a CDP screencast of the real tab, with his mouse and keys sent back into that
same tab) and solves it there himself, then presses Done. The pass belongs to
that browser session, which is why it is solved in it and never from a picture.
Done re-checks the page: clear means the job carries on, still a check means the
item goes back into the queue. While the tab is open live the desk also looks by
itself and runs the same re-check once the check is gone, so Done is often not
needed.

On a phone a swipe scrolls the tab, a pinch zooms the picture (only there: the
tab is never told), a tap clicks, and a finger held still, or any finger while
"Drag" is on, holds the mouse button for sliders and press-and-hold. The tab
gets mouse events whatever the owner uses, and positions as a part of the
picture, so the site learns nothing about the screen it is solved on.

Checks are only ever solved by the owner: there is no solver service, and a
captcha_solver key in config.json is ignored. A site that refuses the browser
outright is marked blocked and the owner is told; nobody tries another way in.
Page text is only matched against fixed patterns here, never followed.

The queue is a SQLite file (data/captcha.sqlite) so it outlives a restart. A
waiting item expires after EXPIRE_MS (not while the owner has it open live;
"Later" puts it off, up to LATER_CAP_MS), and the owner gets one Discord DM
naming the stalled jobs. Items whose browser was lost (Nova restarted) are
marked lost at start and named the same way. New items are told on Discord at
once, the ones that follow within GATHER_SECONDS in one message. A site that
showed several checks lately, or refused the browser, is left alone for a while
(cooldown); a job that ended can be run again from the page (retry_with).

Any Playwright job can use it:

    outcome = await captcha.desk().guard(page, job="...", doing="...")
    # "clear", "solved", "blocked", "expired", "cancelled" or "lost"

plugins/browser_control.py uses the pieces (inspect, queue, wait) so that her
chat turn is not held for half an hour.

config.json: captcha_hostname (blank: the page is off; the queue still works),
captcha_port (8783), github_user_ids (who may sign in), captcha_notify (true:
Discord DMs for new items), captcha_cooldown ({"checks": 3, "minutes": 60};
checks 0 turns it off).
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
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import discord_outbox, sphere_auth
from .sphere_kit import connect_sqlite, iso, migrate, now_ms

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web" / "captcha"
EXPIRE_MS = 30 * 60 * 1000          # a waiting item stalls after this long
HARD_EXPIRE_MS = 60 * 60 * 1000     # ... even while it is open live (both plus any "Later")
LATER_MS = 30 * 60 * 1000           # one "Later"
LATER_CAP_MS = 3 * 60 * 60 * 1000   # no item waits longer than this after it was added
SETTLE_SECONDS = 8                   # a check that clears by itself in this time (Cloudflare's quick one) is not queued
AUTO_SECONDS = 3                     # the live view looks for a cleared check this often
GATHER_SECONDS = 60                  # new items within this of the last DM wait for one message
TICK_SECONDS = 5
SWEEP_SECONDS = 20
COOL_CHECKS, COOL_MINUTES = 3, 60    # this many checks from one site within this long: leave it alone
KEEP_FINISHED = 1000                 # finished rows kept in the file (the per-site figures read them)
OPEN = ("waiting", "checking")
FINISHED = ("solved", "expired", "blocked", "cancelled", "lost")
RETRYABLE = ("expired", "lost", "cancelled")
PORTAL_LOGIN = "/.sphere/login"
# api.spherein.space (board card "API: captcha desk"): what the gateway may ask for a key's owner
# (amr "api"; "write" too for the POST). Queue counts, the per-site figures and skipping one open
# check; never the page, the live view, done/later/retry/cancel, nor a check's address, job or doing.
# Checked with sphere_auth.amr_allows; an "api" assertion counts for nothing else, whatever
# captcha_require_amr says.
API_ROUTES = ("/api/stats", "/api/items", "POST /api/items/*/skip")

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
# A block that says so in words even when the page answered 200 (reddit's "network security" page).
NAMED_BLOCK = re.compile(r"you('ve| have) been blocked by (network security|the site|our security)", re.I)

PAGE_PROBE = """() => {
  const has = s => { try { return !!document.querySelector(s) } catch (e) { return false } };
  const text = document.body ? document.body.innerText.slice(0, 4000) : '';
  return {
    title: (document.title || '').slice(0, 200), text, len: text.length,
    // _cf_chl_opt stays on a page that passed the check in place, so alone it counts only on a short page
    cf: has('#challenge-form, #challenge-stage, #cf-challenge-running, #challenge-running')
        || (typeof window._cf_chl_opt !== 'undefined' && text.length < 1500),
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
    if short and (re.match(r"\s*access denied", title, re.I) or NAMED_BLOCK.search(text)
                  or (status in (401, 403, 451) and BLOCK_TEXT.search(title + "\n" + text))):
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
    owner: bool = False        # the owner opened it live or acted on it from the page
    auto_task: object = None   # the live view's look for a cleared check (see _watch_clear)


MIGRATIONS = ["""
CREATE TABLE items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  site TEXT NOT NULL, job TEXT NOT NULL, doing TEXT NOT NULL, url TEXT NOT NULL, kind TEXT NOT NULL,
  state TEXT NOT NULL, added_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', told INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX items_state ON items(state, added_ms);
""", """
ALTER TABLE items ADD COLUMN later_ms INTEGER NOT NULL DEFAULT 0;
ALTER TABLE items ADD COLUMN retry TEXT NOT NULL DEFAULT '';
CREATE INDEX items_site ON items(site, added_ms);
"""]


def deadline(row):
    """When a waiting item expires: EXPIRE_MS after it was added, plus every "Later"."""
    return row["added_ms"] + EXPIRE_MS + (row.get("later_ms") or 0)


def retry_url(url):
    """The address to open again for a retry: the page's own address without the challenge's
    one-time query fields (Cloudflare's __cf_chl_*), which would only lead back to the check."""
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith("__cf_chl")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))[:1000]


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
        if cfg.get("captcha_solver"):
            print("[captcha] captcha_solver in config.json is ignored: checks are only ever solved by the owner.")
        cool = cfg.get("captcha_cooldown") if isinstance(cfg.get("captcha_cooldown"), dict) else {}
        try:
            self.cool_checks = max(0, int(cool.get("checks", COOL_CHECKS)))
            self.cool_ms = max(1, int(cool.get("minutes", COOL_MINUTES))) * 60000
        except (TypeError, ValueError):
            self.cool_checks, self.cool_ms = COOL_CHECKS, COOL_MINUTES * 60000
        self.retry_with = None      # async callable(row) -> dict, set by whoever can run a job again
        self.listening = False
        self._live: dict[int, Live] = {}
        self._db_lock = threading.Lock()
        self._db = None
        self._app = None
        self.lost_at_start = []
        # Discord: the first new item is told at once, the ones that follow within GATHER_SECONDS in one message.
        self._last_dm = float("-inf")
        self._gathered: list[int] = []
        self._announced: set[int] = set()   # told items still open
        self._quiet: list[tuple] = []       # told items that ended without the owner: (site, state)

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

    def queue(self, page, finding, job, doing, on_result=None, retry=None):
        """Put a page showing a check into the queue. Returns the item id; the page must
        not be touched until the item's future is done. retry: the address to open again if
        the owner asks for the job to be run again after it ended (needs retry_with)."""
        url, at = page.url, now_ms()
        again = json.dumps({"url": retry_url(retry)}) if retry and retry_url(retry) else ""
        cur = self._run("INSERT INTO items(site, job, doing, url, kind, state, added_ms, updated_ms, retry) "
                        "VALUES (?,?,?,?,?, 'waiting', ?, ?, ?)",
                        (site_of(url), job[:200], doing[:300], url[:1000], finding.kind, at, at, again))
        item_id = cur.lastrowid
        live = Live(page, asyncio.get_running_loop().create_future())
        if on_result:
            live.on_result.append(on_result)
        self._live[item_id] = live
        page.once("close", lambda *_: self._finish(item_id, "cancelled", "The tab was closed"))
        if self.notify:
            self._announced.add(item_id)
            if time.monotonic() - self._last_dm >= GATHER_SECONDS:
                self._last_dm = time.monotonic()
                self._dm(f"**Human check waiting**\nSite: {site_of(url)}\nJob: {job}\nDoing: {doing}\n"
                         f"Check: {finding.kind}\n{self.link(item_id)}")
            else:
                self._gathered.append(item_id)
        self._trim()
        return item_id

    def flush_dms(self, force=False):
        """The checks gathered since the last DM, in one message; then, once every told check has
        ended and some ended without the owner (a closed tab), one short "cleared" message."""
        if self._gathered and (force or time.monotonic() - self._last_dm >= GATHER_SECONDS):
            rows = [r for r in (self.item(i) for i in self._gathered) if r and r["state"] in OPEN]
            self._gathered = []
            if len(rows) == 1:
                r = rows[0]
                self._last_dm = time.monotonic()
                self._dm(f"**Human check waiting**\nSite: {r['site']}\nJob: {r['job']}\nDoing: {r['doing']}\n"
                         f"Check: {r['kind']}\n{self.link(r['id'])}")
            elif rows:
                self._last_dm = time.monotonic()
                lines = [f"- {r['site']}: {r['kind']} ({r['job']})" for r in rows]
                self._dm(f"**{len(rows)} more human checks waiting**\n" + "\n".join(lines) + f"\n{self.link()}")
        if self._quiet and not self._announced:
            lines = [f"- {site}: {state}" for site, state in self._quiet]
            self._quiet = []
            self._dm("**Human checks cleared**, nothing is waiting now.\n" + "\n".join(lines))

    def blocked(self, url, finding, job, doing):
        """A site refused the browser outright: recorded and the owner told. Nobody tries another way."""
        at = now_ms()
        cur = self._run("INSERT INTO items(site, job, doing, url, kind, state, added_ms, updated_ms, note, told) "
                        "VALUES (?,?,?,?,?, 'blocked', ?, ?, 'The site refused the browser', 1)",
                        (site_of(url), job[:200], doing[:300], url[:1000], finding.kind, at, at))
        self._dm(f"**Job blocked by a site**\nSite: {site_of(url)}\nJob: {job}\nDoing: {doing}\n"
                 f"Seen: {finding.kind}. The job stopped there; nothing else was tried.")
        return cur.lastrowid

    def cooldown(self, url, now=None):
        """Whether jobs should leave this site alone for now: it refused the browser, or showed
        cool_checks checks, within the last cool_ms. None, or {"site", "until_ms", "reason", "blocked"}."""
        site = site_of(url)
        if site == "(no site)" or not self.cool_checks:
            return None
        now = now or now_ms()
        rows = self._rows("SELECT state, added_ms FROM items WHERE site=? AND added_ms>? ORDER BY added_ms",
                          (site, now - self.cool_ms))
        refused = [r for r in rows if r["state"] == "blocked"]
        if refused:
            return {"site": site, "until_ms": refused[-1]["added_ms"] + self.cool_ms, "blocked": True,
                    "reason": "refused the browser"}
        if len(rows) >= self.cool_checks:
            return {"site": site, "until_ms": rows[len(rows) - self.cool_checks]["added_ms"] + self.cool_ms,
                    "blocked": False, "reason": f"showed {len(rows)} human checks in the last "
                                                f"{self.cool_ms // 60000} minutes"}
        return None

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
        the owner and (wait=True) returns how it ended: solved, blocked, expired, cancelled, lost.
        Before opening a site, ask cooldown(url) and leave the site alone while it answers."""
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
        if live and live.auto_task and live.auto_task is not asyncio.current_task():
            live.auto_task.cancel()
        row = self.item(item_id)
        if row and row["state"] in OPEN:
            self._set(item_id, state, note)
            if item_id in self._announced:
                self._announced.discard(item_id)
                # Expired and lost ones get the "Stalled jobs" DM; the rest the owner saw end himself.
                if not (live and live.owner) and state not in ("expired", "lost"):
                    self._quiet.append((row["site"], state))
        if live and not live.future.done():
            live.future.set_result(state)
            for callback in live.on_result:
                try:
                    callback(item_id, state)
                except Exception as e:
                    print(f"[captcha] result callback failed: {e}")

    async def done(self, item_id, auto=False):
        """Look again (the owner pressed Done, or auto: the live view saw the check gone).
        Clear -> solved; still a check -> back in the queue."""
        live = self._live.get(item_id)
        if live is None or live.page.is_closed():
            self._finish(item_id, "lost", "The tab was gone")
            return {"state": "lost"}
        live.owner = True
        async with live.lock:
            if live.future.done():
                return {"state": (self.item(item_id) or {}).get("state", "lost")}
            if auto:
                self._run("UPDATE items SET state='checking', updated_ms=? WHERE id=?", (now_ms(), item_id))
            else:
                self._run("UPDATE items SET state='checking', tries=tries+1, updated_ms=? WHERE id=?",
                          (now_ms(), item_id))
            await asyncio.sleep(1.5)   # let a submit or a redirect land
            finding = await inspect(live.page, settle=5)
            if live.future.done():
                return {"state": (self.item(item_id) or {}).get("state", "lost")}
            if finding is None:
                self._finish(item_id, "solved", "Passed (seen clear in the live view)" if auto else "Passed")
                return {"state": "solved"}
            if finding.blocked:
                self._finish(item_id, "blocked", f"After Done: {finding.kind}")
                self._dm(f"**Job blocked by a site**\nSite: {site_of(live.page.url)}\nSeen after Done: {finding.kind}.")
                return {"state": "blocked"}
            if auto:
                self._run("UPDATE items SET state='waiting', kind=?, updated_ms=? WHERE id=?",
                          (finding.kind, now_ms(), item_id))
            else:
                self._run("UPDATE items SET state='waiting', kind=?, note='Still there after Done', updated_ms=? "
                          "WHERE id=?", (finding.kind, now_ms(), item_id))
            return {"state": "waiting", "note": "The check is still there."}

    async def _watch_clear(self, item_id, live):
        """While the tab is open live: look every AUTO_SECONDS, and once the check has looked gone
        twice running on a loaded page, run the same re-check as Done."""
        clear = 0
        while not live.future.done():
            await asyncio.sleep(AUTO_SECONDS)
            if live.future.done() or live.page.is_closed():
                return
            if live.lock.locked():
                clear = 0
                continue
            try:
                loaded = await live.page.evaluate("document.readyState") == "complete"
                gone = loaded and await _look(live.page) is None
            except Exception:
                gone = False
            clear = clear + 1 if gone else 0
            if clear >= 2:
                clear = 0
                await asyncio.shield(self.done(item_id, auto=True))   # a viewer leaving must not cut a re-check short

    def cancel(self, item_id):
        live = self._live.get(item_id)
        if live:
            live.owner = True
        self._finish(item_id, "cancelled", "Cancelled by the owner")

    def skip(self, item_id):
        """Give up one open check (api.spherein.space): the job is told "cancelled", like a cancel
        from the page. A check that already ended is left as it is."""
        row = self.item(item_id)
        if not row or row["state"] not in OPEN:
            return {"state": row["state"] if row else "lost", "skipped": False}
        live = self._live.get(item_id)
        if live:
            live.owner = True
        self._finish(item_id, "cancelled", "Skipped through the API")
        return {"state": "cancelled", "skipped": True}

    def later(self, item_id):
        """Put a waiting item's expiry off by LATER_MS, up to LATER_CAP_MS after it was added."""
        row = self.item(item_id)
        if not row or row["state"] not in OPEN:
            return {"state": row["state"] if row else "lost"}
        live = self._live.get(item_id)
        if live:
            live.owner = True
        most = LATER_CAP_MS - EXPIRE_MS
        if row["later_ms"] >= most:
            return {"state": row["state"], "expires_at": iso(deadline(row)),
                    "error": "This check cannot be put off any longer."}
        # From now when it is about to run out, so a late "Later" still buys the full time.
        wanted = max(row["later_ms"] + LATER_MS, now_ms() + LATER_MS - row["added_ms"] - EXPIRE_MS)
        later_ms = min(wanted, most)
        self._run("UPDATE items SET later_ms=?, updated_ms=? WHERE id=?", (later_ms, now_ms(), item_id))
        return {"state": row["state"], "expires_at": iso(deadline(dict(row, later_ms=later_ms)))}

    async def retry(self, item_id):
        """Run a job that ended (expired, lost, cancelled) again, when its job left an address and
        someone (Nova's browser) can run it. Never for a site that refused the browser."""
        row = self.item(item_id)
        if not row or row["state"] not in RETRYABLE or not row["retry"] or self.retry_with is None:
            return {"error": "That job cannot be run again from here."}
        cool = self.cooldown(json.loads(row["retry"]).get("url", ""))
        if cool and cool["blocked"]:
            return {"error": f"{cool['site']} refused the browser recently; it is left alone until "
                             f"{time.strftime('%H:%M', time.localtime(cool['until_ms'] / 1000))}."}
        self._run("UPDATE items SET retry='', note=?, updated_ms=? WHERE id=?",
                  ((row["note"] + "; run again" if row["note"] else "Run again")[:300], now_ms(), item_id))
        try:
            return await self.retry_with(row)
        except Exception as e:
            print(f"[captcha] retry of #{item_id} failed: {type(e).__name__}")
            return {"error": f"It could not be run again: {str(e)[:200] or type(e).__name__}"}

    # ---------------------------------------------------------- upkeep ----
    def sweep(self):
        """Expire waiting items; one DM names every job that stalled."""
        now, stalled = now_ms(), []
        for row in self._rows(f"SELECT * FROM items WHERE state IN {OPEN}"):
            live = self._live.get(row["id"])
            if live is None:
                self._finish(row["id"], "lost", "The browser tab was gone")
                stalled.append(row)
            elif (now > deadline(row) and not live.viewers) or now > deadline(row) - EXPIRE_MS + HARD_EXPIRE_MS:
                self._finish(row["id"], "expired", "Not solved in time")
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

    def summary(self):
        """Counts for Nova's own monitor (never the open /healthz): waiting now, the oldest one's
        age, and the last day's checks and blocks."""
        now = now_ms()
        open_ = self._rows(f"SELECT added_ms FROM items WHERE state IN {OPEN}")
        day = self._rows("SELECT state FROM items WHERE added_ms>?", (now - 86400000,))
        return {"waiting": len(open_),
                "oldest_minutes": (now - min(r["added_ms"] for r in open_)) // 60000 if open_ else None,
                "checks_24h": sum(1 for r in day if r["state"] != "blocked"),
                "blocked_24h": sum(1 for r in day if r["state"] == "blocked")}

    def stats(self, days=30):
        """Per site over the last days: how many checks, how they ended, the median minutes to solve."""
        rows = self._rows("SELECT site, state, added_ms, updated_ms FROM items WHERE added_ms>?",
                          (now_ms() - days * 86400000,))
        sites = {}
        for r in rows:
            s = sites.setdefault(r["site"], {"site": r["site"], "checks": 0, "solved": 0, "gave_up": 0,
                                             "blocked": 0, "waiting": 0, "times": [], "last_ms": 0})
            s["checks"] += 1
            s["last_ms"] = max(s["last_ms"], r["added_ms"])
            if r["state"] == "solved":
                s["solved"] += 1
                s["times"].append(r["updated_ms"] - r["added_ms"])
            elif r["state"] == "blocked":
                s["blocked"] += 1
            elif r["state"] in OPEN:
                s["waiting"] += 1
            else:
                s["gave_up"] += 1
        out = []
        for s in sorted(sites.values(), key=lambda s: (-s["checks"], -s["last_ms"]))[:40]:
            times = sorted(s.pop("times"))
            s["median_minutes"] = round(times[len(times) // 2] / 60000, 1) if times else None
            s["median_seconds"] = round(times[len(times) // 2] / 1000) if times else None
            s["last_at"] = iso(s.pop("last_ms"))
            out.append(s)
        # Today: since local midnight on this PC.
        t = time.localtime()
        midnight = int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)) * 1000)
        today = {"since": iso(midnight), "checks": 0, "solved": 0, "gave_up": 0, "blocked": 0, "waiting": 0}
        for r in rows:
            if r["added_ms"] < midnight:
                continue
            today["checks"] += 1
            key = ("solved" if r["state"] == "solved" else "blocked" if r["state"] == "blocked"
                   else "waiting" if r["state"] in OPEN else "gave_up")
            today[key] += 1
        return {"days": days, "sites": out, "today": today}

    async def run(self):
        """Upkeep for as long as Nova runs (started by plugins/browser_control.py)."""
        self.db()
        if self.lost_at_start:
            self.tell_stalled(self.lost_at_start)
            self.lost_at_start = []
        swept = time.monotonic()
        try:
            while True:
                await asyncio.sleep(TICK_SECONDS)
                try:
                    if time.monotonic() - swept >= SWEEP_SECONDS:
                        swept = time.monotonic()
                        self.sweep()
                    self.flush_dms()
                except Exception as e:
                    print(f"[captcha] upkeep failed: {e}")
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

    def _owner(self, headers):
        """The verified assertion (v2, this name, no guest) when it is for an owner, else None."""
        token = headers.get("x-sphere-auth") or ""
        if not self.hostname or not self.owners or not token.startswith("v2."):
            return None
        try:
            who = sphere_auth.identity(token, None, guests=False, expect_host=self.hostname)
        except Exception:
            return None
        sub = str((who or {}).get("sub") or "")
        return who if sub.isdigit() and int(sub) in self.owners else None

    def vouched(self, headers):
        """The gateway vouches (v2, this name, no guest, a security-key sign-in) for an owner.
        An API-key assertion is never a sign-in here (api_vouched decides what it may do)."""
        who = self._owner(headers)
        if not who or sphere_auth.is_api(who):
            return False
        return not self.require_amr or bool(self.require_amr & {str(a) for a in who.get("amr") or ()})

    def api_vouched(self, headers, method, path):
        """The gateway calling for an owner's API key, on a request in API_ROUTES."""
        who = self._owner(headers)
        return bool(who) and sphere_auth.is_api(who) and sphere_auth.amr_allows(who, method, path, API_ROUTES)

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
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/sphere-ui.css": ("../status/sphere-ui.css", "text/css; charset=utf-8")}   # the shared theme's one copy here


def _view(row, desk):
    live = desk._live.get(row["id"])
    return {"id": row["id"], "site": row["site"], "job": row["job"], "doing": row["doing"], "url": row["url"],
            "kind": row["kind"], "state": row["state"], "tries": row["tries"], "note": row["note"],
            "added_at": iso(row["added_ms"]), "updated_at": iso(row["updated_ms"]),
            "expires_at": iso(deadline(row)) if row["state"] in OPEN else None,
            "can_later": row["state"] in OPEN and (row.get("later_ms") or 0) < LATER_CAP_MS - EXPIRE_MS,
            "can_retry": row["state"] in RETRYABLE and bool(row.get("retry")) and desk.retry_with is not None,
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
        if request.scope.get("sphere_api"):
            # The API: open checks only, and never their address, job or what it was doing.
            return j({"time": iso(now_ms()), "open": [
                {"id": r["id"], "site": r["site"], "kind": r["kind"], "state": r["state"],
                 "added_at": iso(r["added_ms"]), "expires_at": iso(deadline(r))} for r in open_]})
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
        if what not in ("done", "cancel", "later", "retry", "skip"):
            return j({"error": "Nothing here."}, 404)
        if what == "skip":
            return j(desk.skip(item_id))
        if what == "retry":
            answer = await desk.retry(item_id)
            return j(answer, 409 if "error" in answer else 200)
        if row["state"] not in OPEN:
            return j({"state": row["state"]})
        if what == "done":
            return j(await desk.done(item_id))
        if what == "later":
            answer = desk.later(item_id)
            return j(answer, 409 if "error" in answer else 200)
        desk.cancel(item_id)
        return j({"state": "cancelled"})

    async def stats(request):
        return j(desk.stats())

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
        await _stream(ws, live, WebSocketDisconnect, desk, item_id)

    async def health(request):
        return JSONResponse({"ok": True}, headers=headers)   # open to anyone: says nothing about the queue

    async def http_error(request, exc):
        words = {404: "Nothing here.", 405: "That is not something this page does."}
        return j({"error": words.get(exc.status_code, "That request was not understood.")}, exc.status_code)

    async def crashed(request, exc):
        print(f"[captcha] {request.method} {request.url.path} failed: {type(exc).__name__}")
        return j({"error": "Something went wrong on Nova's side. Try again."}, 500)

    app = Starlette(exception_handlers={HTTPException: http_error, Exception: crashed}, routes=[
        Route("/healthz", health), *(Route(path, page) for path in STATIC),
        Route("/api/items", listing), Route("/api/stats", stats),
        Route("/api/items/{id}/{what:str}", act, methods=["POST"]),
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
        elif desk.api_vouched(hdrs, method, path):
            # The API gateway (no Origin: it is no browser page) on one of API_ROUTES.
            return await app(dict(scope, sphere_api=True), receive, send)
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


# Picture steps for the live view: (JPEG quality, longest side). A slow link steps down, a quick one back up.
LEVELS = [(70, 1600), (50, 1200), (35, 900)]
SLOW_SECONDS, QUICK_SECONDS = 0.6, 0.2   # median frame round trip (sent -> shown by the page)
ACK_WAIT_SECONDS = 2.0                   # longest a frame waits for the page to show the one before


class Pacer:
    """Frame pacing for one live view. A page that acks frames ({"t": "ack"} once shown) gets the
    next one only after that, so a slow link never queues stale pictures; the round trips pick
    the picture step. A page that never acks (an old copy of app.js) is sent frames unpaced."""

    def __init__(self):
        self.acks = False
        self.shown = asyncio.Event()
        self.shown.set()
        self.sent_at = 0.0
        self.trips = []
        self.level = 0
        self.changed = time.monotonic()

    def sent(self):
        self.shown.clear()
        self.sent_at = time.monotonic()

    def acked(self):
        """The page showed the last frame. Returns a new level when the picture should change, else None."""
        if self.shown.is_set():
            return None
        self.acks = True
        self.shown.set()
        self.trips = (self.trips + [time.monotonic() - self.sent_at])[-6:]
        if len(self.trips) < 4:
            return None
        middle = sorted(self.trips)[len(self.trips) // 2]
        if middle > SLOW_SECONDS and self.level < len(LEVELS) - 1:
            return self._move(self.level + 1)
        if middle < QUICK_SECONDS and self.level > 0 and time.monotonic() - self.changed > 10:
            return self._move(self.level - 1)
        return None

    def _move(self, level):
        self.level, self.trips, self.changed = level, [], time.monotonic()
        return level

    def params(self):
        quality, side = LEVELS[self.level]
        return {"format": "jpeg", "quality": quality, "maxWidth": side, "maxHeight": side, "everyNthFrame": 1}


async def _stream(ws, live, disconnect, desk=None, item_id=None):
    """A live view of the paused tab: its frames out, the owner's mouse and keys in,
    both through one CDP session on that very tab. While it is open the desk also
    looks for the check to be gone (Desk._watch_clear)."""
    page = live.page
    live.viewers += 1
    live.owner = True
    if desk is not None and (live.auto_task is None or live.auto_task.done()):
        live.auto_task = asyncio.create_task(desk._watch_clear(item_id, live))
    cdp, size, frames, pacer = None, {"w": 0, "h": 0}, asyncio.Queue(maxsize=1), Pacer()
    held = {}   # mouse buttons down on the tab, each with where it was last

    def on_frame(params):
        if frames.full():   # only the newest picture is worth sending; the older one is acked unsent
            try:
                old = frames.get_nowait()
                asyncio.ensure_future(cdp.send("Page.screencastFrameAck", {"sessionId": old["sessionId"]}))
            except Exception:
                pass
        frames.put_nowait(params)

    async def pump():
        while True:
            params = await frames.get()
            if pacer.acks:
                try:
                    await asyncio.wait_for(pacer.shown.wait(), ACK_WAIT_SECONDS)
                except asyncio.TimeoutError:
                    pass
                if not frames.empty():   # a newer picture came while waiting
                    try:
                        await cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
                    except Exception:
                        return
                    continue
            meta = params.get("metadata") or {}
            size["w"], size["h"] = meta.get("deviceWidth") or size["w"], meta.get("deviceHeight") or size["h"]
            pacer.sent()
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
        await cdp.send("Page.startScreencast", pacer.params())
        sender = asyncio.create_task(pump())
        while True:
            try:
                message = json.loads(await ws.receive_text())
            except (disconnect, RuntimeError):   # RuntimeError: end_with_item closed it while a message was being handled
                break
            except (ValueError, KeyError):
                continue
            if page.is_closed() or live.future.done():
                break
            if isinstance(message, dict) and message.get("t") == "ack":
                if pacer.acked() is not None:   # a new picture step: the screencast starts again with it
                    try:
                        await cdp.send("Page.stopScreencast")
                        await cdp.send("Page.startScreencast", pacer.params())
                    except Exception:
                        pass
                continue
            if isinstance(message, dict) and message.get("t") == "ping":   # the page asks whether this still lives
                await ws.send_text(json.dumps({"t": "pong", "n": int(_num(message.get("n", 0), 0, 1e9))}))
                continue
            try:
                await _input(cdp, message, size, held)
            except Exception:
                pass   # one bad event never ends the view
    except disconnect:
        pass
    finally:
        live.viewers -= 1
        for task in (sender, watcher):
            if task:
                task.cancel()
        if live.viewers <= 0 and live.auto_task and not live.auto_task.done() \
                and live.auto_task is not asyncio.current_task():
            live.auto_task.cancel()   # nobody watching: Done is his again
            live.auto_task = None
        if cdp is not None:
            for button, spot in held.items():   # the view ended in the middle of a press: the job never gets a tab with a button down
                try:
                    await cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": button, "buttons": 0, "clickCount": 1, **spot})
                except Exception:
                    pass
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


async def _input(cdp, m, size, held):
    kind = m.get("t")
    mods = int(_num(m.get("mod", 0), 0, 15))
    if kind in ("m", "w"):
        # Whole pixels, as a mouse on that PC gives: a broken number tells how large the picture was where it was touched.
        x, y = (min(round(_num(m[k], 0, 1) * size[side]), max(int(size[side]) - 1, 0)) for k, side in (("x", "w"), ("y", "h")))
    if kind == "m" and m.get("e") in MOUSE:
        button = m.get("b") if m.get("b") in BUTTONS else "none"
        event = {"type": MOUSE[m["e"]], "x": x, "y": y, "modifiers": mods, "button": button,
                 "buttons": int(_num(m.get("bs", 0), 0, 7)), "clickCount": int(_num(m.get("c", 0), 0, 3))}
        if event["type"] == "mousePressed" and button != "none":
            held[button] = {"x": x, "y": y}
        elif event["type"] == "mouseReleased":
            held.pop(button, None)
        else:
            for spot in held.values():
                spot.update(x=x, y=y)
        await cdp.send("Input.dispatchMouseEvent", event)
    elif kind == "w":
        # A finger's way comes as a fraction of the picture (fx, fy), a wheel's as pixels.
        dx, dy = ((_num(m.get("fx", 0), -5, 5) * size["w"], _num(m.get("fy", 0), -5, 5) * size["h"])
                  if "fx" in m or "fy" in m else (_num(m.get("dx", 0), -5000, 5000), _num(m.get("dy", 0), -5000, 5000)))
        await cdp.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "modifiers": mods,
                                                    "deltaX": round(dx), "deltaY": round(dy)})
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
