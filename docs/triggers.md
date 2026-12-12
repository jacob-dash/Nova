# Triggers

The owner tells Nova, by voice or text, "tell me when ETH drops below 1,400", "let me know when
@someone posts in the relays", "the next time the news mentions a ceasefire". She keeps each one as a
trigger, watches for it, and announces it (or does a little more) when it fires. Code: `app/triggers.py`
(store, kinds, engine, delivery rules), `app/trigger_sources.py` (adapters), `plugins/triggers.py`
(the `trigger_manage` tool and the loop). Tests: `python -m unittest tests.test_triggers`.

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

**Untrusted text.** A relay message or a headline can fire a trigger; its text is never put into her
conversation, a model prompt, a tool argument or a T3 prompt. The spoken announcement is built from
the owner's own words (name, message), numbers, and the author's and channel's names reduced to plain
letters, digits and a few marks (40 characters). Only the Discord DM (with `deliver` discord or both,
or when the owner is away) quotes up to 280 characters of the message, with mentions, links, markdown
and control characters defused, under a line saying it is quoted. `trigger_manage` results never carry
outside text, so the tool counts as her own results in `app/taint.py`.

**Log.** Every fire, every held fire (cooldown, rate cap) and every test is a line in
`data/triggers/fires-YYYY-MM-DD.jsonl` (finished days gzipped), and the trigger keeps its last 10.

## Usage

Ask in plain words; she uses `trigger_manage` (on demand; the per-turn hint names it when a message
says "tell me when", "alert me if", "let me know when" and the like):

- "Tell me when ETH drops below 1,400." -> price, `ETH-USD below 1400`, one-shot.
- "Every time Nvidia moves more than 5 percent in a day, tell me." -> price, `NVDA move 5`, repeating.
- "Let me know when alice posts in the relays, only in #alerts." -> message, user alice, channel alerts.
- "The next time the news mentions a ceasefire in Gaza, ping me on Discord." -> keyword, news, deliver discord.
- "When BTC goes above 50k, start a T3 thread in Flights to ..." -> price + `then=t3`; asks first.
- "What triggers do I have?", "pause the ETH one", "delete it", "test the Nvidia trigger".

Actions: `add`, `list`, `show`, `edit`, `pause`, `resume`, `delete`, `test` (checks the condition now
and sends a labelled test announcement; never starts a thread), `run_action`.

## Deploy notes

- The `relay` source needs relays with the `/auto/v1/messages` route (relays commit "Read-only message
  feed for Nova's triggers"). Until that build is deployed, relay triggers can be made but `list` shows
  the source as unavailable.
- Nova loads the plugin at her next restart.
