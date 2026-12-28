"""The only PostgreSQL a test, an evaluation or any other throwaway schema may use: the one SPHERE_TEST_PG_URL names.

Until 2026-12-27 a test run took her live connection string and only the schema was throwaway, so every run made
and dropped tables on the live server, and a run that was cut off left them there. Now:
- a process with NOVA_PG_SCHEMA set (tests/__init__.py sets it), and every data folder that is not her own, gets
  SPHERE_TEST_PG_URL or no database at all (the stores then live in RAM), never her connection string (app/db.py);
- refuse_live() turns down an address that could be the live server, before anything connects; hold() then asks the
  server itself, because a tunnel can put the live one behind any port;
- each process holds one advisory lock for as long as it lives, and its schemas carry that lock's number as their
  comment. The next process to start drops the schemas whose lock nobody holds: what a cut-off run left behind.
  Only schemas with that comment are ever dropped.

tests/pg_server.py starts such a server for one run."""
import os
import re
import sys
import threading

try:
    import psycopg
    from psycopg import conninfo
except ImportError:
    psycopg = conninfo = None

ENV = "SPHERE_TEST_PG_URL"
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
LIVE_PORTS = {"5432", "6432"}        # the live server on this PC: direct, and through its pooler
MARK = "nova-test "

_guard = threading.Lock()
_held = {}                           # address -> (connection, lock number)


class LiveDatabase(RuntimeError):
    """The address is, or could be, the live database server."""


def under_unittest():
    """`python -m unittest discover` loads the modules without tests/__init__.py, which sets NOVA_PG_SCHEMA."""
    return getattr(getattr(sys.modules.get("__main__"), "__spec__", None), "name", "") == "unittest.__main__"


def testing():
    return bool(os.environ.get("NOVA_PG_SCHEMA")) or under_unittest()


def refuse_live(address, any_name=False):
    """The address itself when it can only be a throwaway server, else LiveDatabase (which never repeats the
    password). any_name: for a server whose databases have to carry the live names."""
    try:
        parts = conninfo.conninfo_to_dict(address)
    except psycopg.Error:
        raise LiveDatabase(f"{ENV} cannot be read as a PostgreSQL address") from None
    hosts = [str(parts[key]).strip().lower() for key in ("host", "hostaddr") if parts.get(key)]
    port = str(parts.get("port") or "").strip()
    name = str(parts.get("dbname") or "")
    if parts.get("service"):
        why = "it names a service file entry, not a server"
    elif not hosts or any(h not in LOOPBACK for h in hosts):
        why = "a throwaway server listens on this PC (127.0.0.1) only"
    elif not port:
        why = "it names no port, and the default one is the live server's"
    elif not re.fullmatch(r"[0-9]+", port):
        why = "it does not name one port"
    elif str(int(port)) in LIVE_PORTS:
        why = "that port is the live server's"
    elif not any_name and "test" not in name.lower():
        why = "the name of a throwaway database has \"test\" in it"
    else:
        return address
    # A password with an unescaped / or @ ends up in these parts: then none of them is repeated.
    plain = all(re.fullmatch(r"[\w.:-]+", h) for h in hosts) and re.fullmatch(r"[0-9]*", port) and re.fullmatch(r"[\w-]*", name)
    at = f"{','.join(hosts) or '(no host)'}:{port or '(no port)'}/{name or '(no database)'}" if plain else "the address"
    raise LiveDatabase(f"refused {at}: {why}. Tests never run on the live database: name a throwaway server in {ENV}, "
                       "or run them with tests/run_all.py or tests/pg_server.py, which start one")


def url():
    """SPHERE_TEST_PG_URL, None when it is not set. Raises LiveDatabase for one that looks live."""
    address = os.environ.get(ENV)
    return refuse_live(address) if address and psycopg else None


def ask_server(conn):
    """Raises when the server says it is the cluster's: the operator that runs the live one makes this role."""
    if conn.execute("SELECT count(*) FROM pg_roles WHERE rolname = 'streaming_replica'").fetchone()[0]:
        raise LiveDatabase("refused: the server behind this address is the live cluster's")


def connect(address, **kw):
    if "localhost" in address and "hostaddr" not in address:
        kw["hostaddr"] = "127.0.0.1"     # see app/db.py, open_connection
    return psycopg.connect(address, connect_timeout=3, autocommit=True, application_name="nova-test", **kw)


def hold(address):
    """This process's lock number on that server. The first call checks the server, takes the lock and clears
    away what cut-off runs left."""
    with _guard:
        conn, key = _held.get(address, (None, 0))
        if conn is None or conn.closed:
            refuse_live(address)
            conn, key = connect(address), key or int.from_bytes(os.urandom(7), "big")
            try:
                ask_server(conn)
                conn.execute("SELECT pg_advisory_lock(%s)", (key,))
                sweep(conn, key)
            except BaseException:
                conn.close()
                raise
            _held[address] = conn, key
        return key


def held(address):
    """Whether hold() has found this server to be a throwaway one."""
    return address in _held


def _mark(conn, schema):
    """The lock number in a schema's comment; None without one of ours."""
    row = conn.execute("SELECT obj_description(oid, 'pg_namespace') FROM pg_namespace WHERE nspname = %s", (schema,)).fetchone()
    found = re.fullmatch(re.escape(MARK) + r"(\d{1,18})", row[0] or "") if row else None
    return int(found[1]) if found else None


def make_schema(conn, schema, key):
    """The schema with this process's mark. One of the same name that a dead process left is taken over, or a
    later sweep would take it away from under this one; a live process's keeps its mark."""
    with conn.transaction():
        there = conn.execute("SELECT count(*) FROM pg_namespace WHERE nspname = %s", (schema,)).fetchone()[0]
        old = _mark(conn, schema) if there else None
        if there and (old in (None, key) or not conn.execute("SELECT pg_try_advisory_xact_lock(%s)", (old,)).fetchone()[0]):
            return
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        conn.execute(f"COMMENT ON SCHEMA \"{schema}\" IS '{MARK}{int(key)}'")


def sweep(conn, own):
    """Drop the marked schemas whose process is gone (its lock is free). Returns their names."""
    dropped = []
    rows = conn.execute("SELECT nspname FROM pg_namespace "
                        "WHERE obj_description(oid, 'pg_namespace') LIKE %s ORDER BY 1", (MARK + "%",)).fetchall()
    for (schema,) in rows:
        key = _mark(conn, schema)
        if key in (None, own):
            continue
        if conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0]:
            try:
                if _mark(conn, schema) != key:       # taken over or dropped in between
                    continue
                conn.execute('DROP SCHEMA IF EXISTS "{}" CASCADE'.format(schema.replace('"', '""')))
                dropped.append(schema)
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
    return dropped
