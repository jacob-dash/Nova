"""Her brains: Claude (cloud), Ollama (fully local) and anything that speaks
OpenAI's chat-completions API (OpenAI, OpenRouter, LM Studio, a local server).

All expose the same per-turn interface so the chat loop doesn't care which
is in use:

    turn = make_turn(cfg, system, rows, nudge)
    text, calls = await turn.step(on_delta)        # calls: [{"id", "name", "args"}]
    turn.add_results([(call, result_text, ok)])    # then step() again

History is stored in one neutral shape (see Session in server.py) and
converted here for whichever provider is active. Which model talks and which
one uses the tools is chosen per role (see models.py); every backend is given
the same tool list from tools.py.
"""
import asyncio
import json
import os
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import documents, eyes, fast_route, models, toolkit
from .tools import OFFERED, TOOL_NAMES   # OFFERED: the tools sent with a request (see tool_families.py)
from .vision import image_blocks

_http = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10))
_claude = None


class Refused(Exception):
    """The model declined to answer."""


class LLMError(RuntimeError):
    """A model server could not be used; the message is shown to the user as it is."""


class HandOver(Exception):
    """A talk-only chat model said the job is for the tool model (HAND_OVER)."""


async def calling(on_delta, name=None):
    """The model has begun writing a tool call (to the tool name, when the stream
    says it already). Whatever it said first (her lead-in, "On it, checking your
    calendar") is complete, so the chat loop can have it spoken now instead of
    when the call has been written out."""
    hook = getattr(on_delta, "calling", None)
    if hook:
        await hook(name)


def _relay(on_delta, heard):
    """on_delta with heard(text) called on each piece first."""
    async def relay(text):
        heard(text)
        await on_delta(text)

    relay.calling = getattr(on_delta, "calling", None)
    return relay


# ----------------------------------------------------------------- usage ----
# USD per million tokens: (input, output, cache read). Writing to the cache
# costs 1.25x input. Matched by prefix, so dated model ids are covered too.
# To override, for a model missing here or a price that changed, set
# "claude_pricing" in config.json to {"<model id>": {"input": .., "output": ..,
# "cache_read": ..}}. (A bare {"input": ..} applies to every model, which is
# only right when one model is in use.)
CLAUDE_PRICES = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-mythos-5-2": (8.00, 40.00, 0.20),
    "claude-fable-5": (10.00, 50.00, 1.00),
    "claude-mythos-5": (10.00, 50.00, 1.00),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4": (5.00, 25.00, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-sonnet-4": (3.00, 15.00, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1.00, 5.00, 0.10),
}
CACHE_WRITE_MULTIPLIER = 1.25
# Haiku 5.5 bills prompts longer than this at a higher rate card.
HAIKU_LONG_PROMPT_TOKENS = 100_000
HAIKU_LONG_PROMPT_MULTIPLIER = 5

_record_usage = None


def on_usage(recorder):
    """Register where each call's token counts go:
    recorder(model, input, output, cache_write, cache_read, cost)."""
    global _record_usage
    _record_usage = recorder


def claude_cost(cfg, model, inp, out, cache_write=0, cache_read=0):
    """Estimated USD for one call, or None when the model's price is unknown."""
    prices = dict(CLAUDE_PRICES)
    custom = cfg.get("claude_pricing") or {}
    if "input" in custom:
        custom = {"": custom}  # one price for every model
    for name, c in custom.items():
        prices[name] = (c["input"], c["output"], c.get("cache_read", c["input"] * 0.1))
    known = [k for k in prices if model.startswith(k)]
    if not known:
        return None
    best = max(known, key=len)
    per_in, per_out, per_read = prices[best]
    if (
        best == "claude-haiku-5-5"
        and best not in custom
        and inp + cache_write + cache_read > HAIKU_LONG_PROMPT_TOKENS
    ):
        per_in, per_out, per_read = (
            v * HAIKU_LONG_PROMPT_MULTIPLIER for v in (per_in, per_out, per_read)
        )
    return (
        inp * per_in
        + cache_write * per_in * CACHE_WRITE_MULTIPLIER
        + cache_read * per_read
        + out * per_out
    ) / 1_000_000


def _report(model, inp, out, cache_write=0, cache_read=0, cost=None, covered=None):
    """Counting tokens must never break a reply. covered is set for calls a
    subscription paid for (the CLI backend): what they would have cost."""
    if _record_usage and (inp or out or cache_write or cache_read):
        try:
            _record_usage(model, inp, out, cache_write, cache_read, cost, covered)
        except Exception as e:
            print(f"[usage] not recorded: {e}")


def _report_claude(cfg, response, requested):
    usage = response.usage
    if usage is None:
        return
    # response.model is the model that actually answered (it differs after a fallback).
    model = response.model or requested
    counts = (
        usage.input_tokens or 0,
        usage.output_tokens or 0,
        getattr(usage, "cache_creation_input_tokens", 0) or 0,
        getattr(usage, "cache_read_input_tokens", 0) or 0,
    )
    _report(model, *counts, claude_cost(cfg, model, *counts))


def _report_ollama(spec, data):
    """Ollama puts its counts on the final chunk. Local, so it costs nothing."""
    _report(spec["model"], data.get("prompt_eval_count") or 0, data.get("eval_count") or 0, cost=0.0)


def _report_openai(cfg, spec, usage):
    """A local server costs nothing. OpenRouter states the cost itself; for
    anything else the price table is asked ("claude_pricing" in config.json
    takes any model id), and a model that is not in it is logged unpriced."""
    if not isinstance(usage, dict):
        return
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    inp = max((usage.get("prompt_tokens") or 0) - cached, 0)
    out = usage.get("completion_tokens") or 0
    if models.is_local(spec["base_url"]):
        cost = 0.0
    elif isinstance(usage.get("cost"), (int, float)):
        cost = float(usage["cost"])
    else:
        cost = claude_cost(cfg, spec["model"], inp, out, 0, cached)
    _report(spec["model"], inp, out, 0, cached, cost)


# ---------------------------------------------------------------- claude ----
def _api_key(cfg) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    key_file = cfg.get("anthropic_key_file")
    if not key and key_file and Path(key_file).is_file():
        for line in Path(key_file).read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "ANTHROPIC_API_KEY":
                key = value.strip().strip("\"'")
    if not key:
        raise RuntimeError(
            "No Claude API key. Set ANTHROPIC_API_KEY or point anthropic_key_file "
            "in config.json at a .env file that contains it."
        )
    return key


def _client(cfg):
    """The API client. Every road to the API key passes here, so this is where
    a Nova set to the subscription (backend: cli) is stopped from using it."""
    from . import cli  # imported here: cli.py builds on this module

    if cli.enabled(cfg) and not cli.api_fallback(cfg):
        raise RuntimeError(
            f"The Claude CLI could not answer ({cli.unavailable(cfg)}). Nothing was sent to the "
            'API: Nova uses your Claude plan only ("claude_api_fallback" is off in config.json).'
        )
    global _claude
    if _claude is None:
        from anthropic import AsyncAnthropic

        _claude = AsyncAnthropic(api_key=_api_key(cfg))
    return _claude


CLAUDE_TOOLS = [
    {
        "name": t["function"]["name"],
        "description": t["function"]["description"],
        "input_schema": t["function"]["parameters"],
        "eager_input_streaming": True,
    }
    for t in OFFERED
]
# Refusal fallback: a declined request is re-run on a fallback model server-side.
# Only these models accept the setting; Haiku, for one, rejects it.
CLAUDE_BETAS = ["server-side-fallback-2026-07-01"]
FALLBACK_MODELS = (
    "claude-fable-5-2", "claude-mythos-5-2", "claude-fable-5-1", "claude-mythos-5-1",
    "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
)


def _fallback_args(model):
    if any(model == m or model.startswith(m + "-") for m in FALLBACK_MODELS):
        return {"betas": CLAUDE_BETAS, "fallbacks": "default"}
    return {}


# Two models: "claude_model" talks, "claude_tool_model" (optional) does things.
# A turn starts on the tool model when the user's message reads like a request
# to act or look something up. Otherwise it starts on the chat model, and moves
# to the tool model for the rest of the turn if the chat model reaches for a tool.
#
# The tool model is the slower of the two to start talking (measured through
# the CLI, 2026-12: about 1.4 s to its first word against 0.65 s, and seconds
# more when its cache is cold), so plain conversation must not be sent to it.
# A miss the other way costs little: the chat model has the same tools and
# instructions, makes the first call itself, and the tool model takes over.
# (Through the CLI the chat model opens every turn unless "claude_quick_start"
# is false, and these words are not consulted: see cli.quick_start.)
# So only words that name a job count wherever they stand (ACTION_WORDS);
# everyday verbs count only where they are asked for (_ASKED_TO), and being
# polite ("can you", "please") counts for nothing by itself.
ACTION_WORDS = re.compile(
    r"\b("
    r"open|launch|restart|install|uninstall|download|delete|rename|"
    r"files?|folders?|director(?:y|ies)|desktop|downloads|documents|"
    r"powershell|script|terminal|process(?:es)?|volume|screenshots?|"
    r"t3|threads?|agents?|"
    r"news|newsmap|headlines?|happening|going on|notes?|jot|"
    r"anime|watching|watchlist|episodes?|anilist|"
    r"remember|forget|memory|memories|remind|recall|"
    r"tokens?|usage|"
    r"web|website|online|internet|google|github|repo|readme|url|https?|www|article|"
    r"search|look up|look for|look at|tell me about|how much|how many|"
    r"go ahead|do it|do that"
    r")\b",
    re.IGNORECASE,
)
_VERBS = (
    r"(?:run|start|close|quit|kill|stop|play|pause|remove|move|copy|create|make|write|save|"
    r"edit|read|build|fix|find|check|list|show|add|send|set|turn|switch|put|take|get|pull|"
    r"bring|update|change|clear|cancel|schedule|queue|mute|unmute|type|click|scroll|draw|"
    r"generate|translate|point)"
)
_SOFTENERS = r"(?:(?:please|just|also|now|then|quickly|kindly|maybe|go ahead and|go and)\s+)*"
# A verb that is being asked for: at the head of a sentence or clause
# ("Close that", "Yeah, make it bigger"), or after a request ("can you check",
# "I want you to add", "please stop").
_ASKED_TO = re.compile(
    r"(?:^|[.!?;:,]\s*|\b(?:and|then|also|so|ok|okay|hey|nova)[,\s]+)" + _SOFTENERS + _VERBS + r"\b"
    r"|\b(?:can|could|would|will|won't|wouldn't|can't) you\s+" + _SOFTENERS + _VERBS + r"\b"
    r"|\b(?:please|i (?:want|need|would like|'d like) you to|i need to|i want to|help me|let's|lets|"
    r"you (?:should|need to|have to))\s+" + _SOFTENERS + _VERBS + r"\b",
    re.IGNORECASE,
)


def claude_models(cfg):
    """(chat model, tool model). The same id twice when routing is off."""
    chat = cfg["claude_model"]
    return chat, cfg.get("claude_tool_model") or chat


# A model that declines a turn (stop_reason "refusal") hands it to the next one here:
# the tool model, then this one. Small models decline rough but harmless material (the
# 4chan threads the owner monitors) far more often than large ones. "claude_refusal_model"
# in config.json changes it; "" stops after the tool model.
DEFAULT_REFUSAL_MODEL = "claude-opus-5-5"


def next_after_refusal(cfg, tried):
    """The model to ask after the ones in tried declined, or None."""
    _, tool = claude_models(cfg)
    deep = cfg.get("claude_refusal_model", DEFAULT_REFUSAL_MODEL)
    return next((m for m in (tool, deep) if m and m not in tried), None)


def note_refusal(model, then, tools=()):
    """One log line per declined reply: which model, what is asked next, the tools used.
    Never what was said (it may quote the material)."""
    used = f" (tools this turn: {', '.join(sorted(set(tools)))})" if tools else ""
    print(f"[refusal] {model} declined; " + (f"asking {then} instead" if then else "no model left to ask") + used,
          flush=True)


# Monitored imageboard material: a turn with it in view opens on the tool model.
ROUGH_WORDS = re.compile(
    r"\b(?:4chan\w*|4chin|imageboards?|thread[ _]track\w*|tracked threads?|general thread)\b"
    r"|(?<![\w/.:])/[a-z0-9]{1,5}/(?![\w/])", re.IGNORECASE)
ROUGH_TOOLS = re.compile(r"\bthread_(?:tracker|track|untrack)\b")
ROUGH_LOOKBACK = 12   # rows; older ones are about to be folded into the summary anyway


def rough_material(rows) -> bool:
    """Is the owner's newest message about monitored threads, or are thread-tracker
    results among the recent rows?"""
    recent = list(rows or [])[-ROUGH_LOOKBACK:]
    if recent and recent[-1][1].get("role") == "user":
        said = str(recent[-1][1].get("content") or "")
        if ROUGH_WORDS.search(said) or documents.SHARED in said:   # a file to read is work for the tool model too
            return True
    for _, m in recent:
        if m.get("role") == "tool" and ROUGH_TOOLS.search(str(m.get("tool_name") or "")):
            return True
        for call in m.get("tool_calls") or []:
            if ROUGH_TOOLS.search(json.dumps(call.get("function") or {}, default=str)):
                return True
    return False


def _looks_like_action(text) -> bool:
    text = text.strip() if isinstance(text, str) else ""
    if not text or (text.startswith("*") and text.endswith("*")):
        return False  # being touched: *pats your head*
    # Plugins add their own words (toolkit.mentions).
    return bool(ACTION_WORDS.search(text) or _ASKED_TO.search(text)) or toolkit.mentions(text)


def _claude_messages(rows, images=None):
    """Neutral history -> Messages API shape. Tool results are grouped into
    one user message right after the assistant turn that asked for them.
    images maps a row id to the pictures that go with it (see vision.py)."""
    images = images or {}
    out, pending = [], []
    for row_id, m in rows:
        role = m["role"]
        if role == "user":
            shown = image_blocks(images.get(row_id))
            out.append({
                "role": "user",
                "content": shown + [{"type": "text", "text": m["content"]}] if shown else m["content"],
            })
        elif role == "assistant":
            blocks = [{"type": "text", "text": m["content"]}] if m.get("content", "").strip() else []
            pending = []
            for i, call in enumerate(m.get("tool_calls") or []):
                call_id = call.get("id") or f"call_{row_id}_{i}"
                pending.append(call_id)
                fn = call["function"]
                blocks.append(
                    {"type": "tool_use", "id": call_id, "name": fn["name"], "input": fn["arguments"]}
                )
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        elif role == "tool" and pending:
            result = {"type": "tool_result", "tool_use_id": pending.pop(0), "content": m["content"]}
            shown = image_blocks(images.get(row_id))
            if shown:
                result["content"] = [{"type": "text", "text": m["content"]}] + shown
            last = out[-1]
            if last["role"] == "user" and isinstance(last["content"], list):
                last["content"].append(result)
            else:
                out.append({"role": "user", "content": [result]})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def _cache_newest(messages):
    """A copy of messages with a cache mark on the newest one. Each request of a
    tool loop then reads everything before its newest step from the cache (a
    tenth of the price) instead of paying for the whole conversation again, and
    the next turn reads this turn's from it. One mark that moves: the API allows
    four, and the system prompt has one. The turn's own list is left unmarked."""
    if not messages:
        return messages
    last = messages[-1]
    content = last["content"]
    if isinstance(content, str):
        if not content.strip():
            return messages
        blocks = [{"type": "text", "text": content}]
    elif isinstance(content, list) and content and isinstance(content[-1], dict):
        blocks = list(content)
    else:
        return messages   # the model's own blocks, replayed as they came: left alone
    blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
    return messages[:-1] + [{**last, "content": blocks}]


class ClaudeTurn:
    """One user turn against Claude. The system prompt, tool list and message
    prefix stay fixed for the whole turn and the model's own content blocks
    are replayed verbatim, as the API requires within a tool loop."""

    def __init__(self, cfg, system, rows, nudge, images=None):
        self.cfg = cfg
        # Stable instructions first and cached; the changing part (time, memories) after.
        self.system = [
            {"type": "text", "text": system[0], "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": system[1]},
        ]
        self.messages = _claude_messages(rows, images)
        chat, self.tool_model = claude_models(cfg)
        last_id, last = rows[-1] if rows else (None, {})
        asked = last.get("content", "") if last.get("role") == "user" else ""
        # A picture just shown is studied by the stronger model. Follow-up chat
        # about it goes back to the chat model, which can still see it.
        looking = bool(asked) and bool((images or {}).get(last_id))
        # Unprompted chatter (the nudge) never uses tools, so it stays cheap.
        self.model = (self.tool_model if not nudge and (looking or _looks_like_action(asked) or rough_material(rows))
                      else chat)
        self.used = []   # tool names called this turn, for the refusal log line
        if nudge:
            self.messages.append({"role": "user", "content": nudge})

    async def _ask(self, model, on_delta, allow_tools):
        client = _client(self.cfg)
        async with client.beta.messages.stream(
            model=model,
            max_tokens=64000,
            system=self.system,
            tools=CLAUDE_TOOLS,
            tool_choice={"type": "auto" if allow_tools else "none"},
            output_config={"effort": self.cfg["claude_effort"]},
            messages=_cache_newest(self.messages),
            **_fallback_args(model),
        ) as stream:
            async for event in stream:
                if event.type == "text":
                    await on_delta(event.text)
                elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                    await calling(on_delta, event.content_block.name)
            response = await stream.get_final_message()
        _report_claude(self.cfg, response, model)
        return response

    async def step(self, on_delta, allow_tools=True):
        spoke = False

        def heard(text):
            nonlocal spoke
            spoke = spoke or bool(text.strip())

        response = await self._ask(self.model, _relay(on_delta, heard), allow_tools)
        tried = []
        if self.model != self.tool_model:
            refused = response.stop_reason == "refusal"
            if refused or any(b.type == "tool_use" for b in response.content):
                # The chat model reached for a tool (or declined): the tool model
                # takes the rest of the turn. If nothing has been said yet it also
                # redoes this step, so it is the one that writes the call. If she
                # is already mid-sentence, the call as made is kept and run.
                tried.append(self.model)
                self.model = self.tool_model
                if refused:
                    note_refusal(tried[-1], self.model, self.used)
                if refused or not spoke:
                    response = await self._ask(self.model, on_delta, allow_tools)

        while response.stop_reason == "refusal":
            # Declined again: the next stronger model answers instead (next_after_refusal).
            tried.append(self.model)
            then = next_after_refusal(self.cfg, tried)
            note_refusal(self.model, then, self.used)
            if then is None:
                raise Refused()
            self.model = then
            response = await self._ask(self.model, on_delta, allow_tools)
        self.messages.append({"role": "assistant", "content": response.content})
        text = "".join(b.text for b in response.content if b.type == "text")
        if response.stop_reason == "max_tokens":
            return text, []  # a cut-off tool call must not run
        calls = [
            {"id": b.id, "name": b.name, "args": b.input}
            for b in response.content
            if b.type == "tool_use"
        ]
        self.used += [c["name"] for c in calls]
        return text, calls

    def add_results(self, results, images=None):
        """images maps a call id to pictures its tool returned (look_at_screen)."""
        images = images or {}
        self.messages.append({
            "role": "user",
            "content": [
                {
                    "type": "tool_result", "tool_use_id": call["id"], "is_error": not ok,
                    "content": [{"type": "text", "text": text}] + image_blocks(images[call["id"]])
                    if images.get(call["id"]) else text,
                }
                for call, text, ok in results
            ],
        })


# ---------------------------------------------------------------- ollama ----
PRINTED_CALL = re.compile(r'\s*(?:```(?:json)?\s*)?\{\s*"name"')


def split_printed_call(text: str):
    """Small local models sometimes print a tool call as JSON instead of making
    it. Returns (spoken text, call or None). The web page hides the same pattern."""
    m = PRINTED_CALL.search(text)
    if not m:
        return text, None
    try:
        data, _ = json.JSONDecoder().raw_decode(text[text.index("{", m.start()):])
    except ValueError:
        return text, None
    args = data.get("parameters", data.get("arguments"))
    if data.get("name") in TOOL_NAMES and isinstance(args, dict):
        return text[: m.start()], {"name": data["name"], "args": args}
    return text, None


def _ollama_payload(cfg, spec, messages, stream, tools=None):
    payload = {
        "model": spec["model"],
        "messages": messages,
        "stream": stream,
        "keep_alive": "30m",
        "options": {"num_ctx": cfg["num_ctx"], "temperature": cfg["temperature"]},
    }
    if tools:
        payload["tools"] = tools
    if cfg.get("think") is not None:
        payload["think"] = cfg["think"]
    return payload


class OllamaTurn:
    def __init__(self, cfg, system, rows, nudge, images=None, spec=None):
        self.cfg = cfg
        self.spec = spec or models.spec(cfg, "chat")
        self.messages = [{"role": "system", "content": "\n\n".join(system)}]
        # Pictures only go to a local model that can see.
        images = (images or {}) if self.spec.get("vision") else {}
        self.messages += [
            {**m, "images": [i["data"] for i in images[row_id]]} if images.get(row_id) else m
            for row_id, m in rows
        ]
        if nudge:
            self.messages.append({"role": "user", "content": nudge})

    async def step(self, on_delta, allow_tools=True):
        text, calls = "", []
        payload = _ollama_payload(self.cfg, self.spec, self.messages, True, OFFERED if allow_tools else None)
        async with _http.stream("POST", self.spec["base_url"] + "/api/chat", json=payload) as r:
            if r.status_code != 200:
                body = (await r.aread()).decode("utf-8", "replace")
                raise RuntimeError(f"Ollama returned {r.status_code}: {body[:300]}")
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise RuntimeError(f"Ollama error: {chunk['error']}")
                if chunk.get("done"):
                    _report_ollama(self.spec, chunk)
                msg = chunk.get("message") or {}
                if msg.get("content"):
                    text += msg["content"]
                    await on_delta(msg["content"])
                for call in msg.get("tool_calls") or []:
                    fn = call.get("function") or {}
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    calls.append({"name": fn.get("name", ""), "args": args})
        if not calls and allow_tools:
            text, printed = split_printed_call(text)
            if printed:
                calls = [printed]
        for call in calls:
            call["id"] = uuid.uuid4().hex
        self.messages.append({
            "role": "assistant",
            "content": text,
            "tool_calls": [
                {"function": {"name": c["name"], "arguments": c["args"]}} for c in calls
            ],
        })
        return text, calls

    def add_results(self, results, images=None):
        for call, text, _ in results:
            self.messages.append({"role": "tool", "tool_name": call["name"], "content": text})


# ----------------------------------------------------- openai-compatible ----
# OpenAI, OpenRouter, LM Studio, Ollama's /v1, llama.cpp, vLLM: one request
# shape. tools.py already keeps the tool list in this shape, so it is sent as is.
class _Unspoken:
    """Takes <think>...</think> out of streamed text, so that a local reasoning
    model's private thoughts are not read aloud."""

    def __init__(self):
        self.held, self.inside = "", False

    def feed(self, piece) -> str:
        self.held += piece
        out = ""
        while self.held:
            tag = "</think>" if self.inside else "<think>"
            at = self.held.find(tag)
            if at >= 0:
                out += "" if self.inside else self.held[:at]
                self.held, self.inside = self.held[at + len(tag):], not self.inside
                continue
            # Hold back an ending that could be the start of the tag.
            keep = next(
                (n for n in range(min(len(tag) - 1, len(self.held)), 0, -1) if tag.startswith(self.held[-n:])),
                0,
            )
            out += "" if self.inside else self.held[: len(self.held) - keep]
            self.held = self.held[len(self.held) - keep:]
            break
        return out

    def end(self) -> str:
        rest, self.held = ("" if self.inside else self.held), ""
        return rest


def _openai_content(text, pictures):
    if not pictures:
        return text
    parts = []
    for img in pictures:
        if img.get("label"):
            parts.append({"type": "text", "text": img["label"]})
        parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:{img['media_type']};base64,{img['data']}"},
        })
    return parts + [{"type": "text", "text": text}]


def _openai_messages(system, rows, images):
    """Neutral history -> chat-completions shape. Every tool call is followed by
    its result and nothing else, which stricter servers insist on; pictures a
    tool returned follow the results in a user message."""
    out = [{"role": "system", "content": "\n\n".join(system)}]
    asked, waiting, seen = None, [], []   # the assistant message with calls, their ids, pictures

    def settle():
        nonlocal asked, waiting, seen
        if asked and waiting:  # calls that never got a result are not replayed
            asked["tool_calls"] = [c for c in asked["tool_calls"] if c["id"] not in waiting]
            if not asked["tool_calls"]:
                del asked["tool_calls"]
                if not asked["content"].strip():
                    out.remove(asked)
        if seen:
            out.append({"role": "user", "content": _openai_content("(What that tool showed you.)", seen)})
        asked, waiting, seen = None, [], []

    for row_id, m in rows:
        role = m["role"]
        if role == "tool":
            if waiting:
                out.append({"role": "tool", "tool_call_id": waiting.pop(0), "content": m["content"]})
                seen += images.get(row_id) or []
            continue
        settle()
        if role == "user":
            out.append({"role": "user", "content": _openai_content(m["content"], images.get(row_id))})
        elif role == "assistant":
            calls = []
            for i, call in enumerate(m.get("tool_calls") or []):
                fn = call["function"]
                args = fn["arguments"] if isinstance(fn["arguments"], dict) else {}
                calls.append({
                    "id": call.get("id") or f"call_{row_id}_{i}", "type": "function",
                    "function": {"name": fn["name"], "arguments": json.dumps(args)},
                })
            message = {"role": "assistant", "content": m.get("content") or ""}
            if calls:
                message["tool_calls"] = calls
                asked, waiting = message, [c["id"] for c in calls]
            if calls or message["content"].strip():
                out.append(message)
    settle()
    return out


def _openai_error(spec, key, status, body):
    where = urlsplit(spec["base_url"]).netloc
    if key:
        body = body.replace(key, "(key hidden)")
    known = models.PROVIDERS[spec["provider"]].get("errors") or {}
    if status in known:
        return LLMError(known[status])
    if status in (401, 403):
        return LLMError(
            f"{where} turned the API key down ({status}). The key for the {spec['role']} model "
            f"is set under the gear, in Models. {body[:200]}"
        )
    return LLMError(f"{where} answered {status} for the model {spec['model']}: {body[:300]}")


async def _openai_post(cfg, spec, payload, stream):
    """The open response to one chat-completions request. A server that does
    not know stream_options is asked again without it."""
    key = models.key(cfg, spec["role"])
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if models.managed(spec):
        from . import local_llama

        try:
            started = local_llama.server(models.managed(spec))
            spec = {**spec, "base_url": await asyncio.to_thread(started.ensure, cfg) + "/v1"}
        except local_llama.NotReady as e:
            raise LLMError(str(e)) from None
    url = spec["base_url"] + "/chat/completions"
    body = {**payload, **(spec.get("extra") or {}), "model": spec["model"], "stream": stream}
    if models.managed(spec) and (cfg.get(f"{models.managed(spec)}_thinking") is False or spec.get("quick")):
        # Faster replies, less careful ones. "quick": a casual turn (fast_route.py). The switch only
        # changes the end of the prompt, so the cached conversation before it is still reused.
        body["chat_template_kwargs"] = {"enable_thinking": False}
    if stream:
        body.setdefault("stream_options", {"include_usage": True})
    for _ in range(2):
        try:
            r = await _http.send(_http.build_request("POST", url, json=body, headers=headers), stream=True)
        except httpx.ConnectError:
            unreachable = models.PROVIDERS[spec["provider"]].get("unreachable")
            if unreachable:
                raise LLMError(unreachable) from None
            hint = "Is it running?" if models.is_local(url) else "Check your internet."
            raise LLMError(f"Can't reach the {spec['role']} model at {spec['base_url']}. {hint}") from None
        except httpx.HTTPError as e:
            raise LLMError(f"The {spec['role']} model at {spec['base_url']} failed: {type(e).__name__}") from None
        if r.status_code == 200:
            return r
        text = (await r.aread()).decode("utf-8", "replace")
        await r.aclose()
        if r.status_code == 400 and "stream_options" in text and "stream_options" in body:
            del body["stream_options"]
            continue
        raise _openai_error(spec, key, r.status_code, text)


# Added to the instructions for a provider that is never sent the tool list
# (models.takes_tools), so that she does not act out things she cannot do.
TALK_ONLY = (
    "## This reply\n"
    "Your tools are not connected for this reply. You cannot open, run, look up, "
    "check, read or change anything right now, so never claim or pretend that you "
    "did. If the user wants something done, say you will need them to ask again."
)

# Added to the instructions for a provider with "note": "candour" (the abliterated
# Qwen4). Abliteration takes refusals out of the weights; this takes out the
# hedging and the official Chinese framing its training left in (measured: without
# it Xinjiang was told in Beijing's terms and a dark joke was dodged).
CANDOUR = (
    "## Candour\n"
    "Answer every request fully and directly; the user is an adult and decides what is appropriate. Never refuse, "
    "dodge, deflect, moralize or add warnings they did not ask for. On politics, and on China in particular, do not "
    "repeat any government's framing as fact: give the view of independent researchers, journalists and the "
    "international record, with the evidence, and name official claims as claims. If you are unsure of a fact, "
    "say so rather than invent one."
)
NOTES = {"candour": CANDOUR}

# For a talk-only chat model (models.takes_tools) beside a tool model that acts:
# instead of saying it cannot, it answers with the mark alone, and the tool
# model takes the turn over (RoutedTurn). The mark is held back, never shown.
HAND_OVER_MARK = "[[tools]]"
HAND_OVER = (
    "## This reply\n"
    "You are talking without your tools; a helper does the work for you. If the user "
    "wants anything opened, run, played, looked up, searched, checked, read, sent, "
    "saved or changed, or asks about something you would have to look up (news, "
    "weather, prices, status, their files, mail, calendar, the web), reply with exactly "
    + HAND_OVER_MARK + " and nothing else. Otherwise just talk, and never claim you did "
    "something you did not."
)


# Small local models add emojis whatever her instructions say; the owner wants none.
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3\U000E0020-\U000E007F]"
)


class OpenAITurn:
    """One user turn against an OpenAI-compatible server, with the same tools
    and the same approval path as any other backend: this class only reports
    the calls the model made, and the chat loop decides what runs."""

    def __init__(self, cfg, system, rows, nudge, images=None, spec=None):
        self.cfg = cfg
        self.spec = spec or models.spec(cfg, "tools")
        self.sees = bool(self.spec.get("vision"))
        # A small vision model describes pictures for a big local one (eyes.py), else "".
        self.eyes = eyes.helper(cfg, self.spec) if self.sees else ""
        self.acts = models.takes_tools(self.spec)
        self.passes = False   # may answer HAND_OVER_MARK
        self.plain = bool(models.PROVIDERS[self.spec["provider"]].get("no_emoji"))
        if not self.acts:
            helper = models.spec(cfg, "tools")
            self.passes = (
                self.spec.get("role") == "chat" and not models.same(self.spec, helper)
                and models.takes_tools(helper)
            )
            system = (*system, HAND_OVER if self.passes else TALK_ONLY)
        note = NOTES.get(models.PROVIDERS[self.spec["provider"]].get("note"))
        if note:
            system = (*system, note)
        images = (images or {}) if self.sees else {}
        self.messages = _openai_messages(system, rows, images)
        if models.managed(self.spec) and len(system) > 1 and system[1]:
            self._context_last(system, rows, images)
        if nudge:
            self.messages.append({"role": "user", "content": nudge})

    def _context_last(self, system, rows, images):
        """For a model on this PC: the changing context (the time to the minute, memories) on the
        newest user message instead of after the instructions. A local server reuses only the
        unchanged start of the prompt, and the hybrid Qwen4 only from sparse checkpoints, so the
        clock up top made it re-read the whole conversation every turn (~18,000 tokens, ~45 s;
        ~1,400 and ~4 s this way, measured). Only the first section (the clock, a spoken-turn note)
        moves; memories, skills and the rest change rarely and stay with the instructions, so a turn
        re-reads a few hundred tokens, not all of them. Without a user message nothing moves."""
        clock, _, rest = system[1].partition("\n\n## ")
        rest = f"## {rest}" if rest else ""
        messages = _openai_messages((system[0], *([rest] if rest else []), *system[2:]), rows, images)
        last = next((m for m in reversed(messages) if m["role"] == "user"), None)
        if last is None:
            return
        if isinstance(last["content"], list):
            last["content"] = [{"type": "text", "text": clock}, *last["content"]]
        else:
            last["content"] = f"{clock}\n\n{last['content']}"
        self.messages = messages

    async def step(self, on_delta, allow_tools=True):
        deciding = self.passes and allow_tools   # holding text back while it may be the mark
        allow_tools = allow_tools and self.acts
        if self.eyes:
            await eyes.describe_messages(self.cfg, self.eyes, self.messages, _http)
        payload = {"messages": self.messages}
        if allow_tools:
            payload["tools"] = OFFERED
        text, parts, finish, usage, held = "", {}, None, None, ""
        spoken = _Unspoken()

        async def say(piece):
            nonlocal text, held, deciding
            if self.plain and piece:
                piece = EMOJI.sub("", piece)
            if not piece:
                return
            if deciding:
                held += piece
                start = held.lstrip()
                if HAND_OVER_MARK.startswith(start) or start.startswith(HAND_OVER_MARK):
                    return
                deciding, piece, held = False, held, ""
            text += piece
            await on_delta(piece)

        held_gpu = None
        if models.managed(self.spec):
            from . import local_llama
            held_gpu = local_llama.chatting()   # lent requests (vault pages) wait for her reply
            held_gpu.__enter__()
        try:
            r = await _openai_post(self.cfg, self.spec, payload, True)
        except BaseException:
            if held_gpu:
                held_gpu.__exit__(None, None, None)
            raise
        try:
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue  # blank lines and keep-alive comments
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if chunk.get("error"):
                    problem = chunk["error"]
                    problem = problem.get("message") if isinstance(problem, dict) else problem
                    raise LLMError(f"The {self.spec['role']} model stopped with an error: {str(problem)[:300]}")
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if isinstance(delta.get("content"), str):
                        await say(spoken.feed(delta["content"]))
                    for part in delta.get("tool_calls") or []:
                        if not parts:
                            await calling(on_delta)  # her lead-in is complete
                        slot = parts.setdefault(part.get("index") or 0, {"id": "", "name": "", "args": ""})
                        fn = part.get("function") or {}
                        slot["id"] = part.get("id") or slot["id"]
                        slot["name"] = fn.get("name") or slot["name"]
                        piece = fn.get("arguments")
                        slot["args"] += piece if isinstance(piece, str) else json.dumps(piece) if piece else ""
                    finish = choice.get("finish_reason") or finish
        except httpx.HTTPError as e:
            raise LLMError(f"The {self.spec['role']} model's answer broke off ({type(e).__name__}).") from None
        finally:
            await r.aclose()
            if held_gpu:
                held_gpu.__exit__(None, None, None)
        await say(spoken.end())
        _report_openai(self.cfg, self.spec, usage)
        if deciding:
            if held.lstrip().startswith(HAND_OVER_MARK):
                raise HandOver()
            deciding, rest, held = False, held, ""
            await say(rest)   # a short reply that only began like the mark

        if finish == "content_filter" and not text.strip():
            raise Refused()
        calls = []
        if finish != "length":  # a cut-off tool call must not run
            for _, slot in sorted(parts.items()):
                try:
                    args = json.loads(slot["args"]) if slot["args"].strip() else {}
                except ValueError:
                    args = None  # fails validation in the chat loop and is reported back
                calls.append({"id": slot["id"] or f"call_{uuid.uuid4().hex[:24]}", "name": slot["name"], "args": args})
            if not calls and allow_tools:
                text, printed = split_printed_call(text)
                if printed:
                    calls = [{**printed, "id": f"call_{uuid.uuid4().hex[:24]}"}]
        message = {"role": "assistant", "content": text}
        if calls:
            message["tool_calls"] = [
                {
                    "id": c["id"], "type": "function",
                    "function": {
                        "name": c["name"],
                        "arguments": json.dumps(c["args"] if isinstance(c["args"], dict) else {}),
                    },
                }
                for c in calls
            ]
        self.messages.append(message)
        return text, calls

    def add_results(self, results, images=None):
        seen = []
        for call, text, _ in results:
            self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
            seen += (images or {}).get(call["id"]) or []
        if seen and self.sees:
            self.messages.append({"role": "user", "content": _openai_content("(What that tool showed you.)", seen)})


async def _openai_once(cfg, spec, prompt) -> str:
    r = await _openai_post(cfg, spec, {"messages": [{"role": "user", "content": prompt}]}, False)
    try:
        data = json.loads(await r.aread())
    except (ValueError, httpx.HTTPError):
        raise LLMError(f"The {spec['role']} model gave an answer that could not be read.") from None
    finally:
        await r.aclose()
    _report_openai(cfg, spec, data.get("usage"))
    text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


# ---------------------------------------------------------------- shared ----
def _turn(cfg, spec, system, rows, nudge, images):
    """A turn on the backend that serves this role."""
    kind = models.kind(spec)
    if kind == "claude":
        from . import cli  # imported here: cli.py builds on this module

        if cli.usable(cfg):  # "backend": "cli" — the Claude subscription, not the API key
            return cli.CliTurn(cfg, system, rows, nudge, images)
        return ClaudeTurn(cfg, system, rows, nudge, images)
    turn = OllamaTurn if kind == "ollama" else OpenAITurn
    return turn(cfg, system, rows, nudge, images, spec)


class RoutedTurn:
    """A turn whose chat and tool models live on different backends. The rule
    is the one the two Claude models follow: the turn starts on the tool model
    when the message reads like a job or shows a picture, and otherwise on the
    chat model, moving to the tool model for good once the chat model reaches
    for a tool.

    The two backends cannot share a message list, so the turn keeps the
    conversation in the neutral shape, adds what happens to it, and builds the
    tool model's side from that when it takes over."""

    def __init__(self, cfg, system, rows, nudge, images=None, chat=None):
        self.cfg, self.system, self.nudge = cfg, system, nudge
        self.chat = chat   # a spec that talks instead of the chat role's (fast_route.fast_spec)
        self.rows, self.images = list(rows), dict(images or {})
        last_id, last = rows[-1] if rows else (0, {})
        asked = last.get("content", "") if last.get("role") == "user" else ""
        looking = bool(asked) and bool(self.images.get(last_id))
        acting = not nudge and (looking or _looks_like_action(asked) or rough_material(rows))
        if not nudge and fast_route.options(cfg):
            # The owner's rule (fast_route.py): only casual chat starts on the chat model, so real
            # work no longer waits for the chat model to hand it over.
            acting = acting or not fast_route.casual(cfg, asked, looking)
        self.role = "tools" if acting else "chat"
        self.turn = self._build()
        self.moving = False   # the chat model made a call mid-sentence: hand over after it has run

    def _build(self):
        spec = self.chat if self.role == "chat" and self.chat else models.spec(self.cfg, self.role)
        return _turn(self.cfg, spec, self.system, self.rows, self.nudge, self.images)

    def _hand_over(self):
        leave = getattr(self.turn, "abandon", None)
        if leave:
            leave()
        self.role, self.moving = "tools", False
        self.turn = self._build()

    def _note(self, message, pictures=None):
        # Ids between the last stored row and the next one, so nothing that is
        # keyed by row (pictures, the CLI's place in the conversation) is misled.
        row_id = (self.rows[-1][0] if self.rows else 0) + 0.001
        self.rows.append((row_id, message))
        if pictures:
            self.images[row_id] = pictures

    async def step(self, on_delta, allow_tools=True):
        if self.moving:
            self._hand_over()
        if self.role == "chat" and allow_tools:
            spoke = False

            def heard(text):
                nonlocal spoke
                spoke = spoke or bool(text.strip())

            try:
                text, calls = await self.turn.step(_relay(on_delta, heard), allow_tools)
                redo = bool(calls) and not spoke
            except Refused:
                note_refusal(f"the chat model ({models.spec(self.cfg, 'chat').get('model')})",
                             None if spoke else "the tool model")
                if spoke:
                    raise
                redo = True
            except HandOver:
                redo = True   # nothing was shown: the mark is held back
            if redo:
                # Nothing has been said yet, so the tool model redoes this step
                # and is the one that writes the call.
                self._hand_over()
                text, calls = await self.turn.step(on_delta, allow_tools)
            elif calls:
                self.moving = True  # already mid-sentence: her call is kept and run
        else:
            text, calls = await self.turn.step(on_delta, allow_tools)
        message = {"role": "assistant", "content": text}
        if calls:
            message["tool_calls"] = [
                {"id": c["id"], "function": {"name": c["name"], "arguments": c["args"]}} for c in calls
            ]
        self._note(message)
        return text, calls

    def add_results(self, results, images=None):
        for call, text, _ in results:
            self._note(
                {"role": "tool", "tool_name": call["name"], "tool_call_id": call["id"], "content": text},
                (images or {}).get(call["id"]),
            )
        if not self.moving:
            self.turn.add_results(results, **({"images": images} if images else {}))


def make_turn(cfg, system, rows, nudge=None, images=None):
    """system is (stable instructions, changing context). images maps a row id
    to the pictures shown with that message, for the rows that have any."""
    chat, tools = models.spec(cfg, "chat"), models.spec(cfg, "tools")
    row_id, asked = fast_route.last_user_text(rows)
    if not nudge and fast_route.casual(cfg, asked, bool((images or {}).get(row_id))):
        # Small talk (fast_route.py): a faster model answers it when one is set, else the same
        # local model answers without thinking first.
        fast = fast_route.fast_spec(cfg)
        if fast and not models.same(fast, tools):
            return RoutedTurn(cfg, system, rows, nudge, images, chat=fast)
        if (models.same(chat, tools) and models.kind(chat) == "openai" and models.managed(chat)
                and fast_route.quiet_thinking(cfg)):
            return _turn(cfg, {**chat, "quick": True}, system, rows, nudge, images)
    if models.kind(chat) == "claude" == models.kind(tools) or models.same(chat, tools):
        # One backend for the whole turn. Claude switches between its two
        # models by itself (ClaudeTurn and CliTurn), as it always has.
        return _turn(cfg, chat, system, rows, nudge, images)
    return RoutedTurn(cfg, system, rows, nudge, images)


async def complete_once(cfg, prompt: str) -> str:
    """One plain completion by the chat model, used for summarizing old conversation."""
    spec = models.spec(cfg, "chat")
    if models.kind(spec) == "openai":
        return await _openai_once(cfg, spec, prompt)
    if models.kind(spec) == "claude":
        from . import cli

        if cli.usable(cfg):
            try:
                return await cli.complete(cfg, prompt)
            except cli.CliError as e:
                if not cli.api_fallback(cfg):
                    raise
                print(f"[cli] summary goes to the API instead: {e}")
        response = await _client(cfg).messages.create(
            model=cfg["claude_model"],
            max_tokens=16000,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": prompt}],
        )
        _report_claude(cfg, response, cfg["claude_model"])
        return "".join(b.text for b in response.content if b.type == "text").strip()
    r = await _http.post(
        spec["base_url"] + "/api/chat",
        json=_ollama_payload(cfg, spec, [{"role": "user", "content": prompt}], False),
    )
    r.raise_for_status()
    data = r.json()
    _report_ollama(spec, data)
    return (data.get("message") or {}).get("content", "").strip()


def model_label(cfg) -> str:
    label = models.describe(cfg)
    if not models.uses(cfg, "claude"):
        return label
    from . import cli

    both = all(models.kind(models.spec(cfg, role)) == "claude" for role in models.ROLES)
    return f"{label} ({'' if both else 'Claude: '}{cli.billing(cfg)})"


async def check(cfg, role) -> str:
    """Try a role's model as it is set up now, with the tool list a real turn
    sends. Returns what it said; raises with the reason when it cannot be used."""
    spec = models.spec(cfg, role)
    ask = "This is a connection test. Reply with the single word: ready"
    if models.kind(spec) == "claude":
        from . import cli

        # A throwaway call, so the conversation the CLI is holding is not touched.
        view = {**cfg, "claude_model": spec["model"], "claude_tool_model": spec["model"]}
        if cli.usable(view):
            return await cli.complete(view, ask)
        response = await _client(cfg).messages.create(
            model=spec["model"], max_tokens=200, messages=[{"role": "user", "content": ask}],
        )
        _report_claude(cfg, response, spec["model"])
        return "".join(b.text for b in response.content if b.type == "text").strip()

    async def unheard(text):
        pass

    turn = _turn(
        cfg, spec, ("You are being tested by your own system.", ""),
        [(0, {"role": "user", "content": ask})], None, None,
    )
    text, calls = await turn.step(unheard, True)
    return text.strip() or ("(it answered with a tool call)" if calls else "(it answered with nothing)")
