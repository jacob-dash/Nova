# Nova

**A voice-first personal assistant for Windows, powered by Claude.**

Nova lives on your desktop as an animated companion. You talk to her, she
answers out loud, remembers what matters to you, and gets real work done on
your PC. The goal is simple: hand off the busywork so you spend your time on
the work that counts.

Instead of switching windows, digging through tabs, re-explaining context and
checking on five things at once, you say what you want. Nova uses Claude to
work out what you mean, picks the right tool, and either does it or delegates
it to Claude Code agents that write and test software for you. Then she tells
you how it went.

## Why Nova

- **Hands-free.** Turn the mic on and talk. She hears when you start and stop,
  answers in a natural voice, and you can cut her off at any time.
- **Delegates real work to Claude Code.** "Put this in T3 Code: add dark mode
  to the dashboard." She starts the agent, follows up, reads the results, and
  for bigger jobs splits the work across a team of agents running in parallel.
- **Watches your agents for you.** She speaks up when an agent finishes,
  fails, or is waiting on you, so you never sit and refresh a thread.
- **Starts your day.** One `!brief` gives you a single screen: what your
  agents did overnight, today's calendar and reminders, weather, important
  mail, world news and markets.
- **Acts on your PC, with guardrails.** Opens apps, manages windows, reads
  your screen, clicks and types, sets reminders and runs PowerShell. Anything
  risky (deleting, buying, sending, system settings) always asks first.
- **Remembers.** Durable facts about you, searchable conversation history, and
  automatic summaries, all stored locally.
- **Teaches herself.** After a job that took several steps, a failure or a
  correction, she writes down how it is done as a skill, reads it the next time,
  and fixes it when it lets her down. You can read, edit, lock or delete every one.
- **Works on a schedule.** "Every weekday at 9, check the status page and tell me
  what needs me." She runs the job by herself and reports aloud or to your phone.
- **Reaches you anywhere.** A Discord bridge lets you DM her or call her by
  voice from your phone, with the same tools and the same approval rules.
- **Researches.** Web reading, sourced research workspaces, page watches,
  domain and network lookups, file metadata and public records, each with
  citations and clear notes on coverage.
- **Extensible.** A new tool is one Python file in `plugins/`. You can even ask
  Nova to have Claude Code write one for you.

## How Nova uses Claude

| Piece | Role |
| --- | --- |
| **Chat model** (default `claude-haiku-5-5`) | Fast, cheap conversation |
| **Tools model** (default `claude-sonnet-5-5`) | Takes over when something has to be done, a picture needs studying, or a plan needs care |
| **Claude Code CLI backend** | Runs on your Claude subscription instead of per-token billing, with automatic fallback to the API when the CLI is unavailable |
| **Claude Code agents via T3 Code** | Real software work: single agents or parallel teams with an integration step |
| **Claude-drawn images** | Diagrams, logos and illustrations made as SVG and rendered locally |

Every model call is token-counted with an estimated cost, visible in the
settings panel. Nova also works with OpenAI-compatible providers, OpenRouter,
LM Studio, Player2, or fully offline with Ollama. You can pick a provider for
each of the two roles separately.

## Try saying

| You say | Nova does |
| --- | --- |
| "What did I miss?" | Reads the highlights of your morning brief |
| "Put this in T3 Code: fix the failing tests in the API project" | Starts a Claude Code agent and reports back when it is done |
| "Use a team for this: build the API and UI separately, then integrate and test" | Plans parallel jobs, runs them, and merges the results |
| "Look at my screens. What is this error?" | Screenshots every monitor and explains what she sees |
| "Remind me every weekday at 9 to review PRs" | Sets a recurring reminder, held until you are back at the desk |
| "Move Spotify to the left monitor and turn it down" | Arranges windows and per-app volume |
| "How's the market looking?" | Reads your local market dashboard |
| "Archive the finished threads in the nova project" | Tidies T3 Code without touching work in progress |

## Quick start

**Requirements**

- Windows 10 or 11
- Python 3 on the PATH (setup builds its own environment)
- One way to reach Claude: the [Claude Code CLI](https://claude.com/claude-code)
  signed in to your claude.ai account (`"backend": "cli"`, the default), or an
  Anthropic API key (`"backend": "api"`)
- Optional: a [Fish Audio](https://fish.audio) API key for her main voice (a
  free local voice is used otherwise), [T3 Code](https://github.com/pingdotgg/t3code)
  for coding agents, and Node.js plus Rust for the Discord bridge

**Install and run**

1. Copy `config.example.json` to `config.json` and fill in what you use
   (`fish_api_key`, `anthropic_key_file`, `name`, `persona` and so on).
   `config.json` is ignored by git.
2. Double-click `run.bat`. The first run installs everything into
   `%LOCALAPPDATA%\waifu` (a few minutes), then opens
   <http://127.0.0.1:8777>.
3. Switch on **Mic** and say hello.

Optional extras:

- `setup-tools.ps1`: browser control, accessibility controls, local document
  search and MCP clients ([capability tools](docs/capability-tools.md))
- `setup-sherlock.ps1`: username search
- `discord\run.bat`: the Discord bridge (settings and step-by-step setup in
  `discord/discord.env.example`)

## Privacy and safety

- **Local first.** The server binds to `127.0.0.1`. Memory, reminders, notes
  and history live in `data/`, and API keys live in `%LOCALAPPDATA%\waifu`.
  Neither is ever committed.
- **What leaves your PC.** Your messages, the memories relevant to them and
  tool results go to the model provider you choose. Spoken lines go to Fish
  Audio when it is enabled. Lookups go only to the public service named by
  the tool. With Ollama and the local voice, nothing leaves the machine.
- **You stay in control.** Each tool is `safe`, `ask` or `always`. Risky
  actions and sensitive windows (mail, banking, passwords, terminals) always
  ask, whatever auto-approve says. **Esc** or Stop halts her mid-task.
- **Honest research.** Lookup tools use public sources only and label results
  as candidates, not proof of identity.

## Documentation

| Guide | Covers |
| --- | --- |
| [User guide](docs/guide.md) | Every feature, setting, tool and config key in detail |
| [How she picks tools](docs/tools.md) | Offered and on-demand tools, families, usage stats, evaluations |
| [Bot teams](docs/bot-teams.md) | Parallel Claude Code agent teams in T3 Code |
| [Companion workspace](docs/companion.md) | Notebook, task shelf, routines, quiet mode |
| [Skills, schedules and approvals](docs/skills.md) | The skills she writes and improves, scheduled jobs, deny and always-allow rules, undo for file writes |
| [Telegram](docs/telegram.md) | Talk to her from a private chat with your own bot; approvals as buttons |
| [The sandbox and run_code](docs/sandbox.md) | Programs she writes run in gVisor pods on a Kubernetes cluster, never on the PC: the layers, the limits, what asks first |
| [Hearing](docs/hearing.md) | Voice enrollment and speaker filtering in calls |
| [Capability tools](docs/capability-tools.md) | Browser, accessibility, local search, MCP |
| [Research](docs/research.md) | Research workspace, watches and sourced evidence |
| [Operations dashboard](docs/operations-dashboard.md) | Live status for your local apps |
| [Nova tooling](docs/nova-tooling.md) | Security workbench and Discord commands |
| [Parity watcher](docs/parity-watch.md) | Meridian (Hytale) and Zenith (Minecraft): Opus spots what to bring across, Nova asks, T3 Code ports it |
| [Public records](docs/public-records.md), [People search](docs/people-search.md), [OSINT discovery](docs/osint-discovery.md) | Public-source lookups and their limits |
| [Provider setup checklist](docs/provider-setup-checklist.md) | Keys and accounts for optional services |

## Project layout

```
app/        chat loop, models, memory, voice, T3 Code bridge, web server
plugins/    add-on tools, one file each, loaded at startup
web/        the companion page, avatar, brief and dashboard
discord/    Discord bridge (Rust) and call handler (Node)
docs/       guides
tests/      Python unittest and node:test suites
art/        editable source artwork for the experimental fox avatar
```

## Running the tests

```
%LOCALAPPDATA%\waifu\venv\Scripts\python.exe tests\run_all.py
```

That runs every suite, a few at a time, and prints one line each: the Python
ones (one module per process: several register the same tools when imported,
so `unittest discover` in one process clashes), the `node --test` ones and
`cargo test` for the Discord bridge. Add words to run only the suites whose
names contain them (`tests\run_all.py voice cli`), `--no-rust` to skip the
bridge, `-v` to see the output of passing suites. One suite by hand:

```
%LOCALAPPDATA%\waifu\venv\Scripts\python.exe -m unittest tests.test_companion
node --test tests/speech_text.test.mjs
```

The suites that need a database get a throwaway PostgreSQL, never Nova's own: `run_all.py` starts one for the run
(from `SPHERE_TEST_PG_BIN`, PATH, or the auth repo's `embedded-postgres`), or uses the server `SPHERE_TEST_PG_URL`
names. One such suite by hand: `python tests\pg_server.py tests.test_db`.

With `pip install -r requirements-dev.txt` the run also has a `lint` suite
(`ruff check`, set up in `pyproject.toml` to report mistakes, not style).

`tests\reply_timing.py` measures how long her replies take (first word, first
sound, tools, answer) against a copy of Nova it sets up, so that test messages
never join your real conversation. Its first lines say how to use it.

## Credits

- Hiyori Momose avatar: Live2D sample model, used under the Live2D Free
  Material License.
- Nova Fox avatar: adapted from seagetch's Aka under CC BY 4.0
  ([credits](web/model/nova-fox/CREDITS.txt)).
- Local voice: [Kokoro](https://github.com/thewh1teagle/kokoro-onnx).
  Speech-to-text: [faster-whisper](https://github.com/SYSTRAN/faster-whisper).
