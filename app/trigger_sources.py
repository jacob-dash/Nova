"""Where trigger events come from (app/triggers.py, docs/triggers.md).

A source has a name, a poll interval in seconds (0 = events are pushed to it, see push()), and an
async poll(ctx, engine) returning a list of events:

    {"type": "quote", "source": "market", "symbol", "price", "change", "open", "at"}
    {"type": "text", "source": <name>, "id", "text", "author", "username", "author_id",
     "channel", "channel_id", "at"}

A new source is one subclass and register(MySource()). Polling stays cheap: a source is only polled
while an enabled trigger reads it, and one that fails backs off (`backoff` seconds) and says why in
`problem`, which trigger_manage list shows.

Text from relays and NewsMap is outside text: it is only matched here, never passed on except as
the defused DM quote (triggers.excerpt).
"""
import collections
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import newsmap

DISCORD_EPOCH_MS = 1420070400000


class Unavailable(Exception):
    """A source cannot be read now. backoff: seconds before the next try."""

    def __init__(self, message, backoff=120):
        super().__init__(message)
        self.backoff = backoff


class Source:
    name = ""
    interval = 0
    label = ""

    def __init__(self):
        self.problem = ""
        self.next_poll = 0.0
        self.polled = False      # has answered (or failed) at least once since it was wanted

    async def poll(self, ctx, engine):
        return []

    def idle(self):
        """No enabled trigger reads this source now. A source that only reports what is new forgets
        where it was, so when one is wanted again it starts from that moment, not from a backlog."""


class Seen:
    """Ids already handled, bounded (the newest `size`)."""

    def __init__(self, size=5000):
        self.ids, self.order = set(), collections.deque()
        self.size = size

    def add(self, key):
        if key in self.ids:
            return False
        self.ids.add(key)
        self.order.append(key)
        while len(self.order) > self.size:
            self.ids.discard(self.order.popleft())
        return True


# ------------------------------------------------------------------ market ----
class MarketSource(Source):
    """The Market Wall's numbers, read the way the market_wall tool reads them (plugins/market_wall.py)."""
    name, interval, label = "market", 30, "Market Wall"

    def base(self, ctx):
        return str((ctx.cfg or {}).get("market_wall_url") or "http://localhost:8792").rstrip("/")

    async def fetch(self, ctx, path):
        async with httpx.AsyncClient(timeout=15) as client:
            reply = await client.get(self.base(ctx) + path)
            reply.raise_for_status()
            return reply.json()

    @staticmethod
    def quotes(board, extras, wanted):
        out, now = {}, time.time()
        for tile in (board or {}).get("tiles") or []:
            symbol = str(tile.get("symbol") or "").upper()
            if symbol in wanted and isinstance(tile.get("price"), (int, float)):
                out[symbol] = dict(type="quote", source="market", symbol=symbol, price=tile["price"],
                                   change=tile.get("change"), open=bool(tile.get("open")), at=tile.get("at") or now)
        for entry in (extras or {}).get("strip") or []:
            symbol = str(entry.get("symbol") or "").upper()
            label = str(entry.get("label") or "").upper()
            for want in wanted - set(out):
                if want in (symbol, label) and isinstance(entry.get("price"), (int, float)):
                    out[want] = dict(type="quote", source="market", symbol=want, price=entry["price"],
                                     change=entry.get("change"), open=True, at=now)
        return list(out.values())

    async def poll(self, ctx, engine):
        wanted = engine.wanted_symbols()
        if not wanted:
            return []
        try:
            board = await self.fetch(ctx, "/api/board")
            on_board = {str(t.get("symbol") or "").upper() for t in board.get("tiles") or []}
            extras = await self.fetch(ctx, "/api/extras") if wanted - on_board else {}
        except (httpx.HTTPError, ValueError):
            raise Unavailable("the Market Wall is not running", 120) from None
        return self.quotes(board, extras, wanted)

    async def known(self, ctx):
        """Every symbol the wall has a price for now, or None when it is not running."""
        try:
            board, extras = await self.fetch(ctx, "/api/board"), await self.fetch(ctx, "/api/extras")
        except (httpx.HTTPError, ValueError):
            return None
        names = {str(t.get("symbol") or "").upper() for t in board.get("tiles") or [] if "price" in t}
        for e in extras.get("strip") or []:
            names.add(str(e.get("symbol") or "").upper())
            names.add(str(e.get("label") or "").upper())
        return names


# ------------------------------------------------------------------ relay ----
class RelaySource(Source):
    """New messages relays.spherein.space stored, from its read-only automation route
    GET /auto/v1/messages?after=<id> (same key and address as plugins/discord_relays.py)."""
    name, interval, label = "relay", 15, "relays"
    OVERLAP_MS = 120_000   # ask again for the last two minutes: messages land a little out of order

    def __init__(self):
        super().__init__()
        self.cursor = None
        self.seen = Seen()

    DEFAULT_URL = "http://127.0.0.1:8880"
    DEFAULT_KEY = "~/Desktop/Infrastructure/data/relays/secrets/automation.key"

    def where(self, ctx):
        """The relays address and automation key: config "relays_url" / "relays_key_file", as
        plugins/discord_relays.py reads them, and only ever a local address."""
        cfg = ctx.cfg or {}
        base = str(cfg.get("relays_url") or self.DEFAULT_URL).strip().rstrip("/")
        parts = urlsplit(base)
        if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost")
                or parts.username or parts.password or parts.path or parts.query):
            raise Unavailable("relays_url in config.json is not a local address", 600)
        path = str(cfg.get("relays_key_file") or self.DEFAULT_KEY)
        try:
            key = Path(os.path.expandvars(os.path.expanduser(path))).read_text(encoding="utf-8-sig").strip()
        except OSError:
            key = ""
        if len(key) < 32:
            raise Unavailable("the relays automation key could not be read", 600)
        return base, key

    async def call(self, ctx, params):
        base, key = self.where(ctx)
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                reply = await client.get(base + "/auto/v1/messages", params=params,
                                         headers={"authorization": "Bearer " + key})
        except httpx.TransportError:
            raise Unavailable("relays did not answer", 120) from None
        if reply.status_code == 404:
            raise Unavailable("this relays build has no message feed yet (deploy the relays update)", 600)
        if reply.status_code >= 400:
            raise Unavailable(f"relays answered {reply.status_code}", 300)
        try:
            return reply.json()
        except ValueError:
            raise Unavailable("relays sent something that is not JSON", 300) from None

    @staticmethod
    def event(m):
        author = m.get("author") or {}
        try:
            at = ((int(m["id"]) >> 22) + DISCORD_EPOCH_MS) / 1000
        except (KeyError, TypeError, ValueError):
            at = time.time()
        return dict(type="text", source="relay", id=str(m.get("id")), text=str(m.get("text") or "")[:4000],
                    author=author.get("name") or "", username=author.get("username") or "",
                    author_id=str(author.get("id") or ""), channel=m.get("channel") or "",
                    channel_id=str(m.get("channel_id") or ""), guild=m.get("guild") or "", at=at)

    def idle(self):
        self.cursor, self.problem, self.polled = None, "", False

    async def poll(self, ctx, engine):
        if self.cursor is None:   # start from now: history never fires
            self.cursor = int((await self.call(ctx, {}))["cursor"] or 0)
            return []
        after = max(0, self.cursor - (self.OVERLAP_MS << 22)) if self.cursor else 0
        events = []
        for _ in range(5):   # at most 1,000 messages a poll; the rest next time
            data = await self.call(ctx, {"after": str(after), "limit": "200"})
            for m in data.get("messages") or []:
                if self.seen.add(str(m.get("id"))):
                    events.append(self.event(m))
            after = int(data.get("cursor") or after)
            self.cursor = max(self.cursor, after)
            if not data.get("more"):
                break
        return events


# ------------------------------------------------------------------ news ----
class NewsSource(Source):
    """New NewsMap events (headline and summary), from the same local server newsmap_news reads."""
    name, interval, label = "news", 60, "NewsMap"

    def __init__(self):
        super().__init__()
        self.seen = Seen()
        self.started = False

    def idle(self):
        self.started, self.problem, self.polled = False, "", False

    async def poll(self, ctx, engine):
        try:
            events = (await newsmap._get(ctx.cfg or {}, "/api/events", {"hours": 2}))["events"]
        except Exception as e:   # newsmap raises its own errors with readable text
            raise Unavailable(f"NewsMap did not answer ({type(e).__name__})", 120) from None
        out = []
        for e in events:
            if self.seen.add(str(e.get("id"))) and self.started:
                text = ". ".join(str(e.get(k) or "") for k in ("headline", "summary") if e.get(k))
                out.append(dict(type="text", source="news", id=str(e.get("id")), text=text[:4000],
                                author="", username="", author_id="", channel=str(e.get("category") or ""),
                                channel_id="", at=time.time()))
        self.started = True   # the first look only learns what is already on the map
        return out


# ------------------------------------------------------------------ chat ----
class ChatSource(Source):
    """What the owner says or types to her: pushed by server.py through push(), never polled."""
    name, interval, label = "chat", 0, "your messages to Nova"


SOURCES = {}


def register(source):
    SOURCES[source.name] = source
    return source


def reset():
    """Fresh source objects (tests, and the plugin at start)."""
    SOURCES.clear()
    for cls in (MarketSource, RelaySource, NewsSource, ChatSource):
        register(cls())


reset()

# Pushed events wait here for the loop (plugins/triggers.py), which a push also wakes.
_pushed = collections.deque(maxlen=200)
_wake = None


def set_waker(callback):
    global _wake
    _wake = callback


def wake():
    """Have the loop look again now (a trigger was added or resumed). Never raises."""
    try:
        if _wake:
            _wake()
    except Exception:
        pass


def push(source, text):
    """An event from a source with no poll (the owner's own messages). Cheap and never raises."""
    try:
        if not _wake:
            return
        _pushed.append(dict(type="text", source=source, id=f"{source}-{time.time_ns()}", text=str(text or "")[:4000],
                            author="", username="", author_id="", channel="", channel_id="", at=time.time()))
        _wake()
    except Exception:
        pass


def take_pushed():
    out = list(_pushed)
    _pushed.clear()
    return out
