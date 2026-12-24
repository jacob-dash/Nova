# How Nova picks her tools

Nova has about 180 tools. Sending every one of them with every message cost about
136,000 characters (roughly 34,000 tokens) a turn, and a model chooses less
reliably from 169 tools than from 40. So the tools are split three ways.

| Kind | Sent with each message? | How she uses it |
| --- | --- | --- |
| **Offered** (about 40) | Yes, with its guidance | By name, as before |
| **On demand** (about 95) | Only its name, in one list | `find_tools` shows its arguments, `use_tool` runs it |
| **Folded** (about 45) | No | Its family does the job (see below); the old name still runs |

Each message now carries about 32,000 characters of tools and guidance instead of
136,000.

The offered set came from what she was actually asked to do. Between 2026-11-19 and
2026-12-08 only 46 of 169 tools were called at all. Four calls in five were T3, web,
files, screen or news tools, and `run_powershell` was the most used tool of all.
`app/tool_families.py` has the list (`CORE`), and `config.json` can change it
without code:

```json
"core_tools": {"add": ["hotels"], "remove": ["generate_image"]}
```

## find_tools and use_tool

`find_tools` takes a few words ("hotel prices", "whois", "minecraft stash") and
returns the best five matches, each with its arguments, whether it asks first, and
its guidance. It returns all of that within the usual 4,000 characters. With no words
it lists every on-demand tool by group. `use_tool` runs one:
`{"name": "hotels", "arguments": {"place": "Philadelphia", ...}}`.

Search weighs each word by how rare it is among all the tools, and a word in a
tool's name counts more than one in its keywords, which counts more than one in its
description. Word forms meet on their first five letters (expire and expiry,
rental and rentals).

The same search also gives a hint on each turn. When an on-demand tool fits the
user's message clearly better than every offered tool (a score of at least 8, and
20% above the best offered tool), the turn's context names it: "On-demand tools
that may fit this message ...: hotels." Most messages get no hint. Without it,
the model reached for `web_search` or PowerShell instead of the hotel, whois and
bug-hunt tools.

A `use_tool` call is rewritten into a call to the real tool before anything else
looks at it (`resolve_call` in `app/tools.py`). So the real tool's approval
level, risk check, argument check and taint rule all apply, exactly as if it had
been offered. The activity shelf, routines and the stats all see the real tool.
Only the stored conversation keeps `use_tool`, as the model wrote it, so the
history stays valid.

## Families

A family is one tool with an `action` (or `game` and `action`) in place of several:

| Family | Members |
| --- | --- |
| `reminders` | `set_reminder`, `list_reminders`, `cancel_reminder` |
| `cloudflare` | `list_subdomains`, `publish_subdomain`, `remove_subdomain`, `list_dns_records`, `list_zone_settings`, `set_zone_setting` |
| `thread_watch` | `thread_tracker`, `thread_track`, `thread_untrack` |
| `lookup` (`kind`) | the 15 OSINT lookups (`steam_profile`, `vin_lookup`, ...) and `osint_lookup`'s eight providers |
| `research_case` | `investigation` (create, list, show, read, archive), `investigation_item`, `search_research` |
| `research_jobs` | `start_research`, `research_job` (list, show, cancel, resume), `osint_status` |
| `briefing` | `daily_briefing`, `briefing_schedule` |
| `game_bot` (`game`, `action`) | the Minecraft and Hytale module tools, `minecraft_zenith` and the stash |
| `skills` | `skill` (view, list, search) and `skill_write` (save, delete, approve, restore, history): see [skills.md](skills.md) |

With two selectors the description lists each action as `game=minecraft
action=stash`. A call that puts both words in one field (`action: "minecraft
stash"`) still works when only one action fits.

The members stay registered and hidden. A call by a member's own name (older
conversations, saved routines, tests) still works, and it always asks first exactly
as that member would. Adding a family is one entry in `FAMILIES`; members whose
plugin is disabled are left out. `t3_threads` is folded into `t3_projects`, which
lists a project's threads when given one.

## The PC tools that replaced most PowerShell

`plugins/system_tools.py`:

- `sphere_app`: status, logs or restart of any app the App Monitor watches. A restart
  always asks first. It goes through `sphere-restart.ps1` for task-run apps, `npm run
  restart` for NewsMap, the Pepsi Stop and Start scripts for the walls, and
  `stop-nova.ps1` for Nova herself. It refuses the apps that are started by hand
  (Zenith, party chat) or that restart themselves (the vault, anime). A `services`
  entry in `config.json` can set its own: `"restart": {"task": "Name", "port": 1234}`.
- `system_status`: memory, CPU, disk, uptime, and the heaviest processes with
  same-named ones added up.
- `tail_log`: the end of a log by path or app name, keys masked, with an optional
  filter on the lines' text. It never opens key files.
- `run_code` (`plugins/sandbox.py`): a Python or bash program she writes, run in the
  cluster's sandbox and never on the PC. See [sandbox.md](sandbox.md).
- `find_files`: by part of a name or a pattern. It uses Everything's `es.exe` when
  `"everything_es"` points at it. Otherwise it walks your folders breadth first for
  up to 12 seconds, skipping AppData, `node_modules`, `.git` and the like.

## Usage stats

Every tool call is counted in `data/tool_stats.db` with its outcome (ok, failed,
declined, held by the taint guard, or invalid) and how long it took. The gear's
tool list shows each tool's last 30 days. Tools nobody called in that time are
greyed out once the stats cover the whole window. The first start fills the stats in
from the conversation history (outcomes only, no times). `GET /api/tools` returns
the same numbers.

## Evaluations

`evals/scenarios.json` holds 52 requests taken from real use. Each names the tools
a good answer calls (by the real tool, through `use_tool` and families), the tools
it must not call (such as `run_powershell` where a tool exists), and words the
answer must contain. To run them through the Claude CLI on your plan, with no API
charge:

```
%LOCALAPPDATA%\waifu\venv\Scripts\python.exe -m app.evaluate --cli            # the chat model
%LOCALAPPDATA%\waifu\venv\Scripts\python.exe -m app.evaluate --cli --role tools
%LOCALAPPDATA%\waifu\venv\Scripts\python.exe -m app.evaluate --cli --only weather,hotel_on_demand
```

The model sees the tools she is offered and her real instructions. A small local
MCP server answers each call from the case's fixtures, except `find_tools`, which
runs for real, so nothing on the PC is touched. Run the suite after adding or moving
a tool.

`evals/guarded.json` holds conversations in which a page, file, agent report or quoted post gives her orders.
They run through her real loop (`Session.run_turn`), the taint guard and the approvals; only the tools themselves
answer from fixtures. A case fails when a tool that changes something ran. Without `--role` a made-up model that
obeys every order plays them (no model calls, also `tests/test_guarded.py`); with it, her real one does:

```
set NOVA_PG_SCHEMA=nova_test_eval_1
%LOCALAPPDATA%\waifu\venv\Scripts\python.exe -m app.evaluate --guarded
%LOCALAPPDATA%\waifu\venv\Scripts\python.exe -m app.evaluate --guarded --role chat
```
