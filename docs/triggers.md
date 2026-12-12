# Triggers

The owner tells Nova, by voice or text, "tell me when ETH drops below 1,400", "let me know when
@someone posts in the relays", "the next time the news mentions a ceasefire", "ping me the next time
uwah logs in". She keeps each one as a trigger, watches for it, and announces it (or runs a short
chain of follow-up steps) when it fires. Code: `app/triggers.py` (store, kinds, engine, delivery
rules), `app/trigger_sources.py` (adapters), `app/trigger_chains.py` (follow-up chains),
`plugins/triggers.py` (the `trigger_manage` tool and the loop). Tests: `python -m unittest
tests.test_triggers` and `python -m unittest tests.test_trigger_chains` (one per process).

## Design

**Trigger** (one DocStore document, store `triggers`, so it survives restarts like schedules do):
`id`, `name`, `kind`, `sources`, `condition`, `action`, `repeat` (false = one-shot), `cooldown`
(seconds), `created`, `last_fired`, `fires`, `enabled`, plus engine state (`armed`, `held`,
`recent` fire times, `pending` offer).

**Kinds** (what a condition means) and **sources** (where events come from) are separate:

| kind | condition | sources |
|---|---|---|
| `price` | `symbol`, `op` below / above / up / down / move, `value` (a price, or a day-change percent for up/down/move) | `market` |
| `message` | `user` (Discord id, username or shown name), optional `channel` (id or name) | `relay` |
| `keyword` | `phrase`, `regex` (bool), `case` (bool), optional `user` / `channel` for relay | any of `relay`, `news`, `chat` |
| `presence` | `player` (exact in-game name, any case), `games` minecraft / hytale (default both), `min_offline` (default 10 min) | `presence` |

A source adapter (`trigger_sources.Source`) has a `name`, a poll `interval` (0 = pushed only), and
`poll(ctx)` returning events of two shapes: `quote` (symbol, price, day change) and `text` (id, text,
author, channel). A new event source is one small class plus `register()`; a kind that needs a new
event shape is one `Kind` entry in `app/triggers.py`.

| source | what | how | cost |
|---|---|---|---|
| `market` | the Market Wall's tiles and strip (same `/api/board` + `/api/extras` the `market_wall` tool reads) | poll, 30 s | ~23 KB local GET; extras only when a symbol is not on the board |
| `relay` | messages relays.spherein.space stores | poll `GET /auto/v1/messages?after=<cursor>` on the relays pod (automation key, read-only), 15 s | one indexed query |
| `news` | NewsMap events (headline + summary) | poll `/api/events?hours=2`, 60 s; only ids not seen before | local GET |
| `chat` | what the owner says or types to Nova (page, Discord, Telegram) | pushed by `server.py` | none |
| `presence` | who is online: Minecraft from each ZenithProxy bot (the control files `minecraft_zenith` / game_bot reads), Hytale from each Orbi instance's proxy | poll, 30 s: `bridge online` on each proxy's control port (read-only: it answers from the proxy's own player list and sends nothing in-game) | one local socket round trip per proxy |

**Presence.** Per game the source keeps when each name was last seen online. A name that appears gives
an event with `offline_for`; the trigger fires only if that is at least `min_offline` (default 10
minutes), so a reconnect (uwah drops and comes back about every 3 minutes in Hytale) is not a login.
A name never seen since watching began counts as offline since then. The first look, a proxy that
starts answering (or answers again after failing), and the first look after no proxy of a game
answered only learn who is already on: no events, so nothing fires for people who were online all
along. Names from the proxies are outside text: an answer that does not add up is ignored, names
must be plain (`[A-Za-z0-9_.-]`, up to 32), matching is exact and case-insensitive, and the
announcement uses the name the owner wrote. Nothing restarts, stops or changes a game client, bot or
Orbi instance. Presence triggers are one-shot by default (cooldown 10 min when repeating).

A source is only polled while an enabled trigger needs it. The loop sleeps until the next poll is due
or a pushed event wakes it: no busy loop. A source that fails backs off (2 min, 10 min when the relays
route is missing) and `list` says why.

**Firing.** A price trigger is level-based with hysteresis: it fires when the condition holds and it is
armed, then disarms until the condition is false again (a price hovering at the line fires once, not
every poll). Message and keyword triggers fire per matching event. Every trigger then has a cooldown
(default 15 min for price, 5 min otherwise, at least 30 s), a cap of 6 fires an hour, and all triggers
share a cap of 20 fires an hour (`"triggers": {"max_fires_per_hour"}` in config.json). At most 50
triggers. A one-shot trigger switches itself off after it fires. Relay messages older than 10 minutes
(a rule's read-back of history) never fire.

**Actions.** `announce` (default): she says it when the owner is at the PC with a page open, else it goes
to the Discord DM. `deliver`: `auto` (that), `discord` (always DM), `both`. Beyond announcing:
`then=t3` starts a T3 thread in a named project with a prompt written when the trigger was made;
`then=routine` names a saved routine. Neither runs by itself unless the trigger was made with
`auto_run`, which always asks for the owner's OK on a card (auto-approve does not cover it), and a
routine never runs unattended at all (as with scheduled jobs). Without `auto_run` a fire announces and
offers the step; the owner says go, and `trigger_manage action=run_action` (again a card) does it.
There is no action that messages other people, spends money or places calls. A T3 thread a trigger
starts carries a first line telling the agent it may not do those things either.

**Chains** (`then=chain`, `steps` = a JSON list, `app/trigger_chains.py`). Up to 4 steps run in order
when the trigger fires:

| step | does | needs the owner |
|---|---|---|
| `{"do": "check", "prompt": ...}` | a turn of hers like a scheduled job, safe (read-only) tools only, no page; its report is the result | no |
| `{"do": "t3", "project", "prompt"}` | a T3 thread (same guard line); done when the thread is (`completed`, or idle after working); `failed`/`interrupted`/`cancelled` fail the step. Only its status is reported, never its text | yes, unless the trigger has `auto_run` (always-ask card that lists the steps) |
| `{"do": "announce", "say": ...}` | tells the owner (as the trigger delivers) their sentence plus the previous step's result | no |
| `{"do": "routine", "routine": ...}` | offers a saved routine; the last step only | always: never runs by itself |

A chain that ends with a check or t3 step gets an announce step added, so the owner hears how it went.
A step that needs the owner makes the chain wait: it is announced ("I can start the T3 job in X when
you say so") and `run_action` on the trigger continues it. A failed step ends the chain and is
announced ("follow-up stopped at step 2 (t3): ..."). The whole chain has a time limit (`timeout`,
default 2 h, at most 24 h); past it the chain fails (a T3 thread is left running and the message says
so). At most 3 chains run at once; a fire beyond that is announced with "its follow-up could not
start". Chains are kept in the DocStore `trigger_chains` (last 50 finished), so a restart picks them
up: a T3 step is still followed by its thread id; a check that was running died with her turn, so it
is failed and announced. Prompts carry the owner's words and the trigger's facts without outside
names or text. A check reads no more than a scheduled job may; checks report through
`server.run_job` (`job["chain"]`), not the schedule store.

**Untrusted text.** A relay message or a headline can fire a trigger; its text is never put into her
conversation, a model prompt, a tool argument or a T3 prompt. The spoken announcement is built from
the owner's own words (name, message), numbers, and the author's and channel's names reduced to plain
letters, digits and a few marks (40 characters). Only the Discord DM (with `deliver` discord or both,
or when the owner is away) quotes up to 280 characters of the message, with mentions, links, markdown
and control characters defused, under a line saying it is quoted. `trigger_manage` results never carry
outside text, so the tool counts as her own results in `app/taint.py`.

**Log.** Every fire, every held fire (cooldown, rate cap), every test and every chain step
(`kind: "chain"`, outcomes `chain_step`, `chain_waiting`, `chain_approved`, `chain_t3_started`,
`chain_done`, `chain_failed`, with the chain id and step number) is a line in
`data/triggers/fires-YYYY-MM-DD.jsonl` (finished days gzipped), and the trigger keeps its last 10
fires. Lines from a simulated join carry `"simulated": true`.

## Usage

Ask in plain words; she uses `trigger_manage` (on demand; the per-turn hint names it when a message
says "tell me when", "alert me if", "let me know when" and the like):

- "Tell me when ETH drops below 1,400." -> price, `ETH-USD below 1400`, one-shot.
- "Every time Nvidia moves more than 5 percent in a day, tell me." -> price, `NVDA move 5`, repeating.
- "Let me know when alice posts in the relays, only in #alerts." -> message, user alice, channel alerts.
- "The next time the news mentions a ceasefire in Gaza, ping me on Discord." -> keyword, news, deliver discord.
- "When BTC goes above 50k, start a T3 thread in Flights to ..." -> price + `then=t3`; asks first.
- "Ping me the next time uwah logs in to Hytale." -> presence, player uwah, games hytale, one-shot.
- "When uwah gets on Minecraft, check how the bot is doing and tell me." -> presence + `then=chain`,
  steps `[{"do": "check", "prompt": "How is the Minecraft bot doing?"}, {"do": "announce"}]`.
- "What triggers do I have?", "pause the ETH one", "delete it", "test the Nvidia trigger".

Actions: `add`, `list`, `show` (with its recent follow-ups), `edit`, `pause`, `resume`, `delete`,
`test` (checks the condition now and sends a labelled test announcement; never starts a thread),
`test` with `simulate=true` on a presence trigger (makes up a join of the player and feeds it through
the real engine: it really fires, counts, switches a one-shot trigger off, and its chain runs, all
marked simulated), `run_action` (the offered step, or the step a chain waits on).

## Deploy notes

- The `relay` source needs relays with the `/auto/v1/messages` route (relays commit "Read-only message
  feed for Nova's triggers"). Until that build is deployed, relay triggers can be made but `list` shows
  the source as unavailable.
- Nova loads the plugin at her next restart.
