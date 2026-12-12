"""A verification ledger kept in the repo (verify/ledger.tsv), so it travels
with every branch. Each row is one promise about the code, the command that
checks it, and a hash of the files it covers. When those files change the row
goes stale until someone reads the change, runs the check and syncs the row.

Columns (tab-separated, one header line):
    id  kind  property  covers  command  covers_hash  ran_hash  result  checked_at  note
- kind: test, invariant, property, ui or waived (a waived row needs a note saying why)
- covers: paths or globs relative to the repo, separated by ';'
- covers_hash: the hash the row was last synced at; ran_hash: the hash of its last run
- result: pass, fail or '' (never run)

Status of a row, first match wins:
    broken     its last run failed
    stale      a covered file changed (or vanished) since the row was synced
    unchecked  never run, or run on code other than what it was synced to
    waived     kind waived (with a note)
    holds      synced, and the last run passed on exactly the covered code

The hash is the first 16 hex digits of SHA-256 over each covered file, sorted
by path, as "path\\0content\\0", with CRLF turned into LF (a Windows checkout
and a Linux one hash the same).

    python -m app.ledger status [--repo DIR]          exit 1 when any row is not holds/waived
    python -m app.ledger run [ID ...] [--repo DIR]     run rows' commands, record result and ran_hash
    python -m app.ledger sync ID --note "what you read" [--repo DIR]
    python -m app.ledger add ID KIND "property" "covers" "command" [--repo DIR]

`run` executes the command column through the shell, in the repo folder. The
ledger is a file in the repo, so anyone who can commit can put a command
there: read it before running it. `run` refuses while verify/ledger.tsv has
changes git has not committed, unless --yes. Nova itself never runs ledger
commands: her finish step only reads the status (app/evidence.py).
Every run, sync and add is appended to verify/history.tsv."""
import argparse
import glob
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

COLUMNS = ["id", "kind", "property", "covers", "command", "covers_hash", "ran_hash", "result", "checked_at", "note"]
HISTORY = ["ts", "id", "event", "hash", "result", "note"]
KINDS = {"test", "invariant", "property", "ui", "waived"}
OK = {"holds", "waived"}
RUN_SECONDS = 900
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def ledger_path(repo):
    return Path(repo) / "verify" / "ledger.tsv"


def _cell(value):
    return " ".join(str(value or "").replace("\t", " ").split())


def load(repo):
    """The rows of repo's ledger (a list of dicts), or [] when it has none."""
    path = ledger_path(repo)
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].split("\t") != COLUMNS:
        raise ValueError(f"{path} does not start with the ledger header: {' '.join(COLUMNS)}")
    rows = []
    for number, line in enumerate(lines[1:], 2):
        if not line.strip() or line.startswith("#"):
            continue
        cells = line.split("\t")
        if len(cells) != len(COLUMNS):
            raise ValueError(f"{path} line {number} has {len(cells)} cells, not {len(COLUMNS)}")
        rows.append(dict(zip(COLUMNS, cells)))
    return rows


def save(repo, rows):
    path = ledger_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\t".join(COLUMNS) + "\n" + "".join("\t".join(_cell(r.get(c)) for c in COLUMNS) + "\n" for r in rows)
    temp = path.with_suffix(".tsv.tmp")
    temp.write_bytes(text.encode("utf-8"))
    os.replace(temp, path)


def history(repo, row_id, event, digest="", result="", note=""):
    path = Path(repo) / "verify" / "history.tsv"
    new = not path.exists()
    with path.open("a", encoding="utf-8", newline="\n") as f:
        if new:
            f.write("\t".join(HISTORY) + "\n")
        f.write("\t".join(_cell(v) for v in (time.strftime("%Y-%m-%dT%H:%M:%S"), row_id, event, digest, result, note)) + "\n")


def covered_files(repo, covers):
    """Repo-relative POSIX paths the covers column names, sorted; and the patterns that matched nothing."""
    repo = Path(repo).resolve()
    found, missing = set(), []
    for pattern in [p.strip() for p in str(covers).split(";") if p.strip()]:
        if os.path.isabs(pattern) or ".." in Path(pattern).parts:
            raise ValueError(f"covers must stay inside the repo: {pattern}")
        hits = [Path(h) for h in glob.glob(str(repo / pattern), recursive=True)]
        hits = [h for h in hits if h.is_file() and "__pycache__" not in h.parts]
        if not hits:
            missing.append(pattern)
        found |= {h.resolve().relative_to(repo).as_posix() for h in hits}
    return sorted(found), missing


def digest(repo, covers):
    """The covers hash, or '' when any pattern matches no file."""
    files, missing = covered_files(repo, covers)
    if missing or not files:
        return ""
    h = hashlib.sha256()
    for rel in files:
        h.update(rel.encode("utf-8") + b"\0" + (Path(repo) / rel).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()[:16]


def row_status(repo, row):
    """(status, why) for one row."""
    if row["kind"] == "waived":
        return ("waived", row["note"] or "waived") if row["note"] else ("broken", "waived without a note saying why")
    if row["result"] == "fail":
        return "broken", "its last run failed"
    now = digest(repo, row["covers"])
    if not now:
        return "stale", "a covered file is missing"
    if row["covers_hash"] and now != row["covers_hash"]:
        return "stale", "the covered code changed after the last sync"
    if row["result"] != "pass" or not row["covers_hash"] or row["ran_hash"] != row["covers_hash"]:
        return "unchecked", "not run and synced on this code yet"
    return "holds", "synced, and the last run passed on this code"


def status(repo):
    """[{id, kind, property, status, why}] for every row; [] when the repo has no ledger."""
    return [dict(id=r["id"], kind=r["kind"], property=r["property"], covers=r["covers"],
                 **dict(zip(("status", "why"), row_status(repo, r)))) for r in load(repo)]


def _dirty(repo):
    try:
        out = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--", "verify/ledger.tsv"],
                             capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return True
    return out.returncode != 0 or bool(out.stdout.strip())


def run(repo, ids=(), yes=False, seconds=RUN_SECONDS, echo=print):
    """Run the rows' commands; record result and ran_hash. Returns [(id, result)]."""
    repo = Path(repo).resolve()
    if not yes and _dirty(repo):
        raise ValueError("verify/ledger.tsv has changes git has not committed (or is not in git). Read its "
                         "command column, then run again with --yes.")
    rows = load(repo)
    wanted = set(ids)
    unknown = wanted - {r["id"] for r in rows}
    if unknown:
        raise ValueError(f"No ledger row called {', '.join(sorted(unknown))}")
    done = []
    for row in rows:
        if (wanted and row["id"] not in wanted) or row["kind"] == "waived":
            continue
        before = digest(repo, row["covers"])
        echo(f"run {row['id']}: {row['command']}")
        try:
            child = subprocess.run(row["command"], shell=True, cwd=repo, capture_output=True, timeout=seconds,
                                   stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            passed = child.returncode == 0
            tail = (child.stdout + b"\n" + child.stderr).decode("utf-8", "replace").strip()[-600:]
        except subprocess.TimeoutExpired:
            passed, tail = False, f"over {seconds} s"
        after = digest(repo, row["covers"])
        if before != after:
            passed, tail = False, "the covered files changed while the check ran"
        row.update(result="pass" if passed else "fail", ran_hash=after if passed else row["ran_hash"],
                   checked_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
        history(repo, row["id"], "run", after, row["result"], "" if passed else tail.splitlines()[-1][:200] if tail else "")
        echo(f"  {row['result']}" + ("" if passed else f": {tail[-300:]}"))
        done.append((row["id"], row["result"]))
    save(repo, rows)
    return done


def sync(repo, row_id, note):
    """Mark a row as checked on the current code: only when its last run passed on exactly this code."""
    if len(_cell(note)) < 10:
        raise ValueError("Say what you read in the change (--note, at least 10 characters)")
    rows = load(repo)
    row = next((r for r in rows if r["id"] == row_id), None)
    if row is None:
        raise ValueError(f"No ledger row called {row_id}")
    now = digest(repo, row["covers"])
    if row["result"] != "pass" or not now or row["ran_hash"] != now:
        raise ValueError(f"{row_id} has not passed a run on the current code: run it first")
    row.update(covers_hash=now, note=_cell(note)[:300])
    save(repo, rows)
    history(repo, row_id, "sync", now, "pass", note)
    return row


def add(repo, row_id, kind, prop, covers, command, note=""):
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(sorted(KINDS))}")
    rows = load(repo)
    if any(r["id"] == row_id for r in rows):
        raise ValueError(f"There is already a row called {row_id}")
    files, missing = covered_files(repo, covers)
    if missing:
        raise ValueError(f"covers matches no file: {', '.join(missing)}")
    if kind == "waived" and len(_cell(note)) < 10:
        raise ValueError("A waived row needs a note saying why")
    rows.append(dict(id=row_id, kind=kind, property=prop, covers=covers, command=command if kind != "waived" else "",
                     covers_hash="", ran_hash="", result="", checked_at="", note=note))
    save(repo, rows)
    history(repo, row_id, "add", "", "", f"{len(files)} files")
    return rows[-1]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.ledger", description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=["status", "run", "sync", "add"])
    parser.add_argument("args", nargs="*")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--note", default="")
    parser.add_argument("--yes", action="store_true")
    a = parser.parse_args(argv)
    try:
        if a.action == "status":
            rows = status(a.repo)
            for r in rows:
                print(f"{r['status']:<10} {r['id']}  {r['why']}")
            if not rows:
                print("no ledger rows (verify/ledger.tsv)")
            return 0 if all(r["status"] in OK for r in rows) else 1
        if a.action == "run":
            results = run(a.repo, a.args, yes=a.yes)
            return 0 if all(res == "pass" for _, res in results) else 1
        if a.action == "sync":
            if len(a.args) != 1:
                raise ValueError("sync takes one row id")
            sync(a.repo, a.args[0], a.note)
            print(f"synced {a.args[0]}")
            return 0
        if len(a.args) != 5:
            raise ValueError('add takes ID KIND "property" "covers" "command"')
        add(a.repo, *a.args, note=a.note)
        print(f"added {a.args[0]}")
        return 0
    except ValueError as exc:
        print(f"ledger: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
