"""Quick lookups for the Discord bridge's ! commands (see bridge.mjs).

The bridge runs this once per command, with Nova's own Python, and posts what
it prints in the owner's DM. Nothing goes through the language model: each
lookup reads the same source Nova's tools read, with the same code, so the
answer is the plain numbers, at once, and costs nothing.

    lookup.py market [SYMBOL] [RANGE]   the Market Wall (plugins/market_wall.py)
    lookup.py calendar [DAYS] [START]   the calendar (plugins/mailspring.py)
    lookup.py news [words...]           NewsMap's events (app/newsmap.py)
    lookup.py anime [words...]          next episodes from the AniList account
                                        connected in NewsMap (app/newsmap.py)

Everything here is read-only. Whatever goes wrong is printed as one plain line
for the DM, never a traceback."""
import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import newsmap, toolkit  # noqa: E402

NEWS_SHOWN = 8
WATCHING = ("CURRENT", "REPEATING")


def plugin(name):
    """One of Nova's plugins, loaded alone (the rest are never imported)."""
    spec = importlib.util.spec_from_file_location(f"nova_plugin_{name}", ROOT / "plugins" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def market(args):
    symbol = args[0].upper().lstrip("$") if args else ""
    span = args[1].upper() if len(args) > 1 else "1D"
    text = await plugin("market_wall").market_wall({"symbol": symbol, "range": span}, toolkit.ctx)
    # Written for Nova, who can go and search; in the DM there is nobody to.
    return text.replace(" Look the symbol up on the web instead.", "")


async def calendar(args):
    asked = {"days": int(args[0]) if args else 1}
    if len(args) > 1:
        asked["start"] = args[1]
    text = await asyncio.to_thread(plugin("mailspring").check_calendar, asked, toolkit.ctx)
    lines = text.splitlines()
    if lines and lines[0].startswith("[Read from"):   # a note for the model, not for the owner
        lines = lines[1:]
    return "\n".join(lines)


async def news(args):
    query = " ".join(args)
    lines = (await newsmap.news(toolkit.ctx.cfg, query)).splitlines()
    events = [line for line in lines if line.startswith("- ")]
    if not events:
        return "\n".join(lines)
    out = [lines[0], *events[:NEWS_SHOWN]]
    if len(events) > NEWS_SHOWN:
        out.append(f"(Showing the top {NEWS_SHOWN}. `!news <words>` narrows it down.)")
    return "\n".join(out)


async def anime(args):
    terms = [a.lower() for a in args]
    lists = await newsmap._anime_lists(toolkit.ctx.cfg)
    entries = [e for l in lists for e in l.get("entries") or [] if e.get("media")]
    if terms:   # a title: anything on the list, whatever its status
        def title_text(e):
            return " ".join(str(v or "") for v in e["media"]["title"].values()).lower()
        entries = [e for e in entries if all(t in title_text(e) for t in terms)]
        if not entries:
            return f"Nothing on the anime list matches '{' '.join(args)}'."
    else:
        entries = [e for e in entries if e.get("status") in WATCHING]
        if not entries:
            return "Nothing on the anime list is marked as watching."
    seen = set()
    entries = [e for e in entries if not (id(e["media"]) in seen or seen.add(id(e["media"])))]

    def name(e):
        title = e["media"]["title"]
        return title.get("english") or title.get("romaji") or title.get("native") or "?"

    airing = sorted((e for e in entries if e["media"].get("nextAiringEpisode")),
                    key=lambda e: e["media"]["nextAiringEpisode"]["airingAt"])
    rest = [e for e in entries if not e["media"].get("nextAiringEpisode")]
    out = []
    if airing:
        out.append("**Next episodes**" + ("" if terms else " for what you're watching") + ", soonest first:")
        for e in airing:
            upcoming = e["media"]["nextAiringEpisode"]
            at, seen_to = int(upcoming["airingAt"]), e.get("progress") or 0
            # Discord shows <t:...> in the reader's own time zone.
            line = f"- **{name(e)}**: episode {upcoming['episode']} <t:{at}:F> (<t:{at}:R>)"
            behind = upcoming["episode"] - 1 - seen_to
            if behind > 0:
                line += f". You're on {seen_to}, {behind} behind"
            out.append(line)
    if rest and airing and not terms:   # the question was what is coming, so only count the rest
        out.append(f"{len(rest)} more on your watching list have no episode scheduled. `!anime <title>` looks one up.")
    elif rest:
        quiet = []
        for e in rest[:15]:
            state = {"FINISHED": "finished airing", "NOT_YET_RELEASED": "not out yet"}.get(e["media"].get("status"), "no date announced")
            quiet.append(f"{name(e)} ({state}, you're on {e.get('progress') or 0} of {e['media'].get('episodes') or '?'})")
        more = f", and {len(rest) - 15} more" if len(rest) > 15 else ""
        out.append(("No episode scheduled: " if airing else "Nothing here has an episode scheduled: ") + "; ".join(quiet) + more + ".")
    return "\n".join(out)


LOOKUPS = {"market": market, "calendar": calendar, "news": news, "anime": anime}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    what, args = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    if what not in LOOKUPS:
        print(f"Unknown lookup '{what}'.")
        return
    try:
        toolkit.ctx.cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        toolkit.ctx.cfg = {}
    toolkit.ctx.data_dir = ROOT / "data"
    try:
        started = time.time()
        print(asyncio.run(LOOKUPS[what](args)) or "(nothing)")
        print(f"{what}: {time.time() - started:.1f}s", file=sys.stderr)
    except Exception as e:   # one plain line in the DM, whatever broke
        print(str(e) if isinstance(e, RuntimeError) else f"That lookup failed ({type(e).__name__}: {e}).")


if __name__ == "__main__":
    main()
