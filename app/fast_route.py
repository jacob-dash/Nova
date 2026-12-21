"""Which turns count as casual chat, for a faster answer.

A casual turn (a greeting, a joke, small talk) needs no tools and no long thought, so it can go to a
smaller, faster model while the big one is kept for real work. Set in config.json:

    "fast_chat": {
        "enabled": true,
        "model": "qwen",       provider id (models.PROVIDERS) that answers casual turns, e.g. the local
                               Qwen3-VL 4B; "" keeps the chat model chosen under the gear
        "max_words": 25,       a longer message goes to the big model
        "casual": [],          regexes that always count as casual (checked before the work words)
        "work": [],            regexes that always go to the big model (checked first)
        "no_thinking": true    a local thinking model (qwen4) answers casual turns without thinking
    }

The rule, in order: an owner "work" pattern -> big model; an owner "casual" pattern -> casual; a
picture, a link, a path, code or a job word (llm's action words, plus the ones here) -> big model;
otherwise casual when it is at most max_words long. A casual turn whose model finds it needs a tool
still hands over (llm.HAND_OVER), so a wrong guess costs one short round, not a wrong answer.

The fast model is skipped when it would unload the big model from the GPU (two local models Nova
serves herself take turns on one GPU, local_llama.py): then the same model answers, without thinking.
A non-Claude fast model is skipped too while the tool model is Claude: Claude answers everything.
"""
import re

DEFAULT_MAX_WORDS = 25

# Things a small talker cannot answer well without looking them up or acting.
WORK = re.compile(
    r"\b(weather|forecast|price|prices|cost|stock|status|schedule|calendar|mail|email|inbox|"
    r"play|music|song|spotify|youtube|video|server|site|deploy|error|bug|code|log|logs|"
    r"translate|calculate|convert|timer|alarm|what time|what day|today's|tonight's|"
    r"check|find|run|send|fix|build|install|show me|look)\b",
    re.IGNORECASE,
)
MARKS = re.compile(r"https?://|www\.|[a-z]:\\|\\\\|/[\w.-]+/|`|\{|\}|=>|\w+\.(?:py|js|json|exe|txt|md|ps1)\b",
                   re.IGNORECASE)


def options(cfg) -> dict:
    found = (cfg or {}).get("fast_chat")
    return found if isinstance(found, dict) and found.get("enabled") else {}


def _matches(patterns, text) -> bool:
    for p in patterns or ():
        try:
            if re.search(p, text, re.IGNORECASE):
                return True
        except re.error:
            continue   # a bad pattern in config.json is ignored, not fatal
    return False


def casual(cfg, text, images=False) -> bool:
    """Is this owner message small talk the fast path may answer?"""
    opts = options(cfg)
    text = text.strip() if isinstance(text, str) else ""
    if not opts or not text or images:
        return False
    if _matches(opts.get("work"), text):
        return False
    if _matches(opts.get("casual"), text):
        return True
    if MARKS.search(text) or WORK.search(text):
        return False
    from .llm import _looks_like_action   # here: llm imports this module
    if _looks_like_action(text):
        return False
    return len(text.split()) <= int(opts.get("max_words") or DEFAULT_MAX_WORDS)


def last_user_text(rows):
    if not rows:
        return 0, ""
    row_id, last = rows[-1]
    if last.get("role") != "user":
        return row_id, ""
    content = last.get("content")
    return row_id, content if isinstance(content, str) else ""


def fast_spec(cfg):
    """The spec of the model that answers casual turns, or None for the chat role's own."""
    from . import models

    name = str(options(cfg).get("model") or "").strip().lower()
    if not name:
        return None
    if name not in models.PROVIDERS:
        print(f"[fast_chat] unknown model provider '{name}', ignored", flush=True)
        return None
    try:
        spec = models._clean("chat", {"provider": name})
    except models.Invalid as e:
        print(f"[fast_chat] {e}", flush=True)
        return None
    if models.kind(spec) == "claude":
        spec["model"] = cfg.get("claude_model") or spec["model"]
    big = cfg["models"]["tools"]
    if models.kind(big) == "claude" and models.kind(spec) != "claude":
        # Claude chosen under the gear: small talk stays on Claude. The fast model is meant to
        # spare a slow local model, and the local 4B's context cannot hold her full prompt.
        return None
    one, two = models.managed(spec), models.managed(big)
    if one and two and one != two:
        return None   # would unload the big local model to load this one
    return {**spec, "role": "chat"}


def quiet_thinking(cfg) -> bool:
    return options(cfg).get("no_thinking", True) is not False
