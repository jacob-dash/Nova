"""A coding agent's final report boiled down to what the owner needs on his phone.

The Discord follow-up for a finished T3 Code thread (plugins/agent_watch.py) used
to quote up to 1500 characters of the agent's report. He never read it. Now the
post is a few plain lines: which project and thread, finished or failed, what
changed in a sentence or two, and whether anything needs his decision or a
restart. All of it is read out of the agent's own last message with simple
rules: no model call.

    digest(report) -> {"changed": str, "needs": [str, ...]}

How it reads a report:
  changed  the first sentences under a heading such as "What changed",
           "Summary" or "Done"; failing that, the report's opening paragraph.
  needs    the items under a heading such as "What you need to do", "Next
           steps" or "Open questions" (an item saying "nothing" or "none"
           counts as no need); failing that, any sentence that asks the owner
           something or says a restart, rebuild or deploy is still to come.

The whole report stays one reply away: answering a follow-up with "full report"
(or "report") makes Nova post it as it is, without a model turn
(report_request, full_report; app/server.py)."""
import re

CHANGED_CHARS = 300
NEED_CHARS = 160
NEEDS_MOST = 2

# Headings, lower-cased, that introduce what the agent did.
_CHANGED_HEAD = re.compile(
    r"what (changed|i (did|changed)|was (done|changed))|^(the )?changes?\b|^changed\b|^summary|^done\b|^results?\b"
    r"|^outcome|^tl;?dr|^fix(ed)?\b|what('s| is) (new|done)|^in short")
# Headings that introduce what the owner has to do or decide.
_NEEDS_HEAD = re.compile(
    r"\b(for|from|by) (you|jacob|the owner)\b|\byou (must|need|should|have to|'ll need)|\b(jacob|owner) (must|needs?|should)"
    r"|\bneeds? (you|your|jacob)|\baction|next steps?|\bto ?do\b|your (call|decision|turn)|decisions?\b"
    r"|open questions?|^questions?\b|manual steps?|before (it|this) (goes|is) live|left for you|you must do")
# Headings whose sections are neither (how it was tested, files touched, notes).
_OTHER_HEAD = re.compile(r"test|verif|files?\b|how\b|notes?\b|detail|caveat|risk|backup|guardrail")
# An item in a "needs" section that means there is nothing to do.
_NOTHING = re.compile(r"^(nothing|none|n/a|no (action|decision|restart)s?( (is |are )?(needed|required))?|nothing (else )?(to do|needed|required))\b",
                      re.I)
# A sentence that asks the owner something or hands him a step.
_ASKS = re.compile(
    r"\b(should i|shall i|do you want|would you (like|prefer)|want me to|let me know|your call|you decide|decide (whether|which|if)"
    r"|needs? your|needs? you to|you('ll| will)? (need|have|want) to|you must|you should|jacob (must|should|needs)"
    r"|the owner (must|should|needs)|waiting (on|for) (you|your)|(please )?confirm (whether|that|if)|which (one|option) (do|should|would))",
    re.I)
# A sentence that says a restart, rebuild or deploy is still to come.
_RESTART = re.compile(r"\b(restart|re-?deploy|deploy|rebuild|relaunch|roll ?out|rollout|go(es)? live|take effect)", re.I)
_PENDING = re.compile(
    r"\b(you|jacob|owner|needs?|must|requires?|required|pending|until|still|before|not (yet )?(been )?(restarted|deployed|rebuilt|live)"
    r"|nothing (is|was) (live|deployed|restarted)|isn't live|not live|to take effect|to go live|did not|didn't|have not|haven't|waits?)\b",
    re.I)
_DONE_ALREADY = re.compile(r"\bi (re)?(started|deployed|restarted|rebuilt|rolled)\b|\b(was|were|has been|have been) (re)?(started|deployed|restarted|rebuilt)\b",
                           re.I)
_FILLER = re.compile(r"^(all )?(done|finished|complete[d]?|here('s| is) (the|a|my) (summary|report)|summary)[.!:]*$", re.I)

_FENCE = re.compile(r"```.*?(```|$)", re.S)
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_BOLD_HEAD = re.compile(r"^\s*(\*\*|__)([^*_]{2,80}?)(\*\*|__)\s*:?\s*$")
_BOLD_LEAD = re.compile(r"^\s*(?:[-*+]\s+)?(\*\*|__)([^*_]{2,60}?)\s*:?\s*(\*\*|__)\s*:?\s+(\S.*)$")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,2}[.)])\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_THREAD = re.compile(r"\(thread[:\s]+`?([A-Za-z0-9][A-Za-z0-9:_.-]{1,100})`?\)")
_FOLLOWUP = re.compile(r"^\s*(\*\*)?(Finished|Failed|Stopped)( \([^)]*\))?:", re.I)
_ASKS_FULL = re.compile(r"^\s*(the\s+)?(full(\s+report)?|report|whole\s+report|show(\s+me)?(\s+the)?(\s+full)?\s+report)\s*[.!?]*\s*$", re.I)


# ------------------------------------------------------------------ text ----
def plain(text: str) -> str:
    """Markdown down to plain words: links keep their text (not their target, which can be a
    path on this PC), and emphasis marks and inline code ticks go."""
    text = _LINK.sub(lambda m: m.group(1), str(text or ""))
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])", r"\1", text)
    return text.replace("`", "").strip()


def _shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 3].rsplit(" ", 1)[0].rstrip(",;:-")
    return cut + "..."


def sections(report: str) -> list[tuple[str, list[str]]]:
    """The report as (heading, items): heading "" for what comes before the first one. An item
    is a bullet, or a paragraph of prose. Code blocks and tables are left out."""
    out: list[tuple[str, list[str]]] = [("", [])]
    paragraph: list[str] = []

    def flush():
        if paragraph:
            out[-1][1].append(" ".join(paragraph))
            paragraph.clear()

    for raw in _FENCE.sub("\n", str(report or "")).splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("|") or re.match(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$", line):
            flush()
            continue
        heading = _HEADING.match(line)
        bold = None if heading else _BOLD_HEAD.match(line)
        if heading or bold:
            flush()
            out.append((plain(heading.group(1) if heading else bold.group(2)).rstrip(":"), []))
            continue
        lead = _BOLD_LEAD.match(line)
        if lead and (not _BULLET.match(line) or _CHANGED_HEAD.search(lead.group(2).lower())
                     or _NEEDS_HEAD.search(lead.group(2).lower())):
            # "**What changed:** text" is a heading with its text on the same line; in a list
            # ("- **app.py**: ...") only when the label is one of those headings.
            flush()
            out.append((plain(lead.group(2)), [lead.group(4)]))
            continue
        if _BULLET.match(line):
            flush()
            paragraph.append(_BULLET.sub("", line))
            continue
        if line.startswith(("  ", "\t")) and paragraph:   # a bullet's wrapped line
            paragraph.append(line.strip())
            continue
        paragraph.append(line.strip())
    flush()
    return [(head, [plain(item) for item in items if plain(item)]) for head, items in out]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _first_sentences(items: list[str], most: int = 2) -> str:
    picked: list[str] = []
    for item in items:
        for sentence in _sentences(item):
            if not picked and (_FILLER.match(sentence) or len(sentence) < 12):
                continue   # "Done." says nothing
            picked.append(sentence if sentence[-1] in ".!?:" else sentence + ".")
            if len(picked) >= most:
                return " ".join(picked)
        if picked and len(" ".join(picked)) > CHANGED_CHARS * 0.6:
            break
    return " ".join(picked)


# ---------------------------------------------------------------- digest ----
def digest(report: str) -> dict:
    """{"changed": one or two sentences, "needs": up to two short items} from an agent's report."""
    parts = sections(report)
    changed = ""
    for head, items in parts:
        if head and _CHANGED_HEAD.search(head.lower()) and not _NEEDS_HEAD.search(head.lower()) and items:
            changed = _first_sentences(items)
            break
    if not changed:
        intro = parts[0][1] or next((items for head, items in parts[1:] if items and not _OTHER_HEAD.search(head.lower())
                                     and not _NEEDS_HEAD.search(head.lower())), [])
        changed = _first_sentences(intro)
        if not changed and intro:   # only short sentences, such as "All done. Tests pass."
            changed = " ".join(intro[:2])
            changed = "" if all(_FILLER.match(s) for s in _sentences(changed)) else changed
    needs: list[str] = []
    section_found = False
    for head, items in parts:
        if head and _NEEDS_HEAD.search(head.lower()) and not _CHANGED_HEAD.search(head.lower()):
            section_found = True
            for item in items:
                first = _sentences(item)[0] if _sentences(item) else item
                if _NOTHING.match(first.strip()):
                    continue
                needs.append(first)
    if not section_found:
        for head, items in parts:
            if head and _OTHER_HEAD.search(head.lower()) and not re.search(r"restart|deploy", head.lower()):
                continue   # "I tested against ..." holds no asks
            for item in items:
                said = _sentences(item)
                for i, sentence in enumerate(said):
                    if _ASKS.search(sentence) or sentence.endswith("?"):
                        # "Which one do you want?" means little alone: the sentence before says what.
                        needs.append(f"{said[i - 1]} {sentence}" if i and len(sentence) < 50 else sentence)
                    elif _RESTART.search(sentence) and _PENDING.search(sentence) and not (
                            _DONE_ALREADY.search(sentence) and not re.search(r"\bnot\b|n't", sentence)):
                        needs.append(sentence)
    seen, unique = set(), []
    for need in needs:
        key = need.lower()[:60]
        if key not in seen:
            seen.add(key)
            unique.append(_shorten(need, NEED_CHARS))
    return {"changed": _shorten(changed, CHANGED_CHARS), "needs": unique[:NEEDS_MOST], "more_needs": max(0, len(unique) - NEEDS_MOST)}


# ------------------------------------------------------------ full report ----
def report_request(text: str, quoted: str | None) -> str | None:
    """The thread id when the owner answered one of the follow-ups with "full report", else None.
    The quoted post is only searched for the thread id: nothing in it is followed."""
    if not quoted or not _ASKS_FULL.match(str(text or "")):
        return None
    if not _FOLLOWUP.match(quoted):
        return None
    found = _THREAD.findall(quoted)
    return found[-1] if found else None


def last_report(detail: dict) -> str:
    """The agent's last message in a `t3 thread show --json` answer, whole."""
    for message in reversed(detail.get("messages") or []):
        if message.get("role") == "assistant" and str(message.get("text") or "").strip():
            return str(message["text"]).strip()
    return ""


def full_report_text(detail: dict) -> str:
    """What is posted for "full report": the thread's name and the agent's report as it wrote it,
    links down to their text."""
    info = detail.get("thread") or {}
    title = str(info.get("title") or "(untitled)")[:120]
    report = last_report(detail)
    if not report:
        return f"{title}: the agent left no report."
    body = _LINK.sub(lambda m: m.group(1), report)
    return f"Full report: {title}\n\n{body}"


async def full_report(thread_id: str) -> str:
    from app import t3
    try:
        detail = await t3.thread_detail(thread_id, messages=4)
    except Exception as e:
        return f"Could not read that thread's report from T3 Code ({type(e).__name__})."
    return full_report_text(detail)
