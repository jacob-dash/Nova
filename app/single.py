"""One Nova at a time.

uvicorn opens its port with SO_REUSEADDR. On Windows that option lets a second
process listen on the very same port (checked 2026-12-09: two processes, both
"listening" on one loopback port), so a second copy started while one was
running came up as well, and both ran the agent watcher, the phone alerts, the
repair jobs and the Discord outbox.

claim() opens the port so that it is hers alone, and server.py calls it before
it imports anything that opens her data. The socket it returns is the one
uvicorn then serves on. A copy that cannot have the port says so and exits.

Only the standard library is used here, on purpose: this runs first."""
import json
import socket
import sys
from pathlib import Path

TAKEN = 2   # exit code of a copy that found her port in use


def claim(host: str, port: int) -> socket.socket:
    """A bound socket on host:port that no other process can share. Raises OSError when it is in use."""
    door = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):   # Windows: nobody else may bind this port, whatever they ask for
            door.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:   # elsewhere SO_REUSEADDR only skips the wait after a restart; two listeners are still refused
            door.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        door.bind((host, port))
    except BaseException:
        door.close()
        raise
    # Left non-inheritable (Python's default): a child process that outlived her
    # would otherwise keep the port and block her next start.
    return door


def claim_or_exit(config_file: Path) -> socket.socket:
    """Her main port from config.json, or the end of this process with a plain message."""
    try:
        cfg = json.loads(Path(config_file).read_text(encoding="utf-8-sig"))
        host, port = str(cfg["host"]).strip(), int(cfg["port"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"config.json could not be read for the address to listen on: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        sys.exit(1)
    try:
        return claim(host, port)
    except OSError as e:
        print(f"Port {port} on {host} is already in use ({e}). Nova is probably running already; "
              "this second copy is stopping without touching anything.", file=sys.stderr, flush=True)
        sys.exit(TAKEN)
