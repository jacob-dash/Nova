"""Her local port's key: a random token made at every start, which every program
on this PC that talks to her /ws or /api routes must show (audit 2026-12-09, 20b).

Her ordinary port (8777) trusts loopback, and any program on this PC can send an
Origin header, so before this a local WebSocket with "Origin: http://127.0.0.1:8777"
got the chat and her tools. Now:

- Programs that are not browsers (the Discord bridge, its call helper and lookup
  scripts, NewsMap, the Pepsi ticker, tests) read the token from TOKEN_FILE and send
  it as the X-Nova-Token header, on /ws and on /api/.
- Her own pages get it written into the HTML she serves to a browser navigation
  (inject: a <meta name="nova-key"> and web/key.js, which runs first and adds it to
  the page's own fetches as X-Nova-Page-Key and to its socket as the subprotocol
  nova-key.<key>, beside the plain subprotocol "nova" that the server picks; not in
  the socket's URL, which access logs and proxies keep, since 2026-12-10). Not a
  cookie: the Market Wall frames her page from http://localhost:8792, another site,
  where a SameSite cookie is neither kept nor sent. A page loaded before a restart
  holds the previous start's key, which is still taken from a page (not from a
  program), so an open window keeps working until it reloads itself.
- GET /api/status stays open (her name, emotions and start time, which the pages,
  the Market Wall and the bridge read to see that she is up and to reload), and so
  does GET /api/screenshots/<file>: the page shows those as <img>, which cannot
  carry a header.

TOKEN_FILE (%LOCALAPPDATA%\\waifu\\nova-local.token) is rewritten at every start
and readable by the owner's account only (its inherited permissions are removed).
Any program that can load her page can still read the key out of it; what this
stops is a program, or an agent, driving her by sending an Origin header alone.
The internet port (8778) is not affected: there the gateway's assertion decides.
"""
import hmac
import html
import os
import re
import secrets
import subprocess
from pathlib import Path

HEADER = "x-nova-token"            # programs: the current key only
PAGE_HEADER = "x-nova-page-key"    # her pages (web/key.js): the current or the previous key
PROTOCOL = "nova"                  # the subprotocol the server picks for her pages' socket
PROTOCOL_KEY = "nova-key."         # her pages' socket: the page key, offered as a subprotocol
TOKEN_FILE = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "waifu" / "nova-local.token"
OPEN_PATHS = frozenset({"/api/status"})   # GET only (see the docstring)
OPEN_PREFIXES = ("/api/screenshots/",)    # GET only, files shown as <img>; POST /api/screenshots/open is not
NO_WINDOW = 0x08000000
_HEAD = re.compile(rb"<head(\s[^>]*)?>", re.IGNORECASE)


def offered(headers) -> list[str]:
    """The subprotocols a socket asked for (Sec-WebSocket-Protocol)."""
    return [p.strip() for p in str(headers.get("sec-websocket-protocol") or "").split(",") if p.strip()]


def socket_key(headers) -> str:
    """The page key her page offered as a subprotocol, or ''."""
    for p in offered(headers):
        if p.startswith(PROTOCOL_KEY):
            return p[len(PROTOCOL_KEY):]
    return ""


def socket_protocol(headers):
    """What to answer the socket with: "nova" when the page asked for it (a browser
    drops a socket whose answer names none of the subprotocols it offered), else None."""
    return PROTOCOL if PROTOCOL in offered(headers) else None


def owner_only(path: Path) -> bool:
    """Leave path readable by this account alone: inherited permissions removed,
    full control for the current user. False when that could not be done."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
            return True
        except OSError:
            return False
    user = os.environ.get("USERNAME") or ""
    domain = os.environ.get("USERDOMAIN") or ""
    if not user:
        return False
    who = f"{domain}\\{user}" if domain else user
    try:
        done = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{who}:F"],
                              capture_output=True, timeout=15, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def write_private(path: Path, text: str) -> bool:
    """Write text to path, closed to every other account before the text goes in.
    Returns whether the permissions were set."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(exist_ok=True)
    sealed = owner_only(path)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return sealed


def read(path: Path = TOKEN_FILE) -> str:
    """The token in the file, or '' (for programs that call her)."""
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def is_open(path, method) -> bool:
    """An /api route that needs no key (see the docstring)."""
    return method in ("GET", "HEAD") and (path in OPEN_PATHS or path.startswith(OPEN_PREFIXES))


class LocalToken:
    def __init__(self, port, path: Path = TOKEN_FILE, value=None):
        self.path = Path(path)
        self.previous = read(self.path) if value is None else ""
        self.value = value or secrets.token_urlsafe(32)
        if self.previous == self.value:
            self.previous = ""

    def publish(self):
        """Write the token for the programs that call her. Once, at start."""
        try:
            sealed = write_private(self.path, self.value + "\n")
        except OSError as e:
            print(f"[token] could not write {self.path.name} ({e}); local programs cannot reach her /api or /ws.")
            return
        if not sealed:
            print(f"[token] {self.path.name} was written, but its permissions could not be narrowed to this account.")

    @staticmethod
    def _same(given, expected) -> bool:
        return bool(given) and bool(expected) and hmac.compare_digest(str(given).encode(), str(expected).encode())

    def header_ok(self, headers) -> bool:
        """A program's X-Nova-Token: the current key."""
        return self._same(headers.get(HEADER), self.value)

    def page_ok(self, given) -> bool:
        """A key her page was given: this start's, or the previous start's for a page still open."""
        return self._same(given, self.value) or self._same(given, self.previous)

    def allowed(self, headers) -> bool:
        return (self.header_ok(headers) or self.page_ok(headers.get(PAGE_HEADER))
                or self.page_ok(socket_key(headers)))

    def inject(self, body: bytes) -> bytes:
        """The page with its key and key.js first in <head> (or at the very start)."""
        tag = (f'<meta name="nova-key" content="{html.escape(self.value)}">'
               '<script src="/key.js"></script>').encode()
        found = _HEAD.search(body)
        return body[:found.end()] + tag + body[found.end():] if found else tag + body
