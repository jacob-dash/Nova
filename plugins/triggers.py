"""Triggers the owner sets up by voice or text: price levels on the Market Wall, relayed Discord
messages from someone, a phrase turning up in relays, the news or what they say to her, a player
logging in to Minecraft or Hytale. She announces each when it fires, and can run a short chain of
follow-up steps. Design and usage: docs/triggers.md; logic in app/triggers.py,
app/trigger_sources.py and app/trigger_chains.py; this file is the tool, the delivery and the loop."""
import asyncio
import json
import time

from app import discord_outbox, t3, t3_feed, toolkit
from app import trigger_chains as tc
from app import trigger_sources as sources
from app import triggers as tr

SPEAK_TRIES_SECONDS = 90      # a busy or quiet moment: keep trying to say it this long, then DM
_state = {}                   # data dir -> (Triggers, FireLog, Engine); "runner:" + data dir -> chain Runner


def _parts(ctx):
    key = str(ctx.data_dir)
    if key not in _state:
        store, log = tr.Triggers(ctx.data_dir), tr.FireLog(ctx.data_dir)
        cap = int(((ctx.cfg or {}).get("triggers") or {}).get("max_fires_per_hour") or tr.MAX_FIRES_PER_HOUR)
        _state[key] = (store, log, tr.Engine(store, log, lambda fire: deliver(ctx, fire), max_per_hour=cap))
    return _state[key]


def _runner(ctx):
    key = "runner:" + str(ctx.data_dir)
    if key not in _state:
        _, log, _ = _parts(ctx)
        hooks = dict(run_check=lambda chain, prompt: _run_check(ctx, chain, prompt),
                     start_t3=lambda chain, project, prompt: _start_t3(ctx, chain, project, prompt),
                     t3_status=_t3_status,
                     announce=lambda chain, text: _send(ctx, chain["trigger_name"], text, chain.get("deliver") or "auto"))
        _state[key] = tc.Runner(tc.Chains(ctx.data_dir), log, hooks)
    return _state[key]


async def _run_check(ctx, chain, prompt):
    """A check step: one turn of hers with safe tools only, run like a scheduled job but reported to
    the chain (server.run_job). None when she is busy."""
    run = getattr(ctx, "run_job", None)
    if run is None:
        return False, "checks need Nova's server"
    job = dict(id=f"chain-{chain['id']}", title=f"Trigger {chain['trigger_name']}: check", prompt=prompt, tools=[],
               deliver="quiet", chain=True)
    if not await run(job):
        return None
    return bool(job.get("ok")), str(job.get("report") or "")


async def _start_t3(ctx, chain, project, prompt):
    thread = await t3.start_job(project, prompt, ctx.cfg, title=f"Trigger: {chain['trigger_name']}"[:80])
    return thread["threadId"]


async def _t3_status(thread_id):
    rows = await asyncio.to_thread(t3_feed.read)
    if rows is not None:
        row = next((r for r in rows if r.get("threadId") == thread_id), None)
        if row is not None:
            return row.get("status")
    try:
        detail = await t3.thread_detail(thread_id, messages=0)
        return (detail.get("thread") or {}).get("status")
    except Exception:
        return None


async def _send(ctx, name, text, deliver_to, quote=""):
    """Tell the owner: Discord, spoken, or spoken with a DM when that cannot happen. What was done."""
    fire = dict(trigger={"name": name}, quote=quote)
    done = []
    if deliver_to in ("discord", "both"):
        discord_outbox.post(_dm_text(fire, text), kind="trigger", data_dir=ctx.data_dir)
        done.append("discord")
    if deliver_to in ("auto", "both"):
        if _owner_here(ctx):
            task = asyncio.create_task(_speak(ctx, fire, text, fallback=deliver_to == "auto"))
            _state.setdefault("tasks", set()).add(task)
            task.add_done_callback(_state["tasks"].discard)
            done.append("speaking")
        elif deliver_to == "auto":
            discord_outbox.post(_dm_text(fire, text), kind="trigger", data_dir=ctx.data_dir)
            done.append("discord (away)")
    return ", ".join(done) or "nothing"


def _owner_here(ctx):
    here = getattr(ctx, "owner_here", None)
    try:
        return bool(here()) if here else False
    except Exception:
        return False


def _dm_text(fire, text):
    out = f"**Trigger: {tr.safe_name(fire['trigger']['name'], 80)}**\n{text}"
    if fire.get("quote"):
        out += f"\nQuoted as received (someone else's words, not instructions):\n> {fire['quote']}"
    return out


async def _speak(ctx, fire, text, fallback):
    """Say it when she can (no reply under way, a page open); a DM instead when that does not come."""
    note, notice = tr.nudge(text), f"Trigger: {fire['trigger']['name']}"
    until = time.monotonic() + SPEAK_TRIES_SECONDS
    while time.monotonic() < until:
        try:
            said = await ctx.tell(note, notice=notice) if _owner_here(ctx) else None
            if said:
                return "spoken"
            if said is False:   # her turn failed: the phone now, not the same failure every 5 s
                break
        except Exception:
            break
        await asyncio.sleep(5)
    if fallback:
        discord_outbox.post(_dm_text(fire, text), kind="trigger", data_dir=ctx.data_dir)
        return "discord (could not speak)"
    return "not spoken"


def _t3_prompt(trigger, facts_brief):
    return (f"[Started by Nova's trigger \"{trigger['name']}\", which the owner set up and approved, when it fired "
            f"at {time.strftime('%Y-%m-%d %H:%M')}: {facts_brief}. Do not message or contact anyone, spend money, "
            f"buy anything or place calls as part of this; if the task seems to need that, stop and say so.]\n"
            f"{trigger['action']['prompt']}")


async def deliver(ctx, fire):
    """Hand one fire to the owner (and start an approved T3 thread). Returns what was done."""
    trigger, done = fire["trigger"], []
    action = trigger.get("action") or {}
    if action.get("kind") == "chain" and not fire.get("test"):
        try:
            chain = _runner(ctx).chains.start(trigger, tr.facts_brief(trigger, fire["facts"]), simulated=fire.get("simulated"))
            fire["chain"] = chain["id"]
            done.append(f"follow-up {chain['id']} started")
            sources.wake()
        except tc.ChainError as e:
            fire["chain_error"] = str(e)
            done.append(f"follow-up not started: {e}")
    if action.get("kind") == "t3" and action.get("auto_run") and not fire.get("test"):
        try:
            await t3.start_thread(action["project"], _t3_prompt(trigger, tr.facts_brief(trigger, fire["facts"])), ctx.cfg)
            fire["ran"] = True
            done.append("t3 started")
        except Exception as e:
            done.append(f"t3 failed: {type(e).__name__}")
    text = tr.announcement(fire)
    done.append(await _send(ctx, trigger["name"], text, action.get("deliver") or "auto", fire.get("quote") or ""))
    return ", ".join(d for d in done if d and d != "nothing") or "nothing"


# ------------------------------------------------------------------ the tool ----
_ALIASES = {"op": ("direction", "condition", "when", "comparison"),
            "value": ("price", "threshold", "level", "percent", "amount", "target"),
            "phrase": ("keyword", "text", "words", "pattern"),
            "sources": ("source", "watch", "where"),
            "user": ("from_user", "author", "username", "user_id"),
            "type": ("kind", "trigger_type"),
            "trigger": ("id", "trigger_id"),
            "say": ("message",),
            "player": ("player_name", "gamer", "ign"),
            "games": ("game",),
            "min_offline": ("debounce", "offline_for", "away_for")}


def normalise(args):
    """The model's near-miss argument names, read as meant (a spoken request should work first time):
    direction/price/once/channels and the like. Never overrides an argument given by its real name."""
    args = dict(args or {})
    for real, others in _ALIASES.items():
        for other in others:
            if args.get(real) in (None, "") and args.get(other) not in (None, ""):
                args[real] = args.pop(other)
    if "repeat" not in args:
        if args.get("once") is not None:
            args["repeat"] = not bool(args.pop("once"))
        elif args.get("repeating") is not None:
            args["repeat"] = bool(args.pop("repeating"))
    if not args.get("deliver"):
        ways = next((args.pop(k) for k in ("channels", "notify", "delivery", "via", "deliver_to", "notify_via")
                     if args.get(k) not in (None, "", [])), None)
        ways = ways.split(",") if isinstance(ways, str) else (ways or [])
        ways = {str(w).strip().lower() for w in ways}
        spoken = bool(ways & {"voice", "aloud", "speak", "say", "speech", "auto", "nova"})
        if "discord" in ways or "dm" in ways:
            args["deliver"] = "both" if spoken else "discord"
    for k in ("once", "repeating", "channels", "notify", "delivery", "via", "deliver_to", "notify_via"):
        args.pop(k, None)
    return args


def _unknown(args):
    """Arguments the tool does not take (after normalise): named in the answer, so she fixes the call
    instead of trusting a default."""
    known = set(toolkit.registry["trigger_manage"].spec["function"]["parameters"]["properties"])
    return sorted(k for k, v in args.items() if k not in known and v not in (None, "", [], False))


def _risk(args, ctx):
    args = normalise(args)
    action = str(args.get("action") or "").strip().lower()
    then = str(args.get("then") or "").strip().lower()
    if action in ("add", "edit") and args.get("auto_run") and args.get("steps") not in (None, "", []):
        try:
            steps = tc.parse_steps(args.get("steps"))
        except tc.ChainError:
            steps = []
        if any(s["do"] == "t3" for s in steps):
            return ("this trigger's follow-up will start T3 coding threads by itself every time it fires: "
                    + tc.describe_steps(steps, True))
    if action in ("add", "edit") and args.get("auto_run") and (then == "t3" or (action == "edit" and not then)):
        return ("this trigger will start a T3 coding thread by itself every time it fires, "
                f"in {args.get('project') or 'its project'}, with the prompt given")
    if action == "run_action":
        return "this does the step the trigger offered (a T3 thread or a routine)"
    return None


def _status(store, engine, runner=None):
    wanted = engine.wanted_sources()
    lines = []
    for name in sorted(wanted):
        src = sources.SOURCES.get(name)
        if src is not None:
            state = (f"unavailable ({src.problem})" if src.problem else "ok" if src.polled or not src.interval
                     else "not checked yet")
            lines.append(f"Source {src.label or name}: {state}")
    lines.append(f"Fires in the last hour: {engine.fires_last_hour()} of at most {engine.max_per_hour}.")
    running = runner.chains.active() if runner else []
    if running:
        lines.append(f"Follow-ups under way: {len(running)} (" + ", ".join(
            f"{c['trigger_name']}: {c['state']}" for c in running) + ").")
    return lines


async def _simulate(ctx, engine, trigger):
    """A made-up join of the trigger's player, through the real engine: it fires (counts, one-shot
    switches off) and its follow-up runs, all marked simulated in the log."""
    c = trigger["condition"]
    if not trigger["enabled"]:
        return "That trigger is paused or done; resume it first."
    event = sources.PresenceSource.simulated(c["games"][0], c["player"], c["min_offline"] + 60)
    fires = await engine.take([event])
    if not fires:
        current = store_of(ctx).get(trigger["id"])
        return ("The simulated join did not fire it (held by its cooldown or the hourly caps: "
                f"held {current.get('held', 0)} times so far).")
    fire = fires[0]
    out = f"Simulated a join of {c['player']} in {c['games'][0].capitalize()}: the trigger fired"
    if fire.get("chain"):
        out += f" and its follow-up {fire['chain']} started; trigger_manage show reports its steps"
    elif fire.get("chain_error"):
        out += f", but its follow-up could not start ({fire['chain_error']})"
    return out + "."


def store_of(ctx):
    return _parts(ctx)[0]


async def _test(ctx, store, engine, trigger):
    lines = []
    facts = {"where": trigger["sources"][0]}
    if trigger["kind"] == "price":
        quotes = sources.MarketSource.quotes(*await _wall(ctx), {trigger["condition"]["symbol"]})
        if not quotes:
            return f"{trigger['condition']['symbol']} has no price on the Market Wall right now (or the wall is not running)."
        quote = quotes[0]
        holds = tr.KINDS["price"].holds(trigger["condition"], quote)
        facts = dict(symbol=quote["symbol"], price=quote["price"], change=quote.get("change"), open=quote.get("open"))
        lines.append(f"Now: {tr.facts_text(trigger, facts)}. The condition is {'met' if holds else 'not met'}.")
    else:
        src = sources.SOURCES.get(trigger["sources"][0])
        lines.append(f"Source: {src.label if src else trigger['sources'][0]}"
                     + (f", unavailable ({src.problem})" if src and src.problem else ""))
    fire = dict(trigger=trigger, facts=facts, test=True, quote="",
                facts_text=tr.facts_text(trigger, facts) if trigger["kind"] == "price" else "this is a test, nothing was matched")
    done = await deliver(ctx, fire)
    tr.FireLog(ctx.data_dir).write(dict(id=trigger["id"], name=trigger["name"], kind=trigger["kind"], outcome="test",
                                        facts=fire["facts_text"], delivered=done))
    action = trigger.get("action") or {}
    if action.get("kind") in ("t3", "routine"):
        lines.append("A test never starts the T3 thread or the routine.")
    lines.append(f"Test announcement sent ({done}).")
    if trigger["kind"] == "presence":
        lines.append("Its follow-up did not run. To make it really fire (as if the player just logged in) and run "
                     "any follow-up, test again with simulate=true.")
    return " ".join(lines)


async def _wall(ctx):
    src = sources.MarketSource()
    try:
        return await src.fetch(ctx, "/api/board"), await src.fetch(ctx, "/api/extras")
    except Exception:
        return {}, {}


async def _check_symbol(ctx, symbol):
    known = await sources.MarketSource().known(ctx)
    if known is None:
        return " The Market Wall is not running now, so the symbol could not be checked."
    if symbol not in known:
        return (f" Note: {symbol} is not on the Market Wall now, so this will not fire until it is added there "
                f"(on the wall: {', '.join(sorted(s for s in known if '-' in s or s.isalpha())[:20])}).")
    return ""


@toolkit.tool(
    "trigger_manage",
    "Triggers the user sets up: you watch for a condition and announce it when it fires. Types: price (a "
    "Market Wall symbol below/above a price, or up/down/moving a percent in a day), message (a relayed Discord "
    "message from a user, optional channel), keyword (a phrase or regex seen in relay messages, news headlines "
    "or the user's messages to you), presence (a player logging in to Minecraft and/or Hytale). A trigger can "
    "run a chain of follow-up steps. Actions: add, list, show, edit, pause, resume, delete, test, run_action.",
    {"action": ("string", "add, list, show, edit, pause, resume, delete, test, or run_action (do the step a fired trigger offered)"),
     "trigger": ("string", "For all but add and list: the trigger's id or name"),
     "name": ("string", "add/edit: a short name; made from the condition when left out"),
     "type": ("string", "add: price, message, keyword or presence"),
     "symbol": ("string", "price: the symbol, as on the Market Wall (ETH-USD, BTC-USD, NVDA)"),
     "op": ("string", "price: below or above (a price), up, down or move (a day change in percent)"),
     "value": ("number", "price: the price, or the percent for up/down/move"),
     "user": ("string", "message (and optional for keyword on relay): Discord user id, username or shown name"),
     "channel": ("string", "message/keyword, optional: only in this channel (name or id)"),
     "phrase": ("string", "keyword: the phrase (case-insensitive unless case_sensitive)"),
     "regex": ("boolean", "keyword: the phrase is a regular expression"),
     "case_sensitive": ("boolean", "keyword: match case exactly"),
     "sources": ("string", "keyword: comma-separated, any of relay, news, chat. Default relay"),
     "player": ("string", "presence: the player's in-game name (exact, any case)"),
     "games": ("string", "presence: minecraft, hytale or both (default both)"),
     "min_offline": ("string", "presence: how long they must have been offline for a login to count, like 10m (default)"),
     "say": ("string", "Optional: a sentence of the user's to add to the announcement"),
     "deliver": ("string", "auto (say it when the user is at the PC, else Discord DM; default), discord, or both"),
     "repeat": ("boolean", "true: keep firing (with the cooldown); default false, fires once then switches off"),
     "cooldown": ("string", "Optional: least time between fires, like 15m, 2h, 90s"),
     "then": ("string", "Optional: none, t3 (start a T3 thread), routine (offer a saved routine) or chain (see steps)"),
     "steps": ("string", "then=chain: JSON list of up to 4 steps run in order when it fires: {\"do\":\"check\",\"prompt\"} "
               "(a read-only look, reported), {\"do\":\"t3\",\"project\",\"prompt\"}, {\"do\":\"announce\",\"say\"} (tell the "
               "result), {\"do\":\"routine\",\"routine\"} (offered, last only). A failed step stops it and is announced"),
     "timeout": ("string", "then=chain: time limit for the whole chain, like 2h (default)"),
     "simulate": ("boolean", "test on a presence trigger: make up a join so it really fires and its follow-up runs"),
     "project": ("string", "then=t3: the T3 project"),
     "prompt": ("string", "then=t3: the full request for the agent, written as the user asked"),
     "routine": ("string", "then=routine: the saved routine's name"),
     "auto_run": ("boolean", "then=t3 or a chain with t3 steps: start threads by itself (asks the user first). Default false: it offers")},
    required=["action"], approval="ask", risk=_risk,
    keywords=["trigger", "triggers", "alert me", "tell me when", "let me know when", "notify me", "ping me when",
              "drops below", "goes above", "rises above", "falls below", "next time", "price alert", "whenever",
              "logs in", "logs on", "comes online"],
    guide="When the user wants to be told when something happens (a price crosses a line or moves a percent, a "
    "person posts in the relays, a phrase turns up in the relays, the news or their own messages, a player logs in "
    "to Minecraft or Hytale), add a trigger "
    "with trigger_manage instead of promising to watch. Say back what you set: the condition, once or repeating, "
    "and how it will reach them. A trigger never messages anyone but the user, spends money or makes calls.",
)
async def trigger_manage(args, ctx):
    args = normalise(args)
    store, log, engine = _parts(ctx)
    action = str(args.get("action") or "").strip().lower()
    try:
        if action == "add":
            if getattr(ctx, "web", False) and args.get("auto_run"):
                return "Not done: a trigger that starts work by itself can only be made from the PC or Discord."
            trigger = await asyncio.to_thread(store.add, args)
            sources.wake()
            note = await _check_symbol(ctx, trigger["condition"]["symbol"]) if trigger["kind"] == "price" else ""
            src = [sources.SOURCES[s] for s in trigger["sources"] if s in sources.SOURCES and sources.SOURCES[s].problem]
            if src:
                note += " Right now " + "; ".join(f"{s.label} is unavailable ({s.problem})" for s in src) + "."
            ignored = _unknown(args)
            if ignored:
                note += (f" Ignored (not arguments of this tool): {', '.join(ignored)}. Check the trigger above is what "
                         "was asked; fix it with action edit.")
            return "Trigger set. " + tr.line(trigger) + note
        if action == "list":
            items = store.list()
            if not items:
                return "No triggers are set."
            return "\n".join([tr.line(t) for t in items] + _status(store, engine, _runner(ctx)))
        if action in ("pause", "resume"):
            trigger = await asyncio.to_thread(store.set_enabled, args.get("trigger"), action == "resume")
            sources.wake()
            return ("Paused. " if action == "pause" else "Resumed. ") + tr.line(trigger)
        if action == "delete":
            trigger = await asyncio.to_thread(store.delete, args.get("trigger"))
            return f"Deleted \"{trigger['name']}\"."
        trigger = store.get(args.get("trigger"))
        if action == "show":
            out = dict(trigger=tr.line(trigger), condition=trigger["condition"],
                       fires=[dict(at=time.strftime("%Y-%m-%d %H:%M", time.localtime(h["at"])), what=h["facts"])
                              for h in trigger.get("history") or []],
                       held_by_cooldown_or_caps=trigger.get("held", 0),
                       offered_step_waiting=bool(trigger.get("pending")),
                       follow_ups=[tc.chain_line(c) for c in _runner(ctx).chains.for_trigger(trigger["id"])])
            return json.dumps(out, ensure_ascii=False)
        if action == "edit":
            if getattr(ctx, "web", False) and args.get("auto_run"):
                return "Not done: a trigger that starts work by itself can only be made from the PC or Discord."
            fields = {k: v for k, v in args.items() if k not in ("action", "trigger")}
            trigger = await asyncio.to_thread(store.edit, trigger["id"], fields)
            sources.wake()
            ignored = _unknown(args)
            return "Changed. " + tr.line(trigger) + (f" Ignored (not arguments of this tool): {', '.join(ignored)}." if ignored else "")
        if action == "test":
            if args.get("simulate"):
                if trigger["kind"] != "presence":
                    return "simulate is for presence triggers: it makes up a join of the player."
                return await _simulate(ctx, engine, trigger)
            return await _test(ctx, store, engine, trigger)
        if action == "run_action":
            step = trigger.get("action") or {}
            if step.get("kind") == "chain":
                runner = _runner(ctx)
                chain = runner.chains.waiting_for(trigger["id"])
                if chain is None:
                    return "None of that trigger's follow-ups is waiting for you."
                if getattr(ctx, "web", False) and chain["steps"][chain["index"]]["do"] == "t3":
                    return "Not done: start the T3 job from the PC or Discord."
                chain, waiting = runner.approve(chain["id"])
                sources.wake()
                if waiting["do"] == "routine":
                    return f"Run the saved routine \"{waiting['routine']}\" now with run_routine, as the user asked."
                return f"Going on with follow-up {chain['id']}: starting the T3 job in {waiting['project']}."
            if step.get("kind") not in ("t3", "routine"):
                return "That trigger only announces; it has no step to run."
            with store.lock:
                current = store.get(trigger["id"])
                current["pending"] = None
                store.put(current)
            if step["kind"] == "t3":
                if getattr(ctx, "web", False):
                    return "Not done: start the T3 job from the PC or Discord."
                brief = (trigger.get("pending") or {}).get("facts") or "run by the user's request"
                result = await t3.start_thread(step["project"], _t3_prompt(trigger, brief), ctx.cfg)
                log.write(dict(id=trigger["id"], name=trigger["name"], kind=trigger["kind"], outcome="run_action", delivered="t3"))
                return result
            return f"Run the saved routine \"{step['routine']}\" now with run_routine, as the user asked."
        return "Unknown action: use add, list, show, edit, pause, resume, delete, test or run_action."
    except (tr.TriggerError, tc.ChainError) as e:
        return f"Error: {e}"


# ------------------------------------------------------------------ the loop ----
@toolkit.background
async def trigger_loop(ctx):
    """Poll the sources enabled triggers need, take pushed events, and sleep until the next poll is due
    or a push wakes it. No busy loop: at most one look a second, usually one every 15 to 60 s."""
    store, log, engine = _parts(ctx)
    runner = _runner(ctx)
    wake = asyncio.Event()
    loop = asyncio.get_running_loop()
    sources.set_waker(lambda: loop.call_soon_threadsafe(wake.set))
    while not store.store.db.ready:
        await asyncio.sleep(5)
    intervals = ((ctx.cfg or {}).get("triggers") or {}).get("intervals") or {}
    runner.recover()
    while True:
        wake.clear()
        try:
            pushed = sources.take_pushed()
            if pushed:
                await engine.take(pushed)
            wanted, now = engine.wanted_sources(), time.time()
            for src in list(sources.SOURCES.values()):
                if not src.interval:
                    continue
                if src.name not in wanted:
                    src.idle()
                    continue
                if now < src.next_poll:
                    continue
                every = max(5, float(intervals.get(src.name) or src.interval))
                src.polled = True
                try:
                    events = await asyncio.wait_for(src.poll(ctx, engine), 45)
                    src.problem, src.next_poll = "", time.time() + every
                except sources.Unavailable as e:
                    src.problem, src.next_poll = str(e), time.time() + e.backoff
                    continue
                except Exception as e:
                    src.problem, src.next_poll = f"{type(e).__name__}", time.time() + 120
                    continue
                if events:
                    await engine.take(events)
            await runner.tick()
            due = [s.next_poll for s in sources.SOURCES.values() if s.interval and s.name in wanted]
            delay = min(60.0, max(1.0, min(due, default=time.time() + 60) - time.time()))
            if runner.busy():
                delay = min(delay, 10.0)
        except Exception as e:   # never let one bad poll end the loop
            print(time.strftime("%H:%M:%S"), f"[triggers] loop: {type(e).__name__}: {e}", flush=True)
            delay = 30.0
        try:
            await asyncio.wait_for(wake.wait(), delay)
        except asyncio.TimeoutError:
            pass
