"""How big each part of her per-turn prompt is, and the caps that keep it bounded.

Every turn resends the instructions, the tool specs, the changing context (memories, the summary,
skills, the user model) and the unsummarised conversation. A local model has to read all of it
again whenever something early in it changes, so the parts that grow by themselves are capped here:

    "context": {
        "log": true,              one "[context] ..." line per turn in her log (sizes in tokens, ~4 chars each)
        "prompt_facts": 20,       memories put in the prompt: pinned first, then the newest (0 = all);
                                  the rest stay in the notebook and search_memory finds them
        "prompt_fact_chars": 3000,  and at most this many characters of them (0 = no limit)
        "topic_days": 14,         the tidy-up closes open topics untouched this long (0 = never)
        "tidy": true              tidy up after each summary pass (duplicate memories, stale topics)
    }

The conversation summary is held to "summary_words" (400) words: the summary model is asked for
that and anything longer is cut at a sentence before it is saved or shown.

The caps only choose what the prompt shows; the tidy-up is the one place that changes data, and it
deletes only a memory that repeats another (the newer or pinned copy stays) and marks old open
topics done (they stay listed in the Companion panel).
"""
import re
import time

CHARS_PER_TOKEN = 4

# Section headings in system_prompt() -> the names the breakdown reports.
SECTIONS = (
    ("Environment", "clock"),
    ("Things you remember", "memories"),
    ("Summary of your earlier conversations", "summary"),
    ("Unfinished topics", "topics"),
    ("Saved routine names", "routines"),
    ("Your skills", "skills"),
    ("What you have worked out about the user", "user_model"),
)
ORDER = ("instructions", "tools", "memories", "summary", "skills", "user_model", "topics", "routines",
         "clock", "other", "conversation")


def tokens(text) -> int:
    return (len(text or "") + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _options(cfg) -> dict:
    found = (cfg or {}).get("context")
    return found if isinstance(found, dict) else {}


def breakdown(stable, context, rows, tools_chars=0) -> dict:
    """Approximate tokens per part of one request: {"instructions": n, "memories": n, ..., "total": n}."""
    out = {"instructions": tokens(stable), "tools": (int(tools_chars) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN}
    for block in (context or "").split("\n\n## "):
        block = block if block.startswith("## ") else "## " + block
        head = block[3:].split("\n", 1)[0]
        name = next((n for prefix, n in SECTIONS if head.startswith(prefix)), "other")
        out[name] = out.get(name, 0) + tokens(block)
    talk = 0
    for _, m in rows or ():
        content = m.get("content")
        talk += len(content) if isinstance(content, str) else len(str(content or ""))
        for call in m.get("tool_calls") or ():
            talk += len(str(call.get("function") or call))
    out["conversation"] = (talk + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN
    out = {k: v for k, v in out.items() if v or k in ("instructions", "conversation")}
    out["total"] = sum(out.values())
    return out


def line(parts) -> str:
    named = [f"{k} {parts[k]}" for k in ORDER if k in parts]
    return ", ".join(named) + f"; total ~{parts['total']} tok"


def log_on(cfg) -> bool:
    return _options(cfg).get("log", True) is not False


# ------------------------------------------------------------------ caps ----
def cap_summary(text, max_words) -> str:
    """The summary cut to max_words, at the end of a sentence where there is one."""
    text = (text or "").strip()
    max_words = int(max_words or 0)
    if max_words <= 0 or len(text.split()) <= max_words:
        return text
    words = re.findall(r"\S+\s*", text)
    cut = "".join(words[:max_words]).rstrip()
    end = max(cut.rfind(". "), cut.rfind(".\n"), cut.rfind("! "), cut.rfind("? "))
    if cut.endswith((".", "!", "?")):
        return cut
    if end > len(cut) // 2:
        return cut[:end + 1]
    return cut + " ..."


def prompt_facts(facts, cfg) -> list:
    """The memories the prompt shows: every pinned one, then the newest, within the count and
    character caps, in the order memory.facts() gave them (so the prompt only changes when the
    memories do)."""
    opts = _options(cfg)
    most = int(opts.get("prompt_facts", 20) or 0)
    budget = int(opts.get("prompt_fact_chars", 3000) or 0)
    facts = list(facts or [])
    if not most and not budget:
        return facts
    ranked = sorted(facts, key=lambda f: (not f.get("pinned"), -(f.get("ts") or 0), -f["id"]))
    keep, used = set(), 0
    for f in ranked:
        if most and len(keep) >= most:
            break
        size = len(f.get("text") or "") + 8
        if budget and used + size > budget and not f.get("pinned"):
            continue
        keep.add(f["id"])
        used += size
    return [f for f in facts if f["id"] in keep]


# ------------------------------------------------------------------ tidy ----
_STOP = {"the", "a", "an", "is", "are", "was", "of", "to", "and", "user", "user's", "users", "their", "they", "s"}


def _words(text):
    return {w for w in re.findall(r"[a-z0-9']+", (text or "").lower()) if w not in _STOP}


def duplicate_facts(facts, threshold=0.85) -> list:
    """(id to delete, id it repeats) for memories that say the same thing as another one. The pinned
    copy stays, else the newer one."""
    facts = sorted(facts or [], key=lambda f: (bool(f.get("pinned")), f.get("ts") or 0, f["id"]), reverse=True)
    kept, drops = [], []
    for f in facts:
        words = _words(f.get("text"))
        twin = None
        for other, other_words in kept:
            if words and other_words:
                same = len(words & other_words) / len(words | other_words)
                if same >= threshold:
                    twin = other
                    break
        if twin is None:
            kept.append((f, words))
        else:
            drops.append((f["id"], twin["id"]))
    return sorted(drops)


def stale_topics(items, days) -> list:
    """Ids of open topics nobody has touched in `days` days."""
    days = float(days or 0)
    if days <= 0:
        return []
    cutoff = time.time() - days * 86400
    return [i["id"] for i in items or () if i.get("state") == "open" and (i.get("updated") or 0) < cutoff]


def tidy(memory, companion, cfg, apply=False) -> dict:
    """Find (and with apply, remove) duplicate memories and close stale topics."""
    opts = _options(cfg)
    drops = duplicate_facts(memory.facts())
    topics = companion.list("thread", 500)
    stale = stale_topics(topics, opts.get("topic_days", 14))
    texts = {f["id"]: f["text"] for f in memory.facts()}
    report = {
        "duplicate_memories": [{"id": a, "text": texts.get(a, ""), "kept": b} for a, b in drops],
        "stale_topics": [{"id": t["id"], "title": t.get("title", "")} for t in topics if t["id"] in stale],
        "applied": bool(apply),
    }
    if apply:
        for a, _ in drops:
            memory.delete_fact(a)
        for t in topics:
            if t["id"] in stale:
                companion.put("thread", dict(t, state="done"))
    return report
