"""Which model plays which part.

Nova has two roles: "chat" talks, "tools" does things (see the routing notes in
llm.py). Each role is a small spec:

    {"provider": "openrouter", "model": "openai/gpt-5-mini",
     "base_url": "https://openrouter.ai/api/v1", "vision": true}

Out of the box both roles come from config.json exactly as before
(claude_model and claude_tool_model, or ollama_model). Choices made under the
gear are kept in data/models.json and laid over those; delete that file, or
press Reset there, to go back.

API keys are never in that file, in config.json or in anything sent to a
model or to the page. Each role's key is one line in its own file under
%LOCALAPPDATA%\\waifu, outside the project folder (and so outside OneDrive):
chat-model.key and tools-model.key. The settings panel can write a key there
but can never read one back.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from .sphere_kit import write_json

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "data" / "models.json"
KEY_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu"
ROLES = ("chat", "tools")

# kind is the backend in llm.py that speaks to it: "claude" (the API or the
# CLI, as "backend" in config.json says), "ollama" (Ollama's own API) or
# "openai" (anything that serves /chat/completions the way OpenAI does).
PROVIDERS = {
    "claude": {"label": "Claude", "kind": "claude", "vision": True},
    "openai": {
        "label": "OpenAI", "kind": "openai", "vision": True,
        "base_url": "https://api.openai.com/v1", "env": "OPENAI_API_KEY",
    },
    "openrouter": {
        "label": "OpenRouter", "kind": "openai", "vision": True,
        "base_url": "https://openrouter.ai/api/v1", "env": "OPENROUTER_API_KEY",
    },
    "lmstudio": {
        "label": "LM Studio (local)", "kind": "openai", "vision": False,
        "base_url": "http://127.0.0.1:1234/v1",
    },
    "ollama": {
        "label": "Ollama (local)", "kind": "ollama", "vision": False,
        "base_url": "http://127.0.0.1:11434",
    },
    # The Player2 desktop app (https://player2.game) serves this while it is
    # running and signed in. No key: it bills the user's Joules there. The app
    # answers with the chat model chosen in it, whatever name is sent, and
    # reports no token counts. It only talks: her tool list (about 5,000 tokens)
    # would be paid for on every line of chat, so it is not sent.
    "player2": {
        "label": "Player2 app (local)", "kind": "openai", "vision": False,
        "base_url": "http://127.0.0.1:4315/v1", "model": "player2", "tools": False,
        "errors": {
            401: "Player2 says nobody is signed in. Sign in to the Player2 app.",
            402: "Player2 is out of Joules. Top up in the Player2 app.",
        },
        "unreachable": "Can't reach the Player2 app. Open it and sign in.",
    },
    # Local models served by llama-server, which Nova starts on the first
    # request and stops when idle (local_llama.py). "managed" is the prefix of
    # their settings in config.json (qwen_model, qwen4_model, ...). The address
    # is picked at each start, so base_url here is only a marker.
    #
    # The 4B the vault already keeps on disk only talks: her tool list would not
    # fit its context. As the chat model beside a tool model it passes jobs over
    # (llm.HAND_OVER).
    "qwen": {
        "label": "Qwen3-VL 4B (local)", "kind": "openai", "vision": False,
        "base_url": "http://127.0.0.1/v1", "model": "qwen3-vl-4b", "tools": False, "managed": "qwen",
        "no_emoji": True,
    },
    # Huihui's abliterated Qwen4-35B-A3B: large enough to use her tools, so it
    # can be the tool model. Mostly in RAM (8 GB of GPU holds only part of it).
    "qwen4": {
        "label": "Qwen4 35B abliterated (local)", "kind": "openai", "vision": True,
        "base_url": "http://127.0.0.1/v1", "model": "qwen4-35b-a3b", "managed": "qwen4",
        "no_emoji": True, "note": "candour",
    },
    "custom": {
        "label": "Other (OpenAI-compatible)", "kind": "openai", "vision": False, "base_url": "",
    },
}
CLAUDE_MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2"]

_base = {}  # the roles as config.json alone describes them


class Invalid(ValueError):
    """A setting that cannot be used; the message is shown under the gear."""


# ------------------------------------------------------------------ specs ----
def _defaults(cfg) -> dict:
    if cfg.get("provider", "claude") == "claude":
        chat = cfg["claude_model"]
        return {
            "chat": {"provider": "claude", "model": chat},
            "tools": {"provider": "claude", "model": cfg.get("claude_tool_model") or chat},
        }
    local = {
        "provider": "ollama", "model": cfg["ollama_model"],
        "base_url": cfg.get("ollama_url") or PROVIDERS["ollama"]["base_url"],
        "vision": bool(cfg.get("ollama_vision")),
    }
    return {"chat": dict(local), "tools": dict(local)}


def _clean(role, given) -> dict:
    """One role's spec, checked and in its stored shape."""
    if not isinstance(given, dict):
        raise Invalid(f"{role}: expected an object")
    provider = str(given.get("provider") or "").strip().lower()
    if provider not in PROVIDERS:
        raise Invalid(f"{role}: unknown provider '{provider}'")
    about = PROVIDERS[provider]
    model = str(given.get("model") or about.get("model") or "").strip()
    if not model or len(model) > 200:
        raise Invalid(f"{role}: give a model name")
    spec = {"provider": provider, "model": model}
    if role == "tools" and not about.get("tools", True):
        raise Invalid(f"tools: {about['label']} only talks and cannot use her tools; pick another tool model")
    if about["kind"] == "claude":
        return spec  # reached the way config.json says; no address or key of its own
    if about.get("managed"):
        given = {**given, "base_url": about["base_url"], "vision": about["vision"]}
    url = str(given.get("base_url") or about["base_url"]).strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Invalid(f"{role}: the base URL must start with http:// or https://")
    if about["kind"] == "openai" and not parts.path.strip("/"):
        url += "/v1"  # http://127.0.0.1:1234 means http://127.0.0.1:1234/v1
    spec["base_url"] = url
    spec["vision"] = bool(given.get("vision", about["vision"]))
    if isinstance(given.get("extra"), dict):
        spec["extra"] = given["extra"]  # added to each request as is, e.g. {"temperature": 0.8}
    if given.get("key_file"):
        spec["key_file"] = str(given["key_file"])
    return spec


def _apply(cfg, chosen):
    """Put the roles in cfg, along with the older keys the Claude backends read."""
    cfg["models"] = chosen
    chat, tools = chosen["chat"], chosen["tools"]
    if "claude" in (chat["provider"], tools["provider"]):
        # With one role on Claude, both of these name that role's model, so the
        # Claude backends never switch model by themselves.
        cfg["provider"] = "claude"
        cfg["claude_model"] = (chat if chat["provider"] == "claude" else tools)["model"]
        cfg["claude_tool_model"] = (tools if tools["provider"] == "claude" else chat)["model"]
    else:
        cfg["provider"] = chat["provider"]


def load(cfg):
    """Called once at start: config.json's own choice, then data/models.json over it."""
    global _base
    _base = _defaults(cfg)
    chosen = {role: dict(spec) for role, spec in _base.items()}
    try:
        saved = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    for role in ROLES:
        if isinstance(saved, dict) and role in saved:
            try:
                chosen[role] = _clean(role, saved[role])
            except Invalid as e:
                print(f"[models] data/models.json ignored for {e}")
    _apply(cfg, chosen)


def spec(cfg, role) -> dict:
    return {**cfg["models"][role], "role": role}


def kind(spec) -> str:
    return PROVIDERS[spec["provider"]]["kind"]


def takes_tools(spec) -> bool:
    """False for a provider that is only ever given conversation."""
    return PROVIDERS[spec["provider"]].get("tools", True)


def managed(spec) -> str:
    """The config prefix of a provider whose server Nova starts herself
    (local_llama.py), else ""."""
    return PROVIDERS[spec["provider"]].get("managed") or ""


def uses(cfg, which) -> bool:
    return any(kind(cfg["models"][role]) == which for role in ROLES)


def same(a, b) -> bool:
    """Do two specs name the same model at the same address?"""
    return all(a.get(k) == b.get(k) for k in ("provider", "model", "base_url"))


def is_local(url) -> bool:
    host = urlsplit(url or "").hostname or ""
    return host in ("127.0.0.1", "localhost", "::1") or host.endswith(".local")


def can_see(cfg, role) -> bool:
    chosen = cfg["models"][role]
    return kind(chosen) == "claude" or bool(chosen.get("vision"))


# ------------------------------------------------------------------- keys ----
def key_file(cfg, role) -> Path:
    return Path(cfg["models"][role].get("key_file") or KEY_DIR / f"{role}-model.key")


def _read(path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def key(cfg, role) -> str:
    """The role's API key: its own file, else the other role's when both use
    the same address, else the provider's usual environment variable. Empty
    for a local server that needs none."""
    chosen = cfg["models"][role]
    found = _read(key_file(cfg, role))
    if not found:
        other = next(r for r in ROLES if r != role)
        if cfg["models"][other].get("base_url") == chosen.get("base_url"):
            found = _read(key_file(cfg, other))
    # The provider-wide keys below go only to that provider's own address,
    # never to a base URL someone typed in.
    preset = PROVIDERS[chosen["provider"]].get("base_url")
    if not found and preset and chosen.get("base_url") == preset:
        env = PROVIDERS[chosen["provider"]].get("env")
        found = os.environ.get(env, "").strip() if env else ""
        if not found and chosen["provider"] == "openai":
            found = _read(KEY_DIR / "openai.key")  # an older key file, if one is still there
    return found


def _write_key(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value.strip() + "\n", encoding="utf-8")


# --------------------------------------------------------------- settings ----
def save(cfg, body):
    """Take the roles as the settings panel sends them. A "key" beside a role
    goes to that role's key file and nowhere else; an empty one leaves the
    file alone. Raises Invalid, having changed nothing."""
    if not isinstance(body, dict):
        raise Invalid("expected an object")
    chosen, keys = {}, {}
    for role in ROLES:
        given = body.get(role)
        if given is None:
            chosen[role] = dict(cfg["models"][role])
            continue
        if isinstance(given, dict):
            # The page never sets these two, and nothing that calls this may:
            # key_file names a file to write the key to (any path would do) and
            # a file whose contents are sent as the key. Only data/models.json,
            # edited by hand, sets them; they carry over from it here.
            given = {k: v for k, v in given.items() if k not in ("extra", "key_file")}
            given.update({
                k: cfg["models"][role][k] for k in ("extra", "key_file") if k in cfg["models"][role]
            })
        chosen[role] = _clean(role, given)
        new_key = str(given.get("key") or "").strip()
        if new_key:
            if "base_url" not in chosen[role]:
                raise Invalid(f"{role}: Claude does not take a key here")
            if len(new_key) > 500 or any(c.isspace() for c in new_key):
                raise Invalid(f"{role}: that does not look like an API key")
            keys[role] = new_key
    one, two = (managed(chosen[r]) for r in ROLES)
    if one and two and one != two:
        raise Invalid("two local models cannot take turns on one GPU (each would unload the other); "
                      "use the same one for chat and tools")
    for role in ROLES:
        before, path = cfg["models"][role], key_file(cfg, role)
        other = next(r for r in ROLES if r != role)
        moved = before.get("base_url") and before.get("base_url") != chosen[role].get("base_url")
        if moved and not before.get("key_file") and _read(path):
            # A key saved for one address is never sent to another. If the other
            # role stays at that address and was borrowing this key, it keeps it.
            if (
                chosen[other].get("base_url") == before["base_url"]
                and other not in keys and not _read(key_file(cfg, other))
            ):
                _write_key(key_file(cfg, other), _read(path))
            path.unlink(missing_ok=True)
        if role in keys:
            _write_key(Path(chosen[role].get("key_file") or KEY_DIR / f"{role}-model.key"), keys[role])
    FILE.parent.mkdir(exist_ok=True)
    write_json(FILE, chosen, pretty=True)
    _apply(cfg, chosen)


def reset(cfg):
    """Back to what config.json says. The key files are left where they are."""
    FILE.unlink(missing_ok=True)
    _apply(cfg, {role: dict(spec) for role, spec in _base.items()})


def public(cfg) -> dict:
    """Everything the settings panel shows. Never a key: only whether one is set."""
    roles = {}
    for role in ROLES:
        chosen = cfg["models"][role]
        roles[role] = {
            "provider": chosen["provider"],
            "model": chosen["model"],
            "base_url": chosen.get("base_url", ""),
            "vision": can_see(cfg, role),
            "has_key": bool(chosen.get("base_url")) and bool(key(cfg, role)),
            "key_file": str(key_file(cfg, role)),
        }
    return {
        "roles": roles,
        "providers": [
            {
                "id": name, "label": p["label"], "kind": p["kind"],
                "base_url": p.get("base_url", ""), "vision": p["vision"],
                "model": p.get("model", ""),  # set when the provider picks the model itself
                "managed": bool(p.get("managed")),  # Nova runs its server: no URL or key to give
            }
            for name, p in PROVIDERS.items()
        ],
        "claude_models": CLAUDE_MODELS,
        "claude_backend": cfg.get("backend") or "api",
        "custom": FILE.is_file(),
    }


def name(spec) -> str:
    """A role's model as a person would say it."""
    if kind(spec) == "claude":
        return spec["model"]
    where = "local" if is_local(spec.get("base_url")) else PROVIDERS[spec["provider"]]["label"]
    if spec["provider"] == "custom" and where != "local":
        where = urlsplit(spec["base_url"]).hostname
    return f"{spec['model']} ({where})"


def describe(cfg) -> str:
    chat, tools = cfg["models"]["chat"], cfg["models"]["tools"]
    if same(chat, tools):
        return name(chat)
    return f"{name(chat)} for chat, {name(tools)} for tools"
