"""Run every test suite and print one line per suite.

    %LOCALAPPDATA%\\waifu\\venv\\Scripts\\python.exe tests\\run_all.py
    ... tests\\run_all.py voice llm          only suites whose name contains a word
    ... tests\\run_all.py --no-rust          skip `cargo test` in discord/
    ... tests\\run_all.py -v                 print the output of passing suites too
    ... tests\\run_all.py --list             name the suites and stop

Python suites run one module per process (several modules register the same
tools at import, so `unittest discover` in one process clashes), a few at a
time. Node suites run with `node --test`, the Rust bridge with `cargo test`,
and "lint" is `ruff check` (pyproject.toml) when ruff is installed
(requirements-dev.txt). Exit code is the number of failed suites.

The Python suites get a throwaway PostgreSQL (pg_server.py), or the one
SPHERE_TEST_PG_URL names; never the live server.
"""
import concurrent.futures
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pg_server

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
TIMEOUT = 600


def suites(words, rust):
    found = []
    if importlib.util.find_spec("ruff"):
        found.append(("lint", [sys.executable, "-m", "ruff", "check", "--quiet"], ROOT))
    for path in sorted(TESTS.glob("test_*.py")):
        found.append((path.stem, [sys.executable, "-m", "unittest", f"tests.{path.stem}"], ROOT))
    node = shutil.which("node")
    for path in sorted(TESTS.glob("*.test.mjs")):
        if node:
            found.append((path.name, [node, "--test", str(path)], ROOT))
    if rust and shutil.which("cargo") and (ROOT / "discord" / "Cargo.toml").exists():
        found.append(("cargo test (discord)", ["cargo", "test", "--quiet"], ROOT / "discord"))
    if words:
        found = [s for s in found if any(w.lower() in s[0].lower() for w in words)]
    return found


def run(suite):
    name, command, cwd = suite
    started = time.monotonic()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=TIMEOUT)
        code, output = done.returncode, (done.stdout or "") + (done.stderr or "")
    except subprocess.TimeoutExpired as error:
        code = -1
        output = f"timed out after {TIMEOUT} s\n{error.stdout or ''}{error.stderr or ''}"
    return name, code, time.monotonic() - started, output


def main():
    # A failing suite's output can hold any character; printed to a pipe or a
    # file under cp1252, one arrow used to crash the runner itself.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = sys.argv[1:]
    verbose = "-v" in args
    rust = "--no-rust" not in args
    words = [a for a in args if not a.startswith("-")]
    todo = suites(words, rust)
    if not todo:
        print("no suites match")
        return 1
    if "--list" in args:
        print("\n".join(name for name, _, _ in todo))
        return 0
    if not any(name.startswith("test_") for name, _, _ in todo):
        return play(todo, verbose)
    with pg_server.server() as address:
        if address:
            os.environ[pg_server.ENV] = address
        else:
            print(f"no throwaway PostgreSQL to start ({pg_server.ENV}, SPHERE_TEST_PG_BIN): the tests that need one are skipped")
        return play(todo, verbose)


def play(todo, verbose):
    started = time.monotonic()
    failed = []
    workers = max(2, min(6, (os.cpu_count() or 4) // 2))
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for name, code, seconds, output in pool.map(run, todo):
            print(f"{'ok  ' if code == 0 else 'FAIL'}  {seconds:6.1f}s  {name}", flush=True)
            if code != 0:
                failed.append(name)
            if code != 0 or verbose:
                print("\n".join("      " + line for line in output.strip().splitlines()[-60:]), flush=True)
    print(f"\n{len(todo) - len(failed)} of {len(todo)} suites passed in "
          f"{time.monotonic() - started:.0f} s" + (f"; failed: {', '.join(failed)}" if failed else ""))
    return len(failed)


if __name__ == "__main__":
    sys.exit(main())
