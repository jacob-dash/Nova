"""Compares a shadow nova-monitor with Nova's own monitor, look by look (docs/monitor.md, "Trying it").

    python scripts/monitor_compare.py --home <folder> [--live <checkout>] [--port 8785] [--minutes 60]

Read-only: asks both for what they see every 15 s and prints where they disagree on a status, a repair state or which
trouble has been told. A difference counts once it has lasted two rounds (they do not look in the same second). The one
file it writes is the trial home's copy of the other PCs' reports, which only Nova receives."""
import argparse
import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.local_token import TOKEN_FILE  # noqa: E402


def get(url):
    ask = urllib.request.Request(url, headers={"X-Nova-Token": TOKEN_FILE.read_text("utf-8-sig").strip()})
    with urllib.request.urlopen(ask, timeout=20) as r:
        return json.loads(r.read())


def told(file):
    try:
        return {k: v.get("told") for k, v in (json.loads(file.read_text("utf-8")).get("told") or {}).items()}
    except (OSError, ValueError):
        return {}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, required=True)
    p.add_argument("--live", type=Path, default=Path(__file__).resolve().parent.parent)
    p.add_argument("--nova", type=int, default=8777)
    p.add_argument("--port", type=int, default=8785)
    p.add_argument("--minutes", type=float, default=60)
    a = p.parse_args()
    end, open_, seen, rounds, missed, memory, times = time.time() + a.minutes * 60, {}, [], 0, 0, [], {}
    while time.time() < end:
        if a.home.resolve() != a.live.resolve():
            try:
                shutil.copy2(a.live / "data" / "pcs.json", a.home / "data" / "pcs.json")
            except OSError:
                pass
        try:
            hers, its = get(f"http://127.0.0.1:{a.nova}/api/dashboard"), get(f"http://127.0.0.1:{a.port}/api/apps")
            memory.append(get(f"http://127.0.0.1:{a.port}/healthz")["private_mb"])
        except (OSError, ValueError) as e:
            missed += 1
            print(time.strftime("%H:%M:%S"), f"no answer: {type(e).__name__}", flush=True)
            time.sleep(15)
            continue
        rounds += 1
        now = {}
        left, right = ({x["id"]: x for x in side["apps"]} for side in (hers, its))
        for ident in sorted(set(left) | set(right)):
            x, y = left.get(ident), right.get(ident)
            if x is None or y is None:
                now[ident, "listed"] = (bool(x), bool(y))
                continue
            for key in ("status", "detail", "fault"):
                if x.get(key) != y.get(key) and not (key == "detail" and x["status"] == y["status"] == "up"):
                    now[ident, key] = (x.get(key), y.get(key))
            if set(x.get("metrics") or {}) != set(y.get("metrics") or {}) or set(x.get("data") or {}) != set(y.get("data") or {}):
                now[ident, "figures"] = (sorted({*x["metrics"], *x["data"]} - {*y["metrics"], *y["data"]}),
                                         sorted({*y["metrics"], *y["data"]} - {*x["metrics"], *x["data"]}))
            for side, app in ((0, x), (1, y)):
                if app.get("latency_ms") is not None:
                    times.setdefault(ident, ([], []))[side].append(app["latency_ms"])
        hers_told, its_told = told(a.live / "data" / "phone-alerts.json"), told(a.home / "data" / "monitor-shadow" / "phone-alerts.json")
        if hers_told != its_told:
            now["alerts", "told"] = (hers_told, its_told)
        for what, values in now.items():
            count = open_.get(what, (0, None))[0] + 1
            open_[what] = (count, values)
            if count == 2:
                seen.append((time.strftime("%H:%M:%S"), what, values))
                print(time.strftime("%H:%M:%S"), *what, "hers:", values[0], "its:", values[1], flush=True)
        for what in [w for w in open_ if w not in now]:
            if open_[what][0] >= 2:
                print(time.strftime("%H:%M:%S"), *what, "agree again after", open_[what][0], "rounds", flush=True)
            del open_[what]
        time.sleep(15)
    middle = lambda v: sorted(v)[len(v) // 2] if v else None
    print(f"{rounds} rounds, {missed} without an answer, {len(seen)} lasting differences; its private memory "
          f"{min(memory, default=0)} to {max(memory, default=0)} MB")
    slower = {i: (middle(x), middle(y)) for i, (x, y) in times.items() if x and y and abs(middle(x) - middle(y)) > 5}
    print("median response times more than 5 ms apart (hers, its):", slower or "none")
    posts = sorted((a.home / "data" / "monitor-shadow" / "discord" / "outbox").glob("msg-*.json"))
    print(f"{len(posts)} messages it would have sent:")
    for f in posts:
        print("  " + json.loads(f.read_text("utf-8"))["text"].replace("\n", " / ")[:300])


if __name__ == "__main__":
    main()
