"""Nova's records in PostgreSQL: database "nova" in the k3s cluster, reached from Windows through
hostlink (localhost:5432). The connection string is DATABASE_URL in
Infrastructure\\data\\sphere-k8s\\secrets\\nova.env (or NOVA_DATABASE_URL).

Why it is built this way
- Nova is the monitor that reports outages, so she has to keep running, talking and alerting while
  the cluster (and with it PostgreSQL) is down, and she starts at logon, usually before k3s is up.
  Her small stores (companion items, background tasks, bot teams, research, and memory's working
  set: the summary, the messages after it, the last 200 lines, facts and the token totals) live in
  RAM, loaded from PostgreSQL. A write changes RAM at once and is queued for one writer thread.
- While PostgreSQL can't be reached, writes go to data/pg-spool.jsonl instead, in order, and are
  replayed when it is back. Every write is idempotent (ids are made here, inserts are
  ON CONFLICT DO NOTHING, changes are upserts), so a replay cut short and run again is harmless.
  A write PostgreSQL refuses for its content (not for being unreachable) goes to
  data/pg-rejected.jsonl so it can't block the ones after it.
- Until the first load the stores read empty and say so (status(): ready false; /healthz "db").
  The first load imports the old SQLite files in data/ once (pg_import.py), checks the counts and
  renames them *.before-postgres.db.
- Data that is large or query-shaped (searching the whole conversation, the knowledge index, tool
  statistics) is read from PostgreSQL directly with short timeouts, and is "unavailable" while it
  is down (Unavailable).
- Schema: numbered MIGRATIONS below, applied at start under pg_advisory_xact_lock, recorded in
  schema_migrations. Times are timestamptz (floats of seconds in Python), JSON is jsonb.

Tests (tests/__init__.py) set NOVA_PG_SCHEMA: then every data folder gets its own throwaway schema
(dropped when the process ends) on the server SPHERE_TEST_PG_URL names, or no database when it is not
set. The connection string above is never used for them (throwaway_pg.py)."""
import atexit
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

try:
    import psycopg
except ImportError:          # the stores still work from RAM and the spool; status() says why
    psycopg = None

from . import throwaway_pg

ROOT = Path(__file__).resolve().parent.parent
LIVE_DATA = (ROOT / "data").resolve()
ENV_FILE = ROOT.parent / "data" / "sphere-k8s" / "secrets" / "nova.env"
LOCK_KEY = 0x4E4F5641            # "NOVA": pg_advisory_xact_lock for migrations and the import
RECENT_LINES = 200               # user/assistant lines kept in RAM (history_for_ui, knowledge)
USAGE_RECENT_DAYS = 2            # usage rows kept in RAM; older ones are a single total
WAIT_FOR_LOAD = 5.0              # a new Database: how long database() waits for the first load
IDLE_CLOSE = 3.0                 # a test database closes its connection after this long idle
PING_EVERY = 30.0                # how often an idle connection is checked
CONNECT_TIMEOUT = 3


class Unavailable(RuntimeError):
    """PostgreSQL can't be reached right now (or Nova's records are not loaded yet)."""


MIGRATIONS = [
    # 1: everything that was in memory.db, companion.db, tasks.db, bot_teams.db, research.db,
    #    tool_stats.db and knowledge.db
    """
    CREATE TABLE messages(
        id bigint PRIMARY KEY,
        ts timestamptz NOT NULL,
        role text NOT NULL,
        content text NOT NULL,
        raw jsonb NOT NULL,
        fts tsvector GENERATED ALWAYS AS (to_tsvector('simple', left(content, 200000))) STORED);
    CREATE INDEX messages_fts ON messages USING gin(fts);
    CREATE TABLE facts(
        id bigint PRIMARY KEY,
        ts timestamptz NOT NULL,
        text text NOT NULL,
        pinned boolean NOT NULL DEFAULT false);
    CREATE TABLE meta(key text PRIMARY KEY, value text NOT NULL);
    CREATE TABLE usage(
        id bigint PRIMARY KEY,
        ts timestamptz NOT NULL,
        model text NOT NULL,
        input bigint NOT NULL,
        output bigint NOT NULL,
        cache_write bigint NOT NULL,
        cache_read bigint NOT NULL,
        cost double precision,
        covered double precision);
    CREATE INDEX usage_ts ON usage(ts);
    CREATE TABLE docs(
        store text NOT NULL,
        id text NOT NULL,
        updated timestamptz NOT NULL,
        body jsonb NOT NULL,
        PRIMARY KEY(store, id));
    CREATE TABLE tool_calls(
        id bigint PRIMARY KEY,
        ts timestamptz NOT NULL,
        tool text NOT NULL,
        outcome text NOT NULL,
        ms real,
        via text,
        origin text);
    CREATE INDEX tool_calls_ts ON tool_calls(ts);
    CREATE TABLE knowledge_chunks(
        seq bigint GENERATED ALWAYS AS IDENTITY,
        id text PRIMARY KEY,
        source text NOT NULL,
        part integer NOT NULL,
        text text NOT NULL,
        fts tsvector GENERATED ALWAYS AS (to_tsvector('simple', left(text, 200000))) STORED);
    CREATE INDEX knowledge_chunks_source ON knowledge_chunks(source);
    CREATE INDEX knowledge_chunks_fts ON knowledge_chunks USING gin(fts);
    CREATE TABLE knowledge_vectors(
        id text NOT NULL,
        model text NOT NULL,
        vector real[] NOT NULL,
        PRIMARY KEY(id, model));
    """,
]

# The writes, by name. Arguments are JSON values (they may wait in the spool file); json is passed
# as text and cast. Each one can run twice without changing anything the second time.
OPS = {
    "msg": "INSERT INTO messages(id,ts,role,content,raw) VALUES(%s,to_timestamp(%s),%s,%s,%s::jsonb) "
           "ON CONFLICT (id) DO NOTHING",
    "meta": "INSERT INTO meta(key,value) VALUES(%s,%s) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
    "fact": "INSERT INTO facts(id,ts,text,pinned) VALUES(%s,to_timestamp(%s),%s,%s) ON CONFLICT (id) DO NOTHING",
    "fact_set": "UPDATE facts SET text=%s, pinned=%s WHERE id=%s",
    "fact_del": "DELETE FROM facts WHERE id=%s",
    "usage": "INSERT INTO usage(id,ts,model,input,output,cache_write,cache_read,cost,covered) "
             "VALUES(%s,to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
    "doc": "INSERT INTO docs(store,id,updated,body) VALUES(%s,%s,to_timestamp(%s),%s::jsonb) "
           "ON CONFLICT (store,id) DO UPDATE SET updated=excluded.updated, body=excluded.body",
    "doc_del": "DELETE FROM docs WHERE store=%s AND id=%s",
    "call": "INSERT INTO tool_calls(id,ts,tool,outcome,ms,via,origin) VALUES(%s,to_timestamp(%s),%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
}


def clean(value):
    """PostgreSQL text and jsonb can't hold NUL characters (a tool's output sometimes has them)."""
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def dumps(value):
    return json.dumps(clean(value), ensure_ascii=False, separators=(",", ":"))


def read_url():
    """DATABASE_URL from NOVA_DATABASE_URL or the env file; None when there is none. In a test process:
    the throwaway server's, or None."""
    if throwaway_pg.testing():
        return throwaway_pg.url()
    url = os.environ.get("NOVA_DATABASE_URL")
    if url:
        return url
    path = Path(os.environ.get("NOVA_PG_ENV") or ENV_FILE)
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def open_connection(url, schema="public"):
    """A connection to Nova's database, autocommit, with short timeouts. A throwaway schema, or any
    connection of a test process, is refused on the live server (throwaway_pg.LiveDatabase)."""
    throwaway = schema != "public" or throwaway_pg.testing()
    key = throwaway_pg.hold(url) if throwaway else None
    kw = {"connect_timeout": CONNECT_TIMEOUT, "autocommit": True, "application_name": "nova",
          "options": f"-c search_path={schema} -c statement_timeout=10000"}
    # libpq tries ::1 first for "localhost" and waits out the whole timeout there (hostlink listens
    # on 127.0.0.1 only): 3 s per connection. hostaddr skips the lookup; the certificate is still
    # checked against "localhost".
    if urlsplit(url).hostname == "localhost" and "hostaddr=" not in url:
        kw["hostaddr"] = "127.0.0.1"
    conn = psycopg.connect(url, **kw)
    if schema != "public":
        throwaway_pg.make_schema(conn, schema, key)
    return conn


def migrate(conn):
    """Apply the MIGRATIONS this database lacks, one transaction, under the advisory lock."""
    with conn.transaction():
        # The role's lock_timeout (5 s) and the connection's 10 s statement_timeout would end the wait for
        # another process that is migrating, or a long migration: raised for this transaction only.
        conn.execute("SET LOCAL lock_timeout = '120s'")
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations("
                     "version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        have = conn.execute("SELECT coalesce(max(version), 0) FROM schema_migrations").fetchone()[0]
        for n, step in enumerate(MIGRATIONS, start=1):
            if n > have:
                conn.execute(step)
                conn.execute("INSERT INTO schema_migrations(version) VALUES(%s)", (n,))


def _usage_agg(rows):
    """(calls, input, output, cache_write, cache_read, cost, unpriced, first, sub_calls, covered, sub_tokens)"""
    out = [0, 0, 0, 0, 0, 0.0, 0, None, 0, 0.0, 0]
    for ts, inp, outp, cw, cr, cost, covered in rows:
        out[0] += 1; out[1] += inp; out[2] += outp; out[3] += cw; out[4] += cr
        if cost is None:
            out[6] += 1
        else:
            out[5] += cost
        out[7] = ts if out[7] is None else min(out[7], ts)
        if covered is not None:
            out[8] += 1; out[9] += covered; out[10] += inp + outp + cw + cr
    return out


def _add_agg(a, b):
    first = [x for x in (a[7], b[7]) if x is not None]
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2], a[3] + b[3], a[4] + b[4], a[5] + b[5], a[6] + b[6],
            min(first) if first else None, a[8] + b[8], a[9] + b[9], a[10] + b[10]]


def empty_memory():
    return {"summary": "", "upto": 0, "rows": [], "recent": deque(maxlen=RECENT_LINES), "facts": {},
            "max_msg": 0, "max_fact": 0, "usage_base": _usage_agg([]), "usage_recent": [], "usage_cut": 0.0}


class Database:
    """One data folder's records: RAM cache + write-behind to PostgreSQL (see the top of this file)."""
    REPLAY_BATCH = 500   # spooled writes per transaction on replay

    def __init__(self, data_dir, url, schema="public", ephemeral=False, import_legacy=None):
        self.data_dir = Path(data_dir)
        self.url = url
        self.schema = schema
        self.ephemeral = ephemeral
        self.import_legacy = (not ephemeral) if import_legacy is None else import_legacy
        self.spool = self.data_dir / "pg-spool.jsonl"
        self.spool_offset = self.data_dir / "pg-spool.offset"   # bytes of the spool already written by a replay
        self.rejected = self.data_dir / "pg-rejected.jsonl"
        self.lock = threading.RLock()          # the cache, the queue and the state
        self.wake = threading.Condition(self.lock)
        self.conn_lock = threading.Lock()      # the one connection (writer thread and direct reads)
        self.conn = None
        self.queue = deque()
        self.state = "starting"                # starting, up, down, off
        self.ready = False
        self.error = "" if psycopg and url else ("psycopg is not installed" if not psycopg else "no DATABASE_URL")
        self.docs = defaultdict(dict)          # store -> id -> (updated, body)
        self.mem = empty_memory()
        self.versions = defaultdict(int)       # store -> changes seen, for workers that poll
        self.hooks = []                        # run once, after the first load
        self.last_id = 0
        self.loaded_at = None
        self.imported = None
        self.closed = False
        self.last_used = time.monotonic()
        self._spool_lines = self._count_spool()
        if psycopg and url:
            self.thread = threading.Thread(target=self._run, name=f"nova-db-{schema}", daemon=True)
            self.thread.start()
        else:
            self.state = "off"
            self.thread = None

    # ---- status -------------------------------------------------------------------------------
    def status(self):
        with self.lock:
            return {"state": self.state, "ready": self.ready, "queued": len(self.queue),
                    "spooled": self._spool_lines, "error": self.error[:200] or None,
                    "loaded_at": self.loaded_at}

    def up(self):
        return self.state == "up"

    def _count_spool(self):
        try:
            with open(self.spool, "rb") as f:
                return sum(1 for _ in f)
        except OSError:
            return 0

    # ---- ids ----------------------------------------------------------------------------------
    def uid(self):
        """A new id that is unique and increasing: microseconds since 1970."""
        with self.lock:
            self.last_id = max(self.last_id + 1, time.time_ns() // 1000)
            return self.last_id

    def next_id(self, key):
        """The next message or fact id. Before the first load the largest id is unknown, so the
        id is the time in milliseconds, far above any id made by counting."""
        with self.lock:
            floor = 0 if self.ready else int(time.time() * 1000)
            self.mem[key] = max(self.mem[key] + 1, floor)
            return self.mem[key]

    # ---- writes -------------------------------------------------------------------------------
    def submit(self, op, *args):
        """Queue one write (the caller has already changed RAM). Never blocks on the network."""
        if op not in OPS:
            raise ValueError(op)
        args = [clean(a) for a in args]
        with self.lock:
            self.last_used = time.monotonic()
            if self.state == "up" and not self._spool_lines:
                self.queue.append((op, args))
                self.wake.notify()
            else:
                self._to_spool([(op, args)])

    def _to_spool(self, ops):
        """Append writes to the spool file (called with self.lock held)."""
        if not ops:
            return
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with open(self.spool, "a", encoding="utf-8") as f:
                for op, args in ops:
                    f.write(json.dumps([op, args], ensure_ascii=False) + "\n")
            self._spool_lines += len(ops)
        except OSError as e:
            print(f"[db] could not spool {len(ops)} writes: {e}")

    def bump(self, store):
        with self.lock:
            self.versions[store] += 1

    def when_ready(self, fn):
        """Run fn() after the first load (now, when already loaded)."""
        with self.lock:
            if not self.ready:
                self.hooks.append(fn)
                return
        fn()

    # ---- the connection -----------------------------------------------------------------------
    def _connect(self):
        return open_connection(self.url, self.schema)

    def _drop_conn(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
        self.conn = None

    def _conn(self):
        """The open connection (made when needed); called with conn_lock held."""
        if self.conn is None or self.conn.closed:
            self.conn = self._connect()
        return self.conn

    @contextmanager
    def connection(self, timeout=None):
        """The connection for a direct read or a grouped write (knowledge, tool stats).
        Raises Unavailable at once while PostgreSQL is known to be down."""
        if self.state not in ("up",) or psycopg is None:
            raise Unavailable(f"Nova's database is {self.state}" + (f" ({self.error[:120]})" if self.error else ""))
        if not self.conn_lock.acquire(timeout=timeout or 5):
            raise Unavailable("Nova's database is busy")
        try:
            self.last_used = time.monotonic()
            try:
                conn = self._conn()
            except psycopg.Error as e:
                raise Unavailable(f"Nova's database can't be reached: {e}") from e
            try:
                yield conn
            except psycopg.OperationalError as e:
                self._drop_conn()
                raise Unavailable(f"Nova's database connection failed: {e}") from e
        finally:
            self.conn_lock.release()

    def query(self, sql, args=(), timeout=None):
        with self.connection(timeout) as conn:
            return conn.execute(sql, args).fetchall()

    # ---- the writer thread --------------------------------------------------------------------
    def _run(self):
        wait = 1.0
        while not self.closed:
            try:
                with self.conn_lock:
                    conn = self._conn()
                    self._migrate(conn)
                    if not self.ready and self.import_legacy:
                        self._import(conn)
                    self._replay(conn)              # ends with state "up" and the spool empty
                wait = 1.0
                self.error = ""
                self._write_loop()
            except Exception as e:                  # psycopg.Error, OSError, anything: retry later
                with self.lock:
                    self.error = f"{type(e).__name__}: {e}"
                    if self.state != "down":
                        print(f"[db] PostgreSQL unreachable, writing to {self.spool.name}: {self.error[:200]}")
                    self.state = "down"
                    pending = list(self.queue)
                    self.queue.clear()
                    self._to_spool(pending)
                with self.conn_lock:
                    self._drop_conn()
            if self.closed:
                break
            time.sleep(wait)
            wait = min(wait * 2, 15.0)

    def _migrate(self, conn):
        migrate(conn)

    def _import(self, conn):
        from . import pg_import
        report = pg_import.run(conn, self.data_dir)
        if report:
            self.imported = report
            print(f"[db] imported the old SQLite files: {json.dumps(report.get('counts', {}))}")

    def _execute(self, conn, ops):
        """Run writes in one transaction; a write refused for its content goes to the rejected file
        and the rest are written without it. Connection errors are raised."""
        try:
            with conn.transaction():
                with conn.cursor() as cur:
                    for op, args in ops:
                        cur.execute(OPS[op], args)
            return
        except psycopg.OperationalError:
            raise
        except psycopg.Error:
            pass
        for op, args in ops:                      # one at a time to find the refused one(s)
            try:
                conn.execute(OPS[op], args)
            except psycopg.OperationalError:
                raise
            except psycopg.Error as e:
                print(f"[db] refused {op}: {e}")
                try:
                    with open(self.rejected, "a", encoding="utf-8") as f:
                        f.write(json.dumps({"op": op, "args": args, "error": str(e)[:300], "at": time.time()},
                                           ensure_ascii=False) + "\n")
                except OSError:
                    pass

    def _replayed_to(self):
        """How far an earlier replay got (a byte offset at a line end), 0 when unknown or stale."""
        try:
            offset = int(self.spool_offset.read_text(encoding="utf-8").strip() or 0)
            return offset if 0 <= offset <= self.spool.stat().st_size else 0
        except (OSError, ValueError):
            return 0

    def _mark_replayed(self, offset):
        """Remember that the spool is written up to offset, so a replay cut short goes on from
        there instead of writing the earlier batches a second time."""
        tmp = self.spool_offset.with_suffix(".tmp")
        try:
            tmp.write_text(str(offset), encoding="utf-8")
            os.replace(tmp, self.spool_offset)
        except OSError as e:
            print(f"[db] could not note the replay offset: {e}")

    def _replay(self, conn):
        """Write the spool to PostgreSQL in order, then switch to queued writes (and load, the
        first time). The last step holds self.lock, so no write slips between the two. After each
        batch the byte offset reached is saved (pg-spool.offset), so a connection lost half way
        does not write the earlier batches twice on the next try."""
        offset = self._replayed_to()
        replayed = 0
        while True:
            ops, end = [], offset
            try:
                with open(self.spool, "rb") as f:
                    f.seek(offset)
                    for line in f:
                        end += len(line)
                        try:
                            op, args = json.loads(line)
                            if op in OPS:
                                ops.append((op, args, end))
                        except ValueError:
                            pass                     # a line cut short by a crash
            except FileNotFoundError:
                pass
            step = self.REPLAY_BATCH
            for start in range(0, len(ops), step):
                batch = ops[start:start + step]
                self._execute(conn, [(op, args) for op, args, _ in batch])
                self._mark_replayed(batch[-1][2])
            replayed += len(ops)
            with self.lock:
                try:
                    size = self.spool.stat().st_size
                except FileNotFoundError:
                    size = 0
                if size > end:
                    offset = end                     # written while replaying: go on from there
                    continue
                try:                                 # the offset first: a stale one must never outlive its spool
                    self.spool_offset.unlink()
                except FileNotFoundError:
                    pass
                if size:
                    self.spool.unlink()
                if replayed:
                    print(f"[db] replayed {replayed} spooled writes")
                self._spool_lines = 0
                if not self.ready:
                    self._load(conn)
                self.state = "up"
                hooks, self.hooks = self.hooks, []
                break
        for fn in hooks:
            try:
                fn()
            except Exception as e:
                print(f"[db] after-load step failed: {type(e).__name__}: {e}")

    def _write_loop(self):
        idle_since = time.monotonic()
        while not self.closed:
            with self.lock:
                if not self.queue:
                    self.wake.wait(timeout=1.0)
                batch = list(self.queue)
                self.queue.clear()
            if not batch:
                quiet = time.monotonic() - max(idle_since, self.last_used)
                with self.conn_lock:
                    if self.ephemeral and quiet > IDLE_CLOSE and self.conn is not None:
                        self._drop_conn()            # a test database: give the connection back
                    elif not self.ephemeral and time.monotonic() - idle_since > PING_EVERY:
                        self._conn().execute("SELECT 1")
                        idle_since = time.monotonic()
                continue
            try:
                with self.conn_lock:
                    self._execute(self._conn(), batch)
            except Exception:
                with self.lock:                      # keep the order: this batch, then the rest
                    self.queue.extendleft(reversed(batch))
                raise
            idle_since = time.monotonic()

    def flush(self, timeout=10.0):
        """Wait until queued writes are written (tests, shutdown). True when they were."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                if not self.queue and (self.state != "starting"):
                    break
            time.sleep(0.02)
        with self.conn_lock:                         # the batch in flight, if any
            pass
        with self.lock:
            return not self.queue

    def close(self):
        self.flush(5.0)
        self.closed = True
        with self.lock:
            self.wake.notify_all()
        with self.conn_lock:
            self._drop_conn()

    # ---- the first load -----------------------------------------------------------------------
    def _load(self, conn):
        """Everything kept in RAM, from PostgreSQL. Called with self.lock held, once."""
        docs = defaultdict(dict)
        for store, ident, updated, body in conn.execute(
                "SELECT store, id, extract(epoch FROM updated)::float8, body FROM docs"):
            docs[store][ident] = (updated, dumps(body))
        mem = empty_memory()
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        mem["summary"] = meta.get("summary", "")
        mem["upto"] = int(meta.get("summarized_upto") or 0)
        mem["rows"] = [(i, json.dumps(raw, ensure_ascii=False), ts, role, content) for i, raw, ts, role, content in conn.execute(
            "SELECT id, raw, extract(epoch FROM ts)::float8, role, content FROM messages WHERE id>%s ORDER BY id",
            (mem["upto"],))]
        recent = conn.execute(
            "SELECT id, extract(epoch FROM ts)::float8, role, content FROM messages "
            "WHERE role IN ('user','assistant') AND content<>'' ORDER BY id DESC LIMIT %s", (RECENT_LINES,)).fetchall()
        mem["recent"].extend(reversed(recent))
        mem["facts"] = {i: (ts, text, pinned) for i, ts, text, pinned in conn.execute(
            "SELECT id, extract(epoch FROM ts)::float8, text, pinned FROM facts")}
        mem["max_msg"] = max(mem["max_msg"], conn.execute("SELECT coalesce(max(id),0) FROM messages").fetchone()[0])
        mem["max_fact"] = max(mem["max_fact"], conn.execute("SELECT coalesce(max(id),0) FROM facts").fetchone()[0])
        cut = time.time() - USAGE_RECENT_DAYS * 86400
        row = conn.execute(
            "SELECT count(*), coalesce(sum(input),0), coalesce(sum(output),0), coalesce(sum(cache_write),0), "
            "coalesce(sum(cache_read),0), coalesce(sum(cost),0), count(*) FILTER (WHERE cost IS NULL), "
            "extract(epoch FROM min(ts))::float8, count(covered), coalesce(sum(covered),0), "
            "coalesce(sum(input+output+cache_write+cache_read) FILTER (WHERE covered IS NOT NULL),0) "
            "FROM usage WHERE ts < to_timestamp(%s)", (cut,)).fetchone()
        mem["usage_base"] = [int(row[0]), int(row[1]), int(row[2]), int(row[3]), int(row[4]), float(row[5]),
                             int(row[6]), row[7], int(row[8]), float(row[9]), int(row[10])]
        mem["usage_recent"] = [tuple(r) for r in conn.execute(
            "SELECT extract(epoch FROM ts)::float8, input, output, cache_write, cache_read, cost, covered "
            "FROM usage WHERE ts >= to_timestamp(%s) ORDER BY ts", (cut,))]
        mem["usage_cut"] = cut
        self.docs, self.mem = docs, mem
        self.ready = True
        self.loaded_at = time.time()
        for store in list(self.versions) + list(docs) + ["memory"]:
            self.versions[store] += 1


# ---- one Database per data folder ------------------------------------------------------------
_databases = {}
_registry_lock = threading.Lock()
_ephemeral = []


def database(data_dir=None):
    """The Database for a data folder (Nova's own data/ unless given). Made once per process."""
    folder = Path(data_dir or LIVE_DATA).resolve()
    key = str(folder).lower()
    with _registry_lock:
        db = _databases.get(key)
        if db is None or db.closed:
            base = os.environ.get("NOVA_PG_SCHEMA") or (f"nova_test_{os.getpid()}" if throwaway_pg.testing() else None)
            if folder == LIVE_DATA:
                schema = base or "public"
            else:
                schema = f"{base or 'nova_test'}_{hashlib.sha1(key.encode()).hexdigest()[:10]}"
            if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
                raise ValueError(f"bad schema name {schema!r}")
            ephemeral = schema != "public"
            files = folder
            if (ephemeral or throwaway_pg.testing()) and folder == LIVE_DATA:
                # Her own folder holds the spool she replays into the live database: a test must neither add
                # to it nor replay it into its throwaway schema.
                files = Path(tempfile.mkdtemp(prefix="nova-test-data-"))
                atexit.register(shutil.rmtree, files, ignore_errors=True)
            db = Database(files, throwaway_pg.url() if ephemeral else read_url(), schema, ephemeral=ephemeral)
            _databases[key] = db
            if ephemeral:
                _ephemeral.append(db)
            fresh = True
        else:
            fresh = False
    if fresh:
        # The first look waits for the first load (about 0.2 s; at once when PostgreSQL refuses),
        # so the stores don't read empty just because they were asked a moment too early.
        end = time.monotonic() + WAIT_FOR_LOAD
        while not db.ready and db.state in ("starting", "up") and time.monotonic() < end:
            time.sleep(0.02)
    return db


def forget(data_dir):
    """Close a data folder's Database (tests that reopen a store from nothing)."""
    key = str(Path(data_dir).resolve()).lower()
    with _registry_lock:
        db = _databases.pop(key, None)
    if db:
        db.close()


@atexit.register
def _drop_test_schemas():
    """Throwaway schemas (tests) are removed when the process ends; one that is killed leaves them to
    the next (throwaway_pg.sweep)."""
    if not _ephemeral or psycopg is None:
        return
    try:
        url = throwaway_pg.url()
        if not url or not throwaway_pg.held(url):      # never checked, so nothing of ours is there
            return
        with throwaway_pg.connect(url) as conn:
            for db in _ephemeral:
                db.closed = True
                conn.execute(f'DROP SCHEMA IF EXISTS "{db.schema}" CASCADE')
    except Exception:
        pass


class DocStore:
    """JSON documents by id (one "store" in the docs table), held in RAM as JSON text, so every
    read hands out a fresh copy, as reading them from SQLite did."""

    def __init__(self, data_dir, name):
        self.db = database(data_dir)
        self.name = name

    def put(self, ident, body, updated=None):
        updated = time.time() if updated is None else updated
        text = dumps(body)
        with self.db.lock:
            self.db.docs[self.name][ident] = (updated, text)
            self.db.submit("doc", self.name, ident, updated, text)
            self.db.versions[self.name] += 1
        return body

    def get(self, ident):
        with self.db.lock:
            row = self.db.docs[self.name].get(ident)
        return None if row is None else _body(row[1])

    def all(self, limit=None):
        """(updated, body) pairs, newest first."""
        with self.db.lock:
            rows = sorted(self.db.docs[self.name].values(), key=lambda r: r[0], reverse=True)
        if limit is not None:
            rows = rows[:limit]
        return [(u, _body(t)) for u, t in rows]

    def delete(self, ident):
        with self.db.lock:
            if self.db.docs[self.name].pop(ident, None) is None:
                return False
            self.db.submit("doc_del", self.name, ident)
            self.db.versions[self.name] += 1
        return True

    def stamp(self):
        """Changes whenever this store changes (or is loaded)."""
        with self.db.lock:
            return (self.db.ready, self.db.versions[self.name])


def _body(text):
    return json.loads(text) if isinstance(text, str) else json.loads(json.dumps(text))
