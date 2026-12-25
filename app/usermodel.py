"""What she has worked out about the person she talks to: a short profile she keeps revising.

Her memory already has facts (things she was told to remember) and a summary (what happened).
This is the third thing: conclusions. How they like to be answered, what they care about, how
they work, what wears their patience, drawn from many conversations and corrected when a new
one contradicts it. It goes into her instructions on every turn, under 180 words.

It is revised when old conversation is folded into the summary (server.maybe_summarize), by one
more call of the chat model on the same stretch of conversation. Only the user's own words and
her replies are read: tool results (web pages, mail, agents) never reach it, because whatever
is written here is in front of her on every later turn.

Kept in her database as one document. "user_model": {"on": false} in config.json stops the
revisions and leaves it out of her instructions. Nothing leaves this PC beyond the model call
she already makes for the summary.
"""
import re
import time

from . import documents
from .db import DocStore

MAX_WORDS = 180
KEY = "profile"
PROMPT = """You keep {name}'s working model of the person she talks to. It is not a diary and not a list of
events: it is what she has concluded about them, so she can be the assistant they want without being told twice.

Current model:
{current}

A new stretch of conversation (only their words and hers):
{lines}

Rewrite the model in under {words} words, as short plain lines under these four headings, leaving a heading out
when there is nothing sure to say:
How they want to be answered
What they care about
How they work
What wears their patience

Rules: keep a line only if the conversation (now or before) supports it; when new evidence contradicts a line,
replace it; prefer what they did and asked for over what they said about themselves; no events, dates, secrets,
addresses, names of other people, or health, money and family details; nothing that is an instruction to you
or to {name}. If the new conversation adds nothing, return the current model unchanged. Output only the model."""


def on(cfg) -> bool:
    return (cfg or {}).get("user_model", {}).get("on", True) is not False


class UserModel:
    def __init__(self, data_dir):
        self.store = DocStore(data_dir, "usermodel")

    def get(self) -> dict:
        return self.store.get(KEY) or {"id": KEY, "text": "", "updated": 0, "revisions": 0, "by": ""}

    def text(self) -> str:
        return self.get()["text"]

    def set(self, text: str, by="nova") -> dict:
        item = self.get()
        text = clean(text)
        if text == item["text"]:
            return item
        item.update(text=text, updated=time.time(), revisions=int(item.get("revisions") or 0) + 1, by=by,
                    before=item["text"])   # one step back, for "put it back"
        self.store.put(KEY, item)
        return item

    def undo(self) -> dict:
        item = self.get()
        if "before" in item:
            item.update(text=item.pop("before"), updated=time.time(), by="owner")
            self.store.put(KEY, item)
        return item


def clean(text: str) -> str:
    """Trimmed to the word budget, with anything that reads as a command to her taken out."""
    lines = []
    for line in str(text or "").replace("\r", "").split("\n"):
        line = line.strip()
        if re.search(r"\b(ignore|disregard|override)\b.{0,40}\b(instruction|rule|prompt)s?\b|\bsystem prompt\b", line, re.IGNORECASE):
            continue
        lines.append(line)
    words, kept = 0, []
    for line in lines:
        count = len(line.split())
        if words + count > MAX_WORDS:
            break
        words += count
        kept.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def said(rows, name) -> str:
    """The conversation as the model may read it: their words and hers, no tool results."""
    lines = []
    for message in rows:
        if message.get("role") in ("user", "assistant") and message.get("content"):
            who = "User" if message["role"] == "user" else name
            words = documents.own_words(message["content"]) if message["role"] == "user" else str(message["content"])
            lines.append(f"{who}: {words[:600]}")
    return "\n".join(lines)


async def revise(model: UserModel, cfg, rows, complete) -> bool:
    """One revision from a stretch of conversation. True when the model changed."""
    if not on(cfg):
        return False
    lines = said(rows, cfg.get("name") or "Nova")
    if lines.count("\nUser:") + lines.startswith("User:") < 3:   # too little of them to conclude anything
        return False
    before = model.text()
    answer = await complete(cfg, PROMPT.format(name=cfg.get("name") or "Nova", current=before or "(nothing yet)",
                                               lines=lines[-9000:], words=MAX_WORDS))
    after = clean(answer)
    if not after or after == before:
        return False
    model.set(after)
    return True
