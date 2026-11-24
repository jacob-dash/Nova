# Nova — AI companion

A talking, remembering AI companion that lives on this PC and can do things on
it when asked. Her hearing, memory and tools run locally; her thinking runs
on Claude (or a local Ollama model) and her voice on Fish Audio, with OpenAI as the fallback.

## Run

Double-click `run.bat`. The first run installs everything (a few minutes);
after that it opens http://127.0.0.1:8777 in your browser.

## Using her

- **Talk**: switch **Mic** on (the checkbox or the mic button) and just speak.
  She notices when you start and stop, answers out loud, and keeps listening;
  the setting is remembered. She ignores the mic while she is talking so she
  doesn't hear herself. Tick **Interrupt her** to cut her off by speaking,
  which needs headphones. You can always type instead, and **Esc** or the Stop
  button cuts her off.
- **Mic key**: **Mouse Button 5** switches her listening off and on again from
  any window, without clicking on her. Her page shows which it is: a short "Mic
  on" / "Mic off" note, the mic button (green when on), and the line under her
  name ("listening", or "mic off" in red). Nova herself listens for F24, a
  key no keyboard has, so no keyboard key is taken (it used to be Insert, an
  ordinary key again). `"listen_hotkey"` in `config.json` picks another key
  (`"f9"`, `"ctrl+alt+m"`), and `""` switches the key off. It lives in
  `plugins/hotkeys.py`. (Mouse Button 5 presses F24 for you: a
  desktop helper outside this project, `nova_mic_button.py` in the Pepsi
  folder. If you change the mic key, change `NOVA_KEY` there to match.)
- **Stop key**: none by default. Name a key as `"stop_hotkey"` in
  `config.json` (`"f9"`, `"ctrl+alt+s"`) and it cuts her off at once from any
  window, as the Stop button does: her voice stops (what is playing and what
  was queued, on her page and in a Discord call) and the reply she was still
  writing is cancelled. While she runs, that key goes to her alone. It used to
  be Page Down; Page Up and Page Down are ordinary keys now, hooked by
  nothing. (On this PC Mouse Button 4 mutes LibreWolf instead of Page Up:
  `librewolf_mute.pyw` in the home folder, outside this project.)
- **Tasks**: ask in plain words ("open Spotify", "how much disk space is
  left?", "make a notes file on my desktop"). What she is doing shows as a
  small card at the top left. Actions run without asking by default; untick
  *Auto-approve actions* under the gear to be asked first, and then answer
  with the buttons or by saying "yes" / "go ahead" or "no".
- **T3 Code**: she can hand work to T3 Code's coding agents and check on it:
  "put this in T3 Code: add a dark mode to NewsMap", "how's that going?",
  "what did the agent say?". She can list projects and threads, start a
  thread, send follow-ups and read the latest messages. She can also create
  a new project herself ("start a new project called CustomRemote and build
  …"): it gets an empty folder in `~/.t3/projects/<name>`, or the folder you
  name, and is added to T3 Code. New threads use the
  project's default model, or `t3_provider` / `t3_model` from `config.json`
  when a project has none. She can also tidy up: "archive the finished
  threads in the nova project" hides every finished thread (ones still
  working or waiting on you are left alone), and "archive the old test
  threads" hides just those. She can go by age too: "archive the threads
  nobody has touched for a day", in one project or all of them, takes only
  finished threads idle for 24 hours (or the hours you say), and "settle"
  instead of "archive" moves them to T3 Code's Settled group rather than
  hiding them. Archiving deletes nothing; restore a thread
  from the archived list in T3 Code. The first time, T3 Code asks you to
  approve Nova on a page that opens in your browser: choose *Full access*
  (T3 Code will not let a lower level touch threads that run with full
  access) and paste the pairing code she left on your clipboard if it asks
  for one. That approval lasts 30 days and is kept in
  `%LOCALAPPDATA%\waifu\t3-mcp.key`. T3 Code offers outside apps no way to
  delete a thread, so she cannot.
- **NewsMap**: she can read the news map and your anime list: "what's going
  on in the world?", "anything new about Taiwan?", "what am I watching?",
  "when does the next episode of Frieren air?". It is read-only. News comes
  from the NewsMap server on this PC, so it has to be running. The anime list
  is fetched from AniList with the account connected in NewsMap (its sealed
  sign-in in `data/anilist.json` is opened in memory, never copied), so it
  works without being logged in to NewsMap. `newsmap_dir` in `config.json`
  says where NewsMap lives.
- **Pictures**: show her things. Drop a picture anywhere on her window, paste
  one, or use the picture button; it waits above the text box and goes with
  your next message, typed or spoken. The monitor button (or saying "look at
  my screens") screenshots every monitor, left to right, and shows her those.
  What she was shown appears as small thumbnails at the top left. Pictures are
  shrunk to `image_max_edge` pixels on the long side (default 1568) before
  they are sent, which is roughly 2,000 tokens each. A new picture is studied
  by the tool model; she can still see it for follow-up chat until two newer
  ones arrive or she restarts. Only a note such as `[user shared an image]`
  is saved to memory, never the picture.
- **Screen**: nothing of the conversation is written on screen; she just
  talks. Her line shows as a caption only while her voice is off, so she is
  never mute. Everything is still saved to her memory. Settings are under the
  gear and start as: mic, voice and auto-approve on; interrupting and
  unprompted chatter off.
- **Memory**: every message is saved in `data/memory.db`. She keeps durable
  facts about you (ask her what she remembers, or to forget something),
  summarizes old conversation automatically, and can search the full log.
- **Unprompted chatter**: optional; she speaks up when you've been quiet.
- **Token counter**: every model call's input and output tokens are logged in
  `data/memory.db` with an estimated cost. The running totals for today and all
  time sit at the foot of the settings panel (hover for the breakdown), or just
  ask her what she has cost you. Calls made through the Claude subscription
  (`"backend": "cli"`) are counted in tokens and shown as `subscription`: they
  add nothing to the cost, and the hover text says what they would have cost
  at API prices. The cost is an estimate from Anthropic's list
  prices for the model that answered and does not include her OpenAI voice; set
  `claude_pricing` in `config.json` to `{"input": 4, "output": 20, "cache_read": 0.2}`
  (USD per million tokens) if a price changes or your model is not in the table
  in `app/llm.py`.

## Add-on tools (`plugins/`)

Extra tools live in the `plugins` folder, one `.py` file each. Nova loads every
file there when she starts; nothing in `app/` changes. They come with:

| Tool | File | What it does | Asks first? |
| --- | --- | --- | --- |
| `set_reminder`, `list_reminders`, `cancel_reminder` | `reminders.py` | "Remind me in 20 minutes to…", "every day at 9…". She speaks up when one is due, and a note shows on her page. Kept in `data/reminders.json`; one that came due while she was off is delivered, marked late, once her page is open again. Nothing is announced to an empty desk: after 30 minutes without keyboard, mouse or a word to her (`reminder_away_minutes` in `config.json`; `0` turns this off) due reminders are held and delivered together when you are back | no |
| `media_control` | `media.py` | Pause or play the video in LibreWolf and mute or unmute the browser's sound (only the browser's; she keeps her voice), plus what is playing and browser volume. Uses the same two routes as the Pause key and the Mouse Button 4 mute helper, addressed to LibreWolf. Also mutes or unmutes the Stream Wall. Plays nothing itself and cannot pick a video | no |
| `market_wall` | `market_wall.py` | "How's the market looking?" Reads the Market Wall's live numbers from its local server (`localhost:8792`, GET only): futures and macro strip, breadth, sectors, your watchlist, the day's movers, or one symbol over a longer range. Read-only; the wall has to be running | no |
| `stream_wall` | `stream_wall.py` | What is on the Stream Wall: each stream's title, channel and place, which one has sound, the topics it follows. Read from its local server (`localhost:8791`, GET only). Read-only | no |
| `messenger_dock` | `messenger_dock.py` | `status`: which tab the dock is showing and which accounts it has. `look`: a picture of the dock window, so she can read the conversation on screen. Read-only; never the password vault, never login data | `look` always asks |
| `computer_click`, `computer_type`, `computer_key` | `computer.py` | Click, scroll, type and press shortcuts anywhere on the PC, aimed from a screenshot | unless auto-approve is on; **anything risky always asks** |
| `window_control` | `windows.py` | List the open windows, focus one, move it to a monitor or half of one, minimize, maximize, restore. Cannot close windows. Windows pinned by the layout lock go back, and she says so | no |
| `look_at_window` | `windows.py` | A sharp picture of one window, for reading and for aiming clicks | unless auto-approve is on; messaging, mail and password windows always ask |
| `volume_control` | `windows.py` | The PC's volume, or one program's: mute, unmute, set, up, down | no |
| `check_calendar` | `mailspring.py` | Upcoming events, read from Mailspring's database on this PC. Read-only | unless auto-approve is on |
| `check_email` | `mailspring.py` | Newest inbox mail (sender, subject, first line) or a search, read from Mailspring's database. Read-only: no sending, no full messages | always |
| `read_clipboard` | `clipboard.py` | The text or file names you last copied | always |
| `generate_image` | `image_gen.py` | "Draw me…", "make a picture of…". Makes a picture and saves it in `%LOCALAPPDATA%\waifu\images`. First through the Codex program T3 Code keeps, on its ChatGPT sign-in: no API key and no API bill (it counts against the ChatGPT plan), about 20 seconds, run read-only and without your Codex settings or plugins. When Codex is missing, signed out or makes nothing, or when `image_via` in `config.json` is `"api"`, through OpenAI's Images API with a key (`gpt-image-2.6-sunburst` unless `image_model` says otherwise; `image_quality` is `medium`; billed per picture). Asked through the Discord bridge, the picture is posted there as an attachment; `!image WHAT` in Discord does the same without the language model. The key is one line in `%LOCALAPPDATA%\waifu\openai-image.key` (without that file, `openai.key` beside it is used). No more than `image_hourly_limit` (30) are made in an hour | no |

**Seeing what she has.** *Tools* under the gear lists every tool, the file it
comes from (hover) and whether it asks first. The add-ons are also printed in
her console window at start, along with any plugin that failed to load (a
broken plugin is skipped; it never stops her from starting).

**Asking first.** Each tool has one of three levels:

- `safe`: runs without asking. For tools that change nothing and reveal nothing private.
- `ask`: asks for your OK unless *Auto-approve actions* is ticked (the built-in
  PowerShell, file-writing, T3 Code and screenshot tools work this way).
- `always`: asks every time, even with auto-approve on. This is what a new
  tool gets unless it says otherwise.

On top of its level, a tool can flag one particular call as risky, and that
call then waits for your OK whatever the level and whatever auto-approve says,
with the reason in red on its card. Computer control works this way. An action
is risky when she declares that it deletes, buys, sends a message or changes a
system setting (she must declare an effect for every action), or when the
window it would land in is a messaging, mail, shopping, banking, settings,
terminal, installer or password window: there every click asks, and so does
Enter or any key that is not plain navigation. The Delete key asks everywhere.
This reads window titles, so it is a tripwire rather than a guarantee: a "Buy"
button on a page whose title gives no hint is caught only by her own
declaration. Stop or Esc on her page halts her mid-task. The lists are
`SENSITIVE` in `plugins/_win.py`. Keys your own hotkey helpers have claimed
(Delete, Home, End, Pause, Scroll Lock) are refused, since pressing them would fire the helpers; `computer_reserved_keys` in `config.json`
changes the list.

To change a level or switch tools off, add to `config.json` and restart:

```json
"tool_approval": { "check_email": "ask", "run_powershell": "always" },
"disabled_tools": ["read_clipboard", "media"]
```

`disabled_tools` takes tool names (built-in ones too) or a plugin's file name.

**Adding a tool.** Create `plugins/whatever.py`, restart her, and it is there:

```python
import random
from app import toolkit

@toolkit.tool(
    "roll_dice",                                  # the name she calls it by
    "Roll some dice and say what came up.",       # tells her what it is for
    {"sides": ("integer", "Optional. Sides per die, 6 by default")},
    approval="safe",                              # safe | ask | always (the default)
    keywords=["dice", "roll"],                    # optional: words that mean she will need it
    guide="Roll dice with roll_dice when asked.",  # optional: a line added to her instructions
)
def roll_dice(args, ctx):
    return str(random.randint(1, int(args.get("sides") or 6)))
```

The function receives her arguments and returns the text she reads back. It
can be `async`; plain functions run in a worker thread. Parameter types are
`string`, `integer`, `number` and `boolean`, and `required=[...]` lists the
ones she must give. `ctx` carries `cfg` (config.json), `data_dir`,
`memory`, `await ctx.powershell(command, timeout)` and `await ctx.say(note)`,
which makes her speak up unprompted; `@toolkit.background` runs an async
function for as long as she does (see `reminders.py`). The full notes are at
the top of `app/toolkit.py`. A tool can also pass `risk=function(args, ctx)`,
which returns a reason when one particular call needs your OK, and can return
`toolkit.Pictures(text, [(image, caption)])` to show her something. A file
whose name starts with `_` is not loaded as a tool; plugins can import it as a
shared helper (`_win.py`).
Give anything that changes the PC, costs money or reads something private
`ask` or `always`, and when a tool returns text that other people wrote
(mail, web pages), say so in the result as `mailspring.py` does. If a plugin
needs a package, install it into her environment
(`%LOCALAPPDATA%\waifu\venv\Scripts\pip install …`) and add it to
`requirements.txt`. The easiest way to get a new one is to ask her: "put this
in T3 Code: add a Nova plugin that…".

## Her brain (`provider` in `config.json`)

| Provider | What it means |
| --- | --- |
| `"claude"` (default) | Fast and reliable. Your messages, her memories about you and tool results are sent to Anthropic. Who pays is set by `backend`, below. |
| `"ollama"` | Fully offline using `ollama_model`. Nothing leaves the PC, but an 8 GB GPU only fits small models, which are slower and sloppier with tasks. |

Speech-to-text (Whisper) is local either way; her voice uses Fish Audio or OpenAI (see Voice).

### Two models, each from any provider (*Models* under the gear)

She uses two models. The **chat** model talks. The **tools** model takes over
when something has to be done: a turn starts on it when your message reads
like a request to do or look up something or comes with a picture, and moves
to it for the rest of the turn if the chat model reaches for a tool. Out of
the box these are `claude_model` and `claude_tool_model` from `config.json`,
exactly as before.

*Models* under the gear changes either one without a restart. Each role has:

| Field | What it is |
| --- | --- |
| Provider | **Claude** (reached the way `backend` says, below; no address or key to fill in), **OpenAI**, **OpenRouter**, **LM Studio**, **Ollama**, or **Other (OpenAI-compatible)** for anything else that serves `/chat/completions` (llama.cpp, vLLM, a hosted endpoint) |
| Model | The model's name as that provider spells it: `claude-sonnet-5-5`, `gpt-5-mini`, `openai/gpt-5-mini` on OpenRouter, the name LM Studio shows, `llama3.1:8b` in Ollama |
| URL | Where the server is. Filled in for the listed providers; for *Other* it is the address ending in `/v1` |
| Key | The API key, if the server wants one. Local servers do not |
| Sees pictures | Tick if the model accepts images. Pictures and screenshots are studied by the tools model and are refused when it cannot see |

**Keys.** A key typed there is written to a file on this PC and is never
shown again: the box is empty afterwards, the page only learns whether a key
is set, and it is never put in `config.json`, in her memory or in anything a
model reads (her file tool refuses those files). The files are
`%LOCALAPPDATA%\waifu\chat-model.key` and `tools-model.key`, one line each,
outside the project folder and so outside OneDrive; you can also put the key
there with Notepad instead of typing it into the page. A role without a key
of its own uses the other role's when both point at the same address, then
`OPENAI_API_KEY` / `OPENROUTER_API_KEY`, and for OpenAI the `openai.key` her
backup voice already uses. Changing a role's URL discards the key saved for
the old address.

**Test** saves and asks that role's model for one word with her tool list
attached, which is the quickest way to find a wrong name, a rejected key or a
model that cannot use tools.

**Player2.** *Player2 app (local)* is the [Player2](https://player2.game)
desktop app, which must be running and signed in. It needs no key and is paid
for in Joules there. The model is whichever chat model is selected in the
Player2 app, so the Model box is only a label, and its replies are not counted
in her usage line. It is meant for the chat role: it is never sent her tools
(the list would be paid for on every line), so a request only reaches the tools
model when the message itself reads like a job.

**Reset** goes back to `config.json`. The choices
are kept in `data/models.json`; deleting that file does the same as Reset.
Optional extras can be added there by hand: `"extra": {"temperature": 0.8}`
is sent with every request to that model, and `"key_file"` names a different
key file.

Every provider gets the same tools and the same approval rules: a model only
ever asks for a tool, and her own chat loop decides whether it runs. A tools
model has to support tool calling (function calling) to be of any use there;
small local models often do it badly. When the two roles are on different
providers and Claude is one of them through the CLI, the CLI session is
renewed after each turn the other model answered, which costs a moment but
nothing else. Token counts are logged for every provider. Cost is known for
Claude, taken from OpenRouter's own figure, zero for a local server, and
otherwise unpriced unless the model is added to `claude_pricing`.

### Who pays for Claude (`backend` in `config.json`)

| Backend | What it means |
| --- | --- |
| `"cli"` | She talks to Claude through the Claude Code CLI (`claude.exe`), signed in with your claude.ai account, so chat counts against your Claude subscription instead of being billed per token. Replies start a few tenths of a second later than on the API. |
| `"api"` | The Anthropic API, billed per token to the key in `anthropic_key_file` (currently NewsMap's `.env`; the key is read from there, never copied). |

To switch, change `"backend"` and restart her. With `"cli"` she still falls
back to the API by herself, for as long as it takes, when the CLI is missing,
its login has expired (sign in again by running `claude` and typing `/login`),
the subscription's limit is reached or the CLI breaks. The usage line under
the gear says which one is in use and why (hover it). Those fallback turns are
billed to the API key.

How the CLI backend works (`app/cli.py`): one `claude -p` process is kept
open and fed a message per turn, so replies do not wait for it to start. It
is given none of Claude Code's own tools, settings, skills or `CLAUDE.md`
files; it sees only Nova's tools, through a small MCP endpoint that Nova
serves at `/mcp`. That endpoint runs nothing itself: a tool call waits there
for the result of Nova's own chat loop, which asks for approval exactly as on
the API. The process switches between `claude_model` and `claude_tool_model`
as the turn needs. If you cut her off, the CLI turn is interrupted too; after
a restart, a crash or a folded summary she resumes the CLI session or starts a
new one and hands it the recent conversation. Its files (prompt, MCP config
with a per-run token, session note) are in `data/cli`. Optional keys:
`claude_cli` (path to `claude.exe` if it is not on the PATH or in
`~/.local/bin`) and `cli_debug` (`true` prints timings to the console).

Using a personal Claude subscription to power your own app is a gray area in
Anthropic's terms, which are written around using Claude Code and claude.ai
directly; this is for personal use on this PC, and `"backend": "api"` is the
unambiguous option.

## Customize (`config.json`, restart after editing)

| Key | What it does |
| --- | --- |
| `name`, `persona` | Who she is |
| `claude_model` | The default chat model, e.g. `claude-haiku-5-5` (cheap). *Models* under the gear overrides it |
| `claude_tool_model` | Optional. The default tools model, e.g. `claude-sonnet-5-5`. Leave out to use `claude_model` for everything. *Models* under the gear overrides it |
| `claude_effort` | How hard she thinks: `low` (snappy) to `high` |
| `ollama_model` | Any Ollama model with tool support (`ollama pull <model>` first) |
| `avatar_model` | Live2D model to show, a path under `web/` to any Cubism 3/4 `.model3.json` |
| `sleep_after_minutes` | Quiet minutes before she dozes off; `0` keeps her awake |
| `whisper_model` | `base.en` is faster, `small.en` is more accurate |

To wipe her memory, close her and delete `data/memory.db`.

## Voice

Claude writes her words; a voice service only performs them. She speaks with
**Fish Audio** when it has a key, and with **OpenAI** otherwise. Everything
she says is sent to whichever service speaks it.

**Fish Audio (main voice).** Paste an API key from
<https://fish.audio/app/api-keys> between the quotes of `"fish_api_key"` in
`config.json`, or set the `FISH_API_KEY` environment variable (which wins if
both are set), then restart her. Settings in `config.json`:

| Key | What it does |
|---|---|
| `fish_voice_id` | Which voice she uses: the id at the end of a voice's address on fish.audio (`fish.audio/m/<id>`). Empty means Fish Audio's default voice. |
| `fish_model` | `s2.1-pro-free` costs nothing but is fair-use limited; `s2.1-pro` is the paid, faster-guaranteed one and needs API credit. |
| `fish_latency` | Optional: `balanced` (default), `low` or `normal`. |
| `fish_timeout_seconds` | Optional: how long to wait for Fish Audio before using OpenAI instead (default 6). |

Her audio is streamed, so she starts speaking while the rest of the line is
still being generated. Her mood is passed as a short cue (`FISH_CUE` at the
top of `app/voice.py`).

**OpenAI (backup voice).** OpenAI's realtime model (`openai_realtime_model`)
speaking as `openai_voice`, in the style described by `voice_style` and in her
current mood (`DIRECTION` in `app/voice.py`). It needs an OpenAI API key in
`%LOCALAPPDATA%\waifu\openai.key` (or the `OPENAI_API_KEY` environment
variable) and is billed to that account per use.

If Fish Audio has no key, rejects the key, runs out of credit, errors or takes
too long, that line is spoken by OpenAI instead and a note in the chat says
why, once. After a failure Fish Audio is left alone for a minute (ten after a
rejected key or an empty balance) and then tried again. Only if both fail does
she stay silent, with the reason in the chat.

## Avatar

She uses **Hiyori Momose**, Live2D Inc.'s free official sample model (the same
rig the earliest version of Neuro-sama used). It and the Cubism Core runtime
are covered by Live2D's Free Material License and proprietary software
license: fine for personal use, but read their terms before streaming
commercially or redistributing.

Her body follows what is going on: she turns to watch you type, leans in while
listening, looks away while thinking, puts her head down and gets busy while a
task runs, tilts her head when she needs your OK, and bobs along with her own
voice. Each emotion has its own posture, and she adds gestures herself (nod,
shake, wave, cheer, shy, bounce, lean, wink, dance, yawn). Leave her alone
for `sleep_after_minutes` and she yawns, nods off and falls asleep; move the
mouse, type or speak and she wakes up.

You can touch her with the mouse, and the cursor shows where:

- **Head pats**: rub the mouse back and forth over her hair (no button
  needed), drag across it, or just click it. She closes her eyes, blushes and
  leans into your hand for as long as you keep going.
- **Nose**: click it to boop her. **Cheeks**: click to poke one; she winks
  that eye and gets pushed aside. **Hair**: click a twintail to tug it.
- **Body**: click to poke her. Four pokes in a row and she sulks and ignores
  you for a moment.

Her body reacts at once. She also says a line about it, at most every few
seconds and never over herself or you; untick *Talk back when touched* under
the gear to keep the reactions silent. Touches are saved in her memory like
anything else you do.

**Background**: she sits in front of a scene (*Lived-in room*, *Gamer room*,
*Cozy room (old)* or *Night sky*), chosen with **Background** under the gear;
untick it for the plain pastel look. The choice is kept by the server in
`data/ui.json`, so the Market Wall window and a browser tab show the same
scene. The scenes are pictures in `web/assets/backgrounds`, listed in
`backgrounds.json` there. To use your own, put an image (SVG, PNG, JPG or
WebP, ideally 16:9) in that folder and add a line for it to the list, or just
replace one of the files. The scene is only a layer behind her: her model is
not changed, and clicks pass through it to her. `?backdrop=night-sky` or
`?backdrop=off` in the address tries one out.

Preview links: add `?emotion=smug`, `?activity=working` (also `watching`,
`listening`, `thinking`, `asking`, `speaking`, `drowsy`, `sleeping`),
`?gesture=wink&freeze=0.5`, `?touch=boop` (also `petting`, `pat`, `cheek`,
`hair`, `poke`, `pester`) or `?sleep=10` (dozes off after 10 seconds) to the
address. Poses, gestures and touch reactions are defined at the top of
`web/avatar.js`.

## Layout

- `app/server.py` — chat loop, approvals, summarizing, web server
- `app/models.py` — which provider and model plays the chat role and the
  tools role, and where their keys are kept
- `app/llm.py` — the Claude (API), Ollama and OpenAI-compatible backends, and
  the hand-over between two providers; `app/cli.py` — Claude
  through the Claude Code CLI, and the MCP endpoint that shows it her tools
- `app/tools.py` — what she can do on the PC; `app/t3.py` — the T3 Code bridge;
  `app/newsmap.py` — the NewsMap bridge; `app/web.py` — reading web pages and
  searching the web (public addresses only, size and time limits, results
  marked as untrusted)
- `app/toolkit.py` — the registry for add-on tools; `plugins/` — the add-ons
  themselves, one file each
- `app/memory.py` — SQLite storage
- `app/voice.py` — Whisper (speech-to-text), the Fish Audio voice and its OpenAI fallback
- `web/app.js` — chat, voice and mic; `web/avatar.js` — her body language
- `web/assets/backgrounds/` — the scenes behind her
- `web/model/` — the Live2D model; `web/vendor/` — the Live2D runtime
- `%LOCALAPPDATA%\waifu` — Python environment and the OpenAI key
