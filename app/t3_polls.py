"""Discord polls for what T3 Code threads wait on, so it can be answered from a phone.

When a thread waits on the user (an approval card or a question card in T3 Code),
this module asks the same thing in the owner's Discord DM as a poll
(app/discord_polls.py, posted by the bridge, discord/src/polls.rs):

    an approval            one poll: approve / approve for the session / decline ...
    a question             one poll with its choices; where several are allowed,
                           the numbers are ticked and the check mark sends them
    several questions      one poll each; the request is answered when the last
                           one has its choice

The owner's reaction comes back from the bridge as a file in
data/discord/polls/answers/, and is passed to t3_live.respond() with the
request's ref: the same path t3_answer takes, so a choice never lands on a
request other than the one the poll showed. Nothing is ever answered for the
owner: these polls have no default and no time limit.

What cannot be a poll (a question with no choices, or with more than a poll
has numbers for) is asked as a post to reply to, its choices numbered; the
reply reaches Nova, who answers with t3_answer. Only-the-user requests (a
secret, a sign-in link) get neither.

look() compares what waits now (t3_live.waiting) with what was asked already
(data/t3_polls.json, by request ref), so a request that waited before Nova
started gets its poll too and none gets two. A request that is gone (answered
in T3 Code, or its thread moved on) has its remaining polls withdrawn: the
bridge deletes those posts.

"discord_request_polls" in config.json: "always" (the default), "away" (only
while nobody is at the desk) or false. The loop is in plugins/t3_actions.py.

Titles, questions and choices are agents' text: shown to the owner, never
read as orders."""
import json
import os
import time
from pathlib import Path

from . import discord_outbox, discord_polls, t3_live

LOOK_EVERY = 30            # seconds between looks at what waits
TICK = 5                   # seconds between looks for the owner's choices
REPLY_GRACE = 60           # a request that cannot be a poll: the agent watcher's "Needs you" post gets this long to come first
POST_WAIT = 90             # a poll the bridge has not posted by then is not going to be (bridge.mjs has no polls)
GIVE_UP = 600              # a choice that cannot be passed to T3 Code for this long is given up on
KEEP_NOTED = 7 * 86400
DEFAULT_OFFER = ["accept", "acceptForSession", "decline"]   # an approval that lists no choices of its own

_hint = {"pending": None, "at": 0.0}   # what the agent watcher's last thread list said


# ------------------------------------------------------------------ state ----
def _path(data_dir) -> Path:
    return Path(data_dir) / "t3_polls.json"


def load(data_dir) -> dict:
    try:
        state = json.loads(_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    state.setdefault("requests", {})
    state.setdefault("noted", {})
    return state


def _save(data_dir, state) -> None:
    file = _path(data_dir)
    file.parent.mkdir(parents=True, exist_ok=True)
    scratch = file.with_suffix(".tmp")
    scratch.write_text(json.dumps(state), encoding="utf-8")
    os.replace(scratch, file)


def noted(data_dir, ref: str) -> None:
    """The agent watcher posted its own "Needs you" for this request (plugins/agent_watch.py),
    so the numbered post to reply to is not sent a second time."""
    state = load(data_dir)
    state["noted"][str(ref)] = time.time()
    _save(data_dir, state)


def hint(threads) -> None:
    """From the agent watcher's thread list: how many threads wait on the user, when the list
    says so (rows from the pushed table do). look() is skipped while that is none."""
    rows = list(threads or [])
    known = bool(rows) and all("pendingRequestCount" in t for t in rows)
    _hint.update(pending=sum(1 for t in rows if t.get("pendingRequestCount")) if known else None, at=time.time())


def due(data_dir) -> bool:
    """Whether a look is worth a connection to T3 Code: something was asked and is still
    open, or a thread waits, or nobody can say."""
    if _hint["pending"] is None or time.time() - _hint["at"] > 120 or _hint["pending"]:
        return True
    return bool(load(data_dir)["requests"])


def _unposted(file: Path) -> bool:
    """Still queued: the bridge writes "posted" into a poll's file once it is in the DM, and
    removes the file once it is answered."""
    try:
        return not json.loads(file.read_text(encoding="utf-8")).get("posted")
    except (OSError, ValueError, AttributeError):
        return False


# ---------------------------------------------------------------- planning ----
def _head(w: dict) -> str:
    return f'"{w["title"]}"' + (f' in {w["project"]}' if w.get("project") else "")


def plan(w: dict) -> list[dict] | None:
    """The polls for one waiting request, each {"key", "question", "context", "options",
    "multi", and for an approval "decisions", for a question "qid"}. The key is short
    ("q2"): T3 Code's own question ids are often the whole question, too long for one. None when it cannot be asked by poll and goes
    out as a post to reply to; [] when only the user can answer it, in T3 Code."""
    if w.get("user_only"):
        return []
    if w["kind"] == "approval":
        offered = [o["decision"] for o in w.get("options") or [] if o.get("decision") in t3_live.CHOICES] or DEFAULT_OFFER
        if not 2 <= len(offered) <= discord_polls.MOST_OPTIONS:
            return None
        what = t3_live.KIND_WORDS.get(w.get("request_kind"), "do something")
        context = "\n".join(x for x in (w.get("prompt") or "", f"Reason given: {w['reason']}" if w.get("reason") else "") if x)
        return [{"key": "decision", "question": f"{_head(w)} wants to {what}. Allow it?", "context": context,
                 "options": [t3_live.CHOICES[d].capitalize() for d in offered], "decisions": offered, "multi": False}]
    questions = w.get("questions") or []
    if not questions:
        return None
    polls = []
    for n, q in enumerate(questions, 1):
        options = [str(o).strip() for o in q.get("options") or []]
        if (not q.get("id") or not str(q.get("question") or "").strip() or not all(options)
                or not 2 <= len(options) <= discord_polls.MOST_OPTIONS or len({o.lower() for o in options}) != len(options)):
            return None   # one question that cannot be a poll: the whole request is answered by a reply
        context = f"{_head(w)} asks"
        if len(questions) > 1:
            context += f" (question {n} of {len(questions)})"
        if q.get("header"):
            context += f": {q['header']}"
        polls.append({"key": f"q{n}", "qid": str(q["id"]), "question": q["question"], "context": context,
                      "options": options, "multi": bool(q.get("multi")),
                      "label": str(q.get("header") or "").strip() or str(q["question"])[:80]})
    return polls


def reply_text(w: dict) -> str:
    """The post for a request that cannot be a poll: what it asks, choices numbered, answered by a reply."""
    lines = [f"**Needs you:** {w['title']}"]
    if w["kind"] == "question":
        lines.append(f"{_head(w)} asks:")
        many = len(w.get("questions") or []) > 1
        for n, q in enumerate(w.get("questions") or [{"question": "(its question could not be read)"}], 1):
            lines.append(f"> {f'Question {n}: ' if many else ''}{q.get('question')}"
                         + (" (several allowed)" if q.get("multi") and q.get("options") else ""))
            lines.extend(f"> {m}. {label}" for m, label in enumerate(q.get("options") or [], 1))
        if many:
            lines.append("Reply to this message with an answer for each question: a choice's number or your own words "
                         "(for example `1: 2, 2: your words`). **decline** dismisses it.")
        else:
            lines.append("Reply to this message with the number of your choice or with your own words. **decline** dismisses it.")
    else:
        lines.append("> " + t3_live.describe(w, refs=False).replace("\n", "\n> "))
        lines.append("Reply **approve** or **decline** (with what it should do instead, if you like).")
    lines.append(f"(thread `{w['thread']}`, ref `{w['ref']}`)")
    return "\n".join(lines)


# ----------------------------------------------------------------- looking ----
async def look(data_dir, new: bool = True) -> dict:
    """One look at what waits: ask what was not asked yet, take back what nobody waits on
    any more. `new` False (the owner is at the desk and polls are for when they are away)
    asks nothing new. Returns what it did, {"asked": [...], "withdrawn": [...], "posts": n}."""
    waiting = await t3_live.waiting()   # raises when T3 Code cannot say: then nothing is touched
    now = time.time()
    state = load(data_dir)
    requests, did = state["requests"], {"asked": [], "withdrawn": [], "posts": 0}
    live = {w["ref"]: w for w in waiting}
    for ref, w in live.items():
        entry = requests.get(ref)
        if entry is None:
            if not new or not w.get("read"):
                continue   # not now, or only its thread row could be read this time: next look
            polls = plan(w)
            entry = {"thread": w["thread"], "title": w["title"], "kind": w["kind"], "at": now, "polls": {}, "answers": {}}
            if polls:
                try:
                    for p in polls:
                        made = discord_polls.ask(p["question"], p["options"], default=0, thread=w["thread"], context=p["context"],
                                                 data_dir=data_dir, ref=ref, key=p["key"], multi=p["multi"])
                        entry["polls"][p["key"]] = {"id": made["id"], "file": made["file"].name, "options": p["options"],
                                                    "multi": p["multi"], "decisions": p.get("decisions"), "qid": p.get("qid"),
                                                    "label": p.get("label") or p["question"][:80]}
                except (ValueError, OSError) as e:
                    print(f"[t3 polls] no poll for request {ref}: {e}")
                    for made in entry["polls"].values():
                        discord_polls.withdraw(discord_polls.folder(data_dir) / made["file"])
                    entry["polls"], polls = {}, None
            entry["mode"] = "polls" if polls else "none" if polls == [] else "reply"
            requests[ref] = entry
            if entry["mode"] == "polls":
                did["asked"].append(ref)
        if entry["mode"] == "polls" and not entry.get("done"):
            failed = discord_polls.folder(data_dir) / "failed"
            refused = any((failed / made["file"]).exists() for made in entry["polls"].values())
            if refused or (now - entry["at"] >= POST_WAIT and not entry["answers"] and all(
                    _unposted(discord_polls.folder(data_dir) / made["file"]) for made in entry["polls"].values())):
                # The bridge would not post one of its polls (an older bridge, or Discord refused the text),
                # or none that posts polls is running: the request is asked as a post to reply to instead, at once.
                print(f"[t3 polls] the bridge {'refused' if refused else 'did not post'} a poll for request {ref}; asking by a post to reply to")
                for made in entry["polls"].values():
                    discord_polls.withdraw(discord_polls.folder(data_dir) / made["file"])
                entry.update(mode="reply", polls={}, answers={}, at=now - REPLY_GRACE)
        if entry["mode"] == "reply" and not entry.get("posted") and now - entry["at"] >= REPLY_GRACE:
            entry["posted"] = True
            if ref not in state["noted"] and discord_outbox.post(reply_text(w), kind="t3-needs-you", data_dir=data_dir):
                did["posts"] += 1
    for ref in [r for r in requests if r not in live]:
        entry = requests.pop(ref)
        for key, made in entry.get("polls", {}).items():
            if key not in entry.get("answers", {}) and discord_polls.withdraw(discord_polls.folder(data_dir) / made["file"]):
                did["withdrawn"].append(made["id"])
    state["noted"] = {r: at for r, at in state["noted"].items() if now - at < KEEP_NOTED}
    _save(data_dir, state)
    return did


# --------------------------------------------------------------- answering ----
def _take(data_dir) -> None:
    """Note the choices the bridge left, each against the poll it belongs to."""
    files = discord_polls.answers(data_dir)
    if not files:
        return
    state = load(data_dir)
    for file, a in files:
        entry = state["requests"].get(str(a.get("ref") or ""))
        made = (entry or {}).get("polls", {}).get(str(a.get("key") or ""))
        picks = a.get("picks") if isinstance(a.get("picks"), list) else []
        ok = (made and made["id"] == a.get("poll") and a.get("how") == "reaction" and picks and not entry.get("done")
              and all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(made["options"]) for n in picks)
              and (made["multi"] or len(picks) == 1))
        if ok and a["key"] not in entry["answers"]:
            entry["answers"][a["key"]] = sorted(set(picks))
            entry.setdefault("chosen_at", time.time())
        elif not ok:
            print(f"[t3 polls] a choice for poll {str(a.get('poll'))[:12]} matches nothing asked; dropped")
            if entry is None and a.get("how") == "reaction":
                discord_outbox.post(f"Poll {str(a.get('poll'))[:12]}: that request is not waiting any more (answered already, "
                                    "or its thread moved on). Nothing was sent.", kind="t3-poll", data_dir=data_dir)
        try:
            file.unlink()
        except OSError:
            pass
    _save(data_dir, state)


def _answer_for(entry: dict):
    """(decision, answer) for t3_live.respond from the entry's choices."""
    if entry["kind"] == "approval":
        made = entry["polls"]["decision"]
        return made["decisions"][entry["answers"]["decision"][0] - 1], None
    answer = {}
    for key, made in entry["polls"].items():
        labels = [made["options"][n - 1] for n in entry["answers"][key]]
        answer[made["qid"]] = labels if made["multi"] else labels[0]
    return "", answer


def _summary(entry: dict) -> str:
    lines = [f"**Answered:** {entry['title']}"]
    for key, made in entry["polls"].items():
        chosen = ", ".join(made["options"][n - 1] for n in entry["answers"][key])
        lines.append(chosen if len(entry["polls"]) == 1 else f"- {made['label']}: {chosen}")
    return "\n".join(lines)


async def answer(data_dir) -> list[str]:
    """Pass every request whose polls all have their choice to T3 Code, and say in the DM
    how it went. Returns the refs dealt with (answered or refused)."""
    _take(data_dir)
    state = load(data_dir)
    ready = [(ref, e) for ref, e in state["requests"].items()
             if e.get("mode") == "polls" and not e.get("done") and e["polls"] and set(e["answers"]) >= set(e["polls"])]
    dealt = []
    for ref, entry in ready:
        decision, given = _answer_for(entry)
        try:
            await t3_live.respond(entry["thread"], decision=decision, answer=given, ref=ref)
            note = _summary(entry)
        except (t3_live.Refused, ValueError) as e:
            note = f"**Not answered:** {entry['title']}\n{e}\nAnswer it in T3 Code, or by a reply here."
        except Exception as e:   # T3 Code is closed or restarting: tried again, for a while
            if time.time() - entry.get("chosen_at", time.time()) < GIVE_UP:
                print(f"[t3 polls] could not pass the choice for request {ref} on yet: {type(e).__name__}: {e}")
                continue
            note = (f"**Not answered:** {entry['title']}\nT3 Code could not be reached for {GIVE_UP // 60} minutes. "
                    "Answer it in T3 Code.")
        # respond() was awaited: the state is read anew, so nothing a look wrote meanwhile is lost.
        state = load(data_dir)
        if ref in state["requests"]:
            state["requests"][ref]["done"] = time.time()
            state["requests"][ref]["answers"] = entry["answers"]
            _save(data_dir, state)
        discord_outbox.post(note, kind="t3-poll", data_dir=data_dir)
        dealt.append(ref)
    return dealt
