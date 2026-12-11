"""Wake word: with it on, speech the desktop microphone picks up only reaches her when it is meant for her.

Off by default. In config.json:
    "wake_word": {"on": true, "words": ["nova"], "follow_up_seconds": 45}

Speech is let through when it says her name (or one of `words`, where the ways the recogniser
mishears the name can be listed), or when it comes within `follow_up_seconds` of the end of
her last reply, so a conversation goes on without the name in every sentence. Typed
messages, Discord and Telegram are never gated: this is only about a microphone that hears a room.

It works on the recognised words, after transcription, so it adds no always-listening model
and no memory. What it does not do is save the transcription itself: every utterance is still
recognised, and only then dropped.
"""
import re
import time

_last_reply = 0.0


def settings(cfg) -> dict:
    conf = (cfg or {}).get("wake_word") or {}
    words = [str(w).strip().lower() for w in (conf.get("words") or [(cfg or {}).get("name") or "nova"]) if str(w).strip()]
    try:
        follow = max(0.0, float(conf.get("follow_up_seconds", 45)))
    except (TypeError, ValueError):
        follow = 45.0
    return {"on": bool(conf.get("on")), "words": words, "follow_up_seconds": follow}


def names_her(text: str, words) -> bool:
    """True when one of the words is said as a word of its own ("nova", not "innovation")."""
    plain = " " + re.sub(r"[^a-z0-9' ]+", " ", str(text or "").lower()) + " "
    return any(f" {re.sub(r'[^a-z0-9 ]+', ' ', word).strip()} " in plain for word in words if word.strip())


def reply_ended(now=None):
    """Called when a turn of hers finishes: the follow-up window starts here."""
    global _last_reply
    _last_reply = time.monotonic() if now is None else now


def lets_through(cfg, text: str, now=None) -> bool:
    conf = settings(cfg)
    if not conf["on"]:
        return True
    if names_her(text, conf["words"]):
        return True
    now = time.monotonic() if now is None else now
    return bool(_last_reply) and now - _last_reply <= conf["follow_up_seconds"]
