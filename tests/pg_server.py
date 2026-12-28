"""A PostgreSQL for one test run: its own temp folder, a free port on 127.0.0.1, gone when the run ends.

    python tests/pg_server.py tests.test_db tests.test_recall     these modules, one process each, against one
    python tests/pg_server.py --run <command>                     one command with SPHERE_TEST_PG_URL set (the push hook);
                                                                  without a PostgreSQL to start it runs all the same
    with server() as url: ...                                     the same from code (tests/run_all.py)

SPHERE_TEST_PG_URL, when set, is used instead and nothing is started. The programs (initdb, postgres, pg_ctl) come
from SPHERE_TEST_PG_BIN, PATH, or the embedded-postgres package of the auth repo beside this one. Without them
server() gives None, and the tests that need a database are skipped.

The server belongs to a small process of its own (--serve) that waits for the end of its input. When the run ends,
or is killed, that pipe closes, and it stops the server and removes the folder. Should that process be killed as
well, the next start does it."""
import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = "SPHERE_TEST_PG_URL"
PREFIX = "nova-test-pg-"
EXE = ".exe" if os.name == "nt" else ""
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}


def binaries():
    """The folder with initdb, postgres and pg_ctl, or None."""
    named = os.environ.get("SPHERE_TEST_PG_BIN")
    on_path = shutil.which("initdb")
    places = [Path(named)] if named else [Path(on_path).resolve().parent] if on_path else []
    git = ROOT / ".git"                      # in a worktree: "gitdir: <main checkout>/.git/worktrees/<name>"
    home = Path(git.read_text().split(":", 1)[1].strip()).parents[2] if git.is_file() else ROOT
    for parent in dict.fromkeys([*ROOT.parents, home.parent]):
        places += parent.glob("auth-spherein-space/node_modules/@embedded-postgres/*/native/bin")
    return next((p for p in places if all((p / (n + EXE)).is_file() for n in ("initdb", "postgres", "pg_ctl"))), None)


def _stop(folder, bin_dir):
    if (folder / "data" / "postmaster.pid").exists():
        subprocess.run([bin_dir / ("pg_ctl" + EXE), "stop", "-D", folder / "data", "-m", "immediate", "-w", "-t", "20"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, **HIDDEN)


def _remove(folder, bin_dir):
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        _stop(folder, bin_dir)
    for _ in range(25):                      # Windows lets go of the files a moment after the server ends
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.2)


def clear_left_over(bin_dir):
    """Servers and folders whose --serve process was killed."""
    import psutil
    for folder in Path(tempfile.gettempdir()).glob(PREFIX + "*"):
        try:
            owner = int((folder / "owner.pid").read_text())
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                if time.time() - folder.stat().st_mtime > 3600:
                    _remove(folder, bin_dir)
            continue
        if not psutil.pid_exists(owner):
            _remove(folder, bin_dir)


def serve():
    import psycopg
    bin_dir = binaries()
    clear_left_over(bin_dir)
    folder = Path(tempfile.mkdtemp(prefix=PREFIX))
    try:
        (folder / "owner.pid").write_text(str(os.getpid()))
        password = secrets.token_hex(12)
        (folder / "password").write_text(password + "\n")
        made = subprocess.run([bin_dir / ("initdb" + EXE), "-D", folder / "data", "-U", "postgres", "-A", "scram-sha-256",
                               f"--pwfile={folder / 'password'}", "--encoding=UTF8", "--locale=C", "--no-sync"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=180, **HIDDEN)
        if made.returncode:
            raise RuntimeError("initdb failed: " + made.stderr[-600:])
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        options = ["listen_addresses=127.0.0.1", "fsync=off", "max_connections=200"]
        if os.name != "nt":
            options.append("unix_socket_directories=")
        log = folder / "server.log"
        with open(log, "wb") as out:
            server_process = subprocess.Popen(
                [bin_dir / ("postgres" + EXE), "-D", folder / "data", "-p", str(port), *(x for o in options for x in ("-c", o))],
                stdin=subprocess.DEVNULL, stdout=out, stderr=out, **HIDDEN)
        address = f"postgresql://postgres:{password}@127.0.0.1:{port}/"
        end = time.monotonic() + 60
        while True:
            try:
                with psycopg.connect(address + "postgres", connect_timeout=3, autocommit=True) as conn:
                    conn.execute("CREATE DATABASE nova_test")
                break
            except psycopg.OperationalError:
                if server_process.poll() is not None or time.monotonic() > end:
                    raise RuntimeError("the server did not start: " + log.read_text(errors="replace")[-600:]) from None
                time.sleep(0.1)
        print(address + "nova_test", flush=True)
        sys.stdin.buffer.read()              # until the run ends, however it ends
    finally:
        _remove(folder, bin_dir)


@contextlib.contextmanager
def server():
    """The address of a throwaway server for the length of the block; None when there is no PostgreSQL to start."""
    given = os.environ.get(ENV)
    if given or not binaries():
        yield given or None
        return
    child = subprocess.Popen([sys.executable, __file__, "--serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, **HIDDEN)
    try:
        address = child.stdout.readline().strip()
        if not address:
            raise RuntimeError("the throwaway PostgreSQL did not start (see above)")
        yield address
    finally:
        child.stdin.close()
        child.wait(90)


def main(modules):
    if not modules:
        print(__doc__)
        return 2
    with server() as address:
        if modules[0] == "--run":
            return subprocess.run(modules[1:], env={**os.environ, **({ENV: address} if address else {})}).returncode
        if not address:
            print("no PostgreSQL to start: set SPHERE_TEST_PG_URL or SPHERE_TEST_PG_BIN")
            return 2
        env = {**os.environ, ENV: address}
        return sum(subprocess.run([sys.executable, "-m", "unittest", m], cwd=ROOT, env=env).returncode != 0 for m in modules)


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        serve()
    else:
        sys.exit(main(sys.argv[1:]))
