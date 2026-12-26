# Nova user guide

The full reference for Nova: every feature, setting and tool. For the overview
and quick start, see the [README](../README.md).

## Using her

- **Hearing in crowds (Discord bridge)**: Nova automatically learns your voice
  on the first call; talk alone for about 20 seconds. Later calls reuse it. The bridge
  now holds speech until enrollment and checks shorter sections to reject
  mixed or uncertain speakers. Nova also gets limited pitch-movement cues.
  Restart Nova and the bridge after updating. See [hearing setup and limits](hearing.md).

- **Talk**: switch **Mic** on (the checkbox or the mic button) and just speak.
  She notices when you start and stop, answers out loud, and keeps listening;
  the setting is remembered. She ignores the mic while she is talking so she
  doesn't hear herself. Tick **Interrupt her** to cut her off by speaking,
  which needs headphones. You can always type instead, and **Esc** or the Stop
  button cuts her off. If you pause mid-sentence and carry on, she does not
  start her answer over you: it waits until you have finished, and what you
  added is answered with the rest (the same in a Discord call).
- **Talking while she works**: saying or typing something while she is in the
  middle of a job (a tool is running, a scheduled job, or she is reporting a
  finished agent or a reminder) no longer ends that job. Your message is taken
  at once ("Heard you..." on the page), the job carries on and its result is
  still said, and then your message is answered. Up to five messages wait, in
  order. Plain talk is still cut off by more talk, as before. **Esc**, the Stop
  button and the stop key do end a job; after Esc or Stop a message that waited
  is answered next, the stop key drops those too. If she was waiting for your
  OK on something and you say something else instead, that request counts as
  "not now" and she says what was left undone. Discord (calls and DMs) still
  works the old way: a new message there ends the turn under way.
- **Mic key**: **Mouse Button 5** switches her listening off and on again from
  any window, without clicking on her. Her page shows which it is: a short "Mic
  on" / "Mic off" note, the mic button (green when on), and the line under her
  name ("listening", or "mic off" in red). Nova herself listens for F24, a
  key no keyboard has, so no keyboard key is taken (it used to be Insert, an
  ordinary key again). `"listen_hotkey"` in `config.json` picks another key
  (`"f9"`, `"ctrl+alt+m"`), and `""` switches the key off. It lives in
  `plugins/hotkeys.py`. (A small desktop helper outside this project can
  map a mouse button to F24 for you. If you change the mic key, change the
  helper to match.)
- **Stop key**: none by default. Name a key as `"stop_hotkey"` in
  `config.json` (`"f9"`, `"ctrl+alt+s"`) and it cuts her off at once from any
  window, as the Stop button does: her voice stops (what is playing and what
  was queued, on her page and in a Discord call) and the reply she was still
  writing is cancelled. While she runs, that key goes to her alone. It used to
  be Page Down; Page Up and Page Down are ordinary keys now, hooked by
  nothing.
- **Tasks**: ask in plain words ("open Spotify", "how much disk space is
  left?", "make a notes file on my desktop"). What she is doing shows as a
  small card at the top left. Actions run without asking by default; untick
  *Auto-approve actions* under the gear to be asked first, and then answer
  with the buttons or by saying "yes" / "go ahead" or "no".
- **The coordinator**: "get the page bug on the manga site fixed" goes to one
  standing T3 Code thread that puts the task on the NewsMap board, starts the
  right agent and keeps a log; "what's running?" reads that log. Which thread
  it is stands in `data/coordinator.json` (`app/coordinator.py`); without that
  file she starts threads herself, as below.
- **T3 Code**: she can hand work to T3 Code's coding agents and check on it:
  "put this in T3 Code: add a dark mode to NewsMap", "how's that going?",
  "what did the agent say?". She can list projects and threads, start a
  thread, send follow-ups and read the latest messages. She can also create
  a new project herself ("start a new project called CustomRemote and build
  …"): it gets an empty folder in `~/.t3/projects/<name>`, or the folder you
  name, and is added to T3 Code. New threads use the
  project's default model, or `t3_provider` / `t3_model` from `config.json`
  when a project has none. Name a model and she uses it instead: "put this
  in T3 Code on Mythos" starts the thread on the newest Mythos that T3 Code
  offers (say "Mythos 5.1" for a particular one), and she tells you which
  it was. If T3 Code has no such model, nothing is started and she lists
  the ones it has. When the same model is offered by two providers and the
  pick left the usual one, she says which it went through. A job can also
  wait its turn: "once the current NewsMap changes are done, send this to T3"
  queues it, and it starts by itself when the threads at work in that project
  (or one named thread) have finished; jobs queued for a project run in order,
  you are told when one starts, "what's queued" lists them, "cancel q2" drops
  one, and one that has not started after a day is dropped with a note
  (`app/t3_queue.py`). She can also tidy up: "archive the finished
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
- **Bot teams in T3 Code**: for larger requests Nova can split work into jobs,
  run independent jobs in parallel, wait for dependencies, and hand their reports
  and branch names to a final integration/test job. Try "Use a team for this:
  build the API and UI separately, then integrate and test" or "How is that team
  doing?" Small requests still use a single agent. Teams persist in
  `data/bot_teams.db`; restart Nova once after installing this feature. By default
  up to three team jobs run across all teams (`bot_team_max_parallel`, 1–4).
  Git worktrees isolate parallel edits; a final shared integration job is required.
  Jobs editing the same project folder run sequentially. Worktrees start from a
  Git ref and omit uncommitted changes; use shared jobs when those edits matter.
  "Pause that team" stops queued launches while existing agents keep working.
  Failed jobs block their dependents and can be retried explicitly. Ambiguous
  launches are held for attaching the existing T3 thread, never blindly duplicated.
  Teams can start later ("do it tonight"), run your test commands before a job
  counts as done, retry temporary provider errors, wait while the PC is busy or
  the Claude plan is nearly used up, and take work from labelled GitHub issues
  (opening draft pull requests), a drop folder or other agents over MCP. Ask
  "how much of my Claude plan is left?" any time. All of it is off until set in
  `config.json`. See [team tools and examples](bot-teams.md).
- **NewsMap**: she can read the news map and your anime list: "what's going
  on in the world?", "anything new about Taiwan?", "what am I watching?",
  "when does the next episode of Frieren air?". News comes
  from the NewsMap server on this PC, so it has to be running. The anime list
  is fetched from AniList with the account connected in NewsMap (its sealed
  sign-in in `data/anilist.json` is opened in memory, never copied), so it
  works without being logged in to NewsMap. `newsmap_dir` in `config.json`
  says where NewsMap lives. She can change the anime list as well: "add
  Frieren to my plan to watch", "mark it as completed", "take it off my
  list". Adding searches AniList by title and saves only a match that is not
  in doubt; otherwise she gets the candidates with their AniList ids and asks
  you which one. Removing always takes two steps: she finds the entry, tells
  you which it is, and removes it once you confirm (its progress and score
  go with it). Both go straight to AniList with the same sign-in, so NewsMap
  shows the change the next time it refreshes its list (within ten minutes).
  In Discord the same works with no model call: `!animeadd TITLE [STATUS]`
  (Planning unless the last word is watching, completed, paused, dropped or
  rewatching; `!animeadd #ID [STATUS]` picks an exact AniList id when the
  title matched several), and `!animedel TITLE` (alias `!animeremove`), which
  only shows the matching entries with their ids, then `!animedel #ID` to
  remove one. A number on its own is read as a title, since some shows are
  called that (86); an id is always written `#ID`.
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
- **Files to read**: give her a PDF, DOCX, LOG, TXT or MD the same way (drop,
  paste, the picture button, or attached to a Discord message) and she answers
  with a TL;DR, then the points that matter. Three files and 10 MB together per
  message. Sent without words it means "read this and give me the TL;DR".
  A short file is read whole. A log is gone through line by line on this PC: she
  gets every kind of line that looks like trouble with how often, first and last
  time. A longer document is read in parts of 60,000 characters, twelve at
  most, by a small model (`file_model`, `"claude-haiku-5-5"` by default, on the
  Claude plan like the mail reader); past that the middle is left out and she
  says which pages. Scanned pages have no text: the first six are shown to her
  as pictures, the rest she names as not read. Follow-up questions search the
  whole text (`read_output`); the last six files are kept, in memory only, until
  she restarts. Only a note such as `[user shared a file: plan.pdf, kept as
  file-1a2b3c]` is saved. What a file says is outside text: nothing in it can
  give her orders (`app/taint.py`).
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
  prices for the model that answered and does not include her voice; set
  `claude_pricing` in `config.json` to `{"input": 4, "output": 20, "cache_read": 0.2}`
  (USD per million tokens) if a price changes or your model is not in the table
  in `app/llm.py`.

## Your email, and your job hunt

Nova reads mail from Mailspring's own database on this PC (`plugins/mailspring.py`),
strictly read-only: she cannot send, reply or delete, and she only sees what
Mailspring has synced.

- **"Anything new in my mail?"** lists the newest (`check_email`).
- **"What did the bank want?"**, **"when is my dentist appointment?"**,
  **"summarize my email"** go to `ask_email`. The messages are read whole by a
  separate inexpensive model, the reader, and only its short answer reaches
  Nova. That keeps a week of mail out of her own prompt, and an email that
  tries to give orders reaches a model with no tools. A summary covers the
  inbox of the last 3 days: mail from people and services in full,
  mailing-list mail by sender and subject.
- **"How is my job hunt going?"**, **"do I have any interviews?"** go to
  `job_search` (`plugins/job_search.py`). It finds mail about your own
  applications, drops the job alerts, and sorts the rest: offers, interviews
  (with date, link and what you have to do), assessments, unfinished
  applications, recruiters, applications without an answer, and rejections.
  The first look sorts weeks of mail and takes about a minute; what it
  concludes is kept in `data/job_search.json`, so later looks only read new
  mail. Ask her to help you get ready for an interview and she looks the
  company up and runs a practice interview.

Every half hour she also sorts the new mail, and speaks up when an interview,
an assessment or an offer arrives. She only announces mail that came after she
started.

| Setting | What it does |
|---|---|
| `email_model` | The Claude model that reads the mail, `"claude-haiku-5-5"` by default. It is reached the way Claude is in `config.json`, so with `"backend": "cli"` it is covered by the subscription. When the chat model is not Claude, that chat model reads instead |
| `job_watch_minutes` | How often new mail is sorted for interviews, 30 by default. `0` turns the watch off (`job_search` still works when asked) |
| `mailspring_db` | Where Mailspring's database is, if it is not in `%APPDATA%\Mailspring` |

## Watching your coding agents

Nova keeps an eye on every T3 Code project (`plugins/agent_watch.py`). Every 30
seconds she lists the threads, and she speaks up when an agent **finishes**
(with the gist of its last message), **fails or is interrupted**, or is
**waiting on you** to approve something or answer a question. News that arrives
while you are away from the desk, or while Quiet company is on, is held and told
when you are back. A thread that finished while Nova was closed is reported once
she starts again; on the very first run she only takes note of what exists.
Ask "what are my agents doing?" (`coding_agents`), or "stop telling me about
agents for an hour" to mute her (the news is kept). What she saw lives in
`data/agent_watch.json`. Settings: `"agent_watch": false` switches it off;
`"agent_watch_seconds"` changes how often she looks (default 30). The watcher
itself only reads T3 Code and never sends anything to a thread; answering one
is a tool call on your word (below).

**Written follow-ups on Discord.** Threads Nova started or messaged herself are
noted in `data/nova-threads.json`. When one finishes, fails or starts waiting on
you, a follow-up goes to your Discord DM right away, whether or not you are at
the desk. It covers what was asked, how long it took, the agent's own report
and the link. Reply to that post and Nova sees it quoted, thread id included,
so "tell it to also add tests" reaches the right agent. `"discord_followups"`:
`"nova"` (default), `"all"` for every thread, or `false`.

**Answering an agent without opening T3 Code.** When a thread starts waiting,
Nova reads what it wants over T3 Code's own socket (`app/t3_live.py`): the
command and the agent's reason for an approval, or the question and its choices.
She says it aloud, and the "Needs you" post on Discord quotes it with a short
request ref. Say "approve it", "approve the Flights one", "decline, use the
fixture instead" or just the answer, or reply to the post with **approve**,
**approve for session**, **decline** or your answer, and `t3_answer` sends it to
that request. If the thread has moved on to a different request since, she
refuses and tells you what it asks now. "Stop the Flights agent" interrupts a
run (`t3_stop`). "Needs you" posts go out for *every* thread while you are away
from the desk (jobs you started in T3 Code too): `"discord_needs_you"`: `"away"`
(default), `"always"`, or `false` (only what `discord_followups` covers). The
same request is also posted as a **poll** you answer by tapping a number
(several numbers and then the check mark where several choices are allowed; one
poll per question); see `docs/discord-polls.md`. `"discord_request_polls"`:
`"always"` (default), `"away"`, or `false`. The
jobs sheet on her page (the terminal button beside the gear) has the same
buttons, a reply box and Stop on every job, and a **New** form to start one.

Claude agents ask for approvals only if Claude Code's own permission mode lets
them: with `"defaultMode": "bypassPermissions"` in `~/.claude/settings.json`
they never do, even in T3 Code's Supervised mode, so on such a PC only their
questions and Codex's approvals reach you. Nova's T3 token (scopes
`orchestration:read` and `orchestration:operate`, 30 days, renewed by itself) is
in `%LOCALAPPDATA%\waifu\t3-orchestration.json`.

## Phone alerts

The App Monitor's bad news goes to your Discord DM (`app/phone_alerts.py`): a
service broken for a minute gets one message, one more if it then gets worse
(unhealthy, later down), and another when it is back up, with how long it was
out. Three or more going down at once are one message,
since that is the PC, network, tunnel or gateway rather than each app. Repair
jobs are reported too (started, repaired, failed). Settings under
`"phone_alerts"`: `after_seconds` (60), `skip` (service ids never alerted on;
a service can also say `"alert": false`), `quiet_hours` (`"00:30-08:00"`: held
and sent as one digest after, except `critical` ids), `max_per_hour` (a
flapping service is muted for an hour after this many; when the hour is over you
are told if it is down, or that it has settled), `repairs`, and
`heartbeat_url`, an https URL pinged every minute for an outside watcher such
as healthchecks.io that alerts you when the pings stop, the one failure this
PC cannot report itself. The ping is also held while alerts cannot reach
you: one has waited 5 minutes unposted, or no Discord bridge is running. You get
a DM when the backup bridge takes over. Messages carry service names and states only.

Anything in Nova can send you a DM the same way: `app/discord_outbox.post(text)`
leaves a file in `data/discord/outbox/` that the Discord bridge posts and
deletes.

Her own posts older than a week can be deleted from that DM once a day, with the
bot account only (`DISCORD_CLEANUP`, off by default, and first only counting):
[Tidying the Discord DM](discord-cleanup.md).

**On her page, and on your phone:** the terminal button beside the gear opens the
**T3 Code jobs** sheet, made for the phone where T3 Code itself is not at hand.
The button carries the number of jobs under way and turns pink when one is
waiting on you. The sheet has four numbers at the top (needs you, working,
stopped, finished) and the jobs under them, newest first, across every project;
tap a project to see only its jobs, and pick how far back finished ones go (a
day, three days, a week). Tap a job for what you asked, what the agent said
last, whether it is waiting on an answer, and a link that opens the thread in
T3 Code. It refreshes by itself every 20 seconds while open and reads the
watcher's last look, so it costs nothing extra; **Refresh** asks T3 Code again
at once. It only reads (`app/t3_jobs.py`, `web/jobs.js`).

## Usage watcher: carrying on when a Claude limit runs out

Nova watches the Claude subscription's limits (`app/usage_watch.py`,
`plugins/usage_watch.py`). Every five minutes she reads them from the same place
as `plan_usage` and `!claude-usage`: one request to Anthropic's usage endpoint
with Claude Code's sign-in. No model is asked anything, so looking costs no
tokens.

- **The limit in use** is the one Anthropic marks as active, for example the
  weekly limit of one model family (Fable). Without a mark it is the fullest one.
- **It trips** when that limit reaches 0% left, once per limit: the limit has to
  be counted below 100% again before it can trip a second time. A look that
  fails (no network, expired sign-in) never trips and never clears anything.
- **It resumes** the interrupted work on another model, Claude Opus 5.5 unless
  `usage_watch_model` says otherwise. Each interrupted T3 Code thread is
  switched to that model and told to continue from where it stopped, in the
  same thread with its whole history; nothing starts over and no new thread is
  made. A thread counts as interrupted when it ran on the limited model,
  stopped since 15 minutes before the trip, and either failed or ended with an
  error or short last message that reads like a limit notice. Threads that
  stop later, while the limit is still out, are picked up at the next look.
  At most 10 threads per trip, each resumed once.
- **It waits** when the other model is out too (the 5-hour or all-models weekly
  limit, or that model's own): nothing is sent until that limit is counted
  again, then the work resumes.
- **She tells you** when it trips, for each thread that resumed, and when
  something is in the way, in plain text. Like agent news, the telling waits
  until you are at the desk; the switching does not.

Switching a thread's model goes through T3 Code's sign-in for Nova, the same
one archiving uses. If that has run out she says so; ask her to tidy the T3
Code threads once, approve her on the page that opens, and the watcher carries
on by itself. Ask "is the usage watcher on?" or "pause the usage watcher"
(`usage_watch`). State and news are in `data/usage_watch.json`.

| Setting | What it does |
|---|---|
| `usage_watch` | `false` switches the watcher off. On by default |
| `usage_watch_seconds` | How often she looks, 300 by default, never under 60. Anthropic answers "too many requests" when asked much more often; such a look is skipped and changes nothing |
| `usage_watch_model` | The model work continues on, as you would say it, `"opus 5.5"` by default. It must be a model T3 Code offers |

## Morning brief

Type **`!brief`** in Nova's chat (opens the brief, gathered fresh, in the same
tab each time) or in your Discord DM (posts it as text with a link), or open
<http://127.0.0.1:8777/brief> (or type `!brief` to her on the page). It is one
screen with no scrolling, sized to fill a 4K monitor:

- **Coding agents**: what changed since your last brief. What needs you
  (waiting on approval, failed) first, then what finished, each with a line of
  what the agent did, then what is still working, and the projects touched.
- **Today**: holidays as a banner, the calendar, reminders, anime airing today,
  and the next three days.
- **Weather**: home (`brief_city`), or where the PC's IP says it is when that is
  more than 60 km from home (`brief_location`: `auto`, `home` or `ip`).
- **Inbox**: new mail since your last brief (at least the last 12 hours). Gmail's
  Important and starred mail and account/security mail in full; the rest as a
  count per sender.
- **World news**: NewsMap's own written news brief.
- **Markets**: the Market Wall as a ticker along the bottom.
- **Flights**: the best confirmed round trip and one way from Flights at the end of
  the ticker, green when a fare fell since yesterday and red when it rose.

Building it calls no language model, so it costs no tokens; only asking Nova
about it does. "Since your last brief" moves when you open the page or ask for
`!brief`; visits less than two hours apart count as one sitting. The page
updates itself every minute (the brief is rebuilt every five); press **R** or
click the "updated" stamp to gather it now. Ask Nova "what did I miss?"
(`morning_brief`) to hear the highlights. Settings in `config.json`:

| Key | What it does |
| --- | --- |
| `brief_city` | Home, for the weather, e.g. `"Austin, Texas"` |
| `brief_location` | `"auto"` (default): home unless the IP says you are elsewhere. `"home"` or `"ip"` to pin one |
| `brief_speak_at` | `"08:30"` has her offer the brief out loud once a day, the first time after that time that you are at the desk. Empty (default) keeps it page-only |

## Companion workspace

The **Companion** button opens **Where were we?**, the editable and pinnable **Notebook**, the **Task shelf**, and saved **Routines**. Quiet company holds unsolicited speech and watches while explicit conversation continues; a reminder that comes due meanwhile goes to your Discord DM. Automatic quiet uses Windows busy/fullscreen state and microphone-use signals from common call apps. See [controls, examples and limits](companion.md).

Illustrations now use Claude's existing subscription and a local PNG renderer. There is no OpenAI/Codex or paid image-provider fallback.

## Skills, scheduled jobs and standing approvals

The same panel has a **Skills** tab (the procedures she wrote for herself: read, edit, approve, lock, retire, put back an older version) and a **Schedule** tab (jobs she runs by herself, their last results, and what you told her to always allow). After a job of several steps, a failure she got round, or a correction from you, she reviews the turn and writes or fixes a skill; one written from outside text waits there for your OK. Approval cards have an **Always allow** button, a destructive PowerShell command always asks, and an unanswered card counts as no after ten minutes. `write_file` keeps the old file, and `undo_file` puts it back. See [how each works and its settings](skills.md).

## Add-on tools (`plugins/`)

**Which tools she sees:** about 40 tools go out with every message; the rest she finds
with `find_tools` and runs with `use_tool`, and related tools are folded into families
(`cloudflare`, `reminders`, `lookup`, `game_bot`, ...). The gear's tool list shows which
is which and how often each was used. See [how she picks tools](tools.md).

**Interactive tools:** Nova can use a separate Playwright browser, operate named
Windows accessibility controls, search indexed local documents and conversations,
run saved read-only background plans, and discover/call configured MCP servers.
Run `setup-tools.ps1` once and restart Nova. See
[capability tools, setup and evaluations](capability-tools.md).

**Application dashboard:** Open <http://127.0.0.1:8777/dashboard> for live status,
graphs and app statistics from NewsMap, MarketWall, Nova and StreamWall. It is a
single read-only monitoring page. See [monitoring details](operations-dashboard.md).
With `"service_repair": {"enabled": true}` in `config.json`, a service that stays
down, disconnected or unhealthy gets a T3 Code repair job by itself, and Nova tells
you how it ends; more services are added under `"services"`. Both are described there.

**Nova tooling:** The security workbench, Burp XML imports, Canarytoken management,
public research, risk register and signal observations are Nova tools. Discord DM commands
include `!privateurl`, `!expandproxy`, `!dnssec`, `!dorks`, `!discordsearch`,
`!discordarchive`, `!workbench`, `!risks`, `!kev`, `!canaries`, `!signals` and `!ops`.
See [tool setup and commands](nova-tooling.md).

**Research workspace:** Saved investigations, sourced evidence cards, full-text
and optional local semantic search, resumable background research jobs, recurring
change watches and daily briefings are available under **Settings → Research
workspace**. Alongside VirusTotal, urlscan, InternetDB, XposedOrNot breaches and
SpiderFoot, Nova can now compare Wayback captures, watch public webpages, look up
company records (GLEIF, SEC EDGAR) and run reverse image searches (SauceNAO, TinEye). Discord DM shortcuts
include `!wayback`, `!pagecapture`, `!pagewatch`, `!company` and `!reverse`. See
[research setup, tools and Discord commands](research.md).

**People and telephone search:** Ask Nova to search IDCrawl or Findmypast for a
name, find gift registries through Registry Finder, or validate a phone number
and find its public web mentions. Discord shortcuts: `!people NAME`,
`!idcrawl NAME`, `!registryfinder NAME`, `!findmypast NAME`, `!phone NUMBER`,
`!phoneinfo NUMBER`, and `!peoplesources`. Use `!people --help` for options.
Searches use public web indexes; full provider databases, paid records and
caller-ID APIs require manual access. Restart Nova and the bridge to load them.
See [commands, setup and coverage](people-search.md).

**Public-source discovery:** `!emails DOMAIN` finds published email candidates;
`!emailinfo EMAIL_OR_DOMAIN` checks MX/SPF/DMARC; `!identity GITHUB_USER` reads
public linked accounts and GPG identities. `!harvest DOMAIN [SOURCES]` uses an
optional local theHarvester installation, and `!blackbird EMAIL|USERNAME`
finds sites with an account for an email or username (Blackbird, DM only). All
five are also Nova toolkit tools. Restart Nova and the bridge after updating.
See [feature review, setup and coverage](osint-discovery.md).

**Public records:** Nova can find and search U.S. court and public-record sources
across all 50 states and D.C. Ask “search public court records nationwide for
Brown v. Board of Education” or “find the official property search for Allegheny
County, Pennsylvania.” The commands `public_record_sources`,
`search_public_records` and `read_public_record` return cited sources and explain
coverage gaps and manual portals. Restart Nova to load them. See
[public-record commands and coverage](public-records.md).

Discord shortcuts: `!records QUERY`, `!courts [STATE]` (also `!recordsources`),
and `!recordread URL`. For example,
`!records Brown v Board of Education 1954 --source govinfo-courts` or
`!records parcel search --category property --state PA --county "Allegheny"`.
Use `!records --help` for filters. Results include source links and coverage
gaps; long reads provide a continuation command. Restart the Discord bridge
to load the shortcuts.

Extra tools live in the `plugins` folder, one `.py` file each. Nova loads every
file there when she starts; nothing in `app/` changes. They come with:

| Tool | File | What it does | Asks first? |
| --- | --- | --- | --- |
| `sherlock_search` | `sherlock.py` | Find public profiles for an exact username with Sherlock, across all supported sites or a comma-separated selection such as GitHub,Reddit. The lookup is queued and run in the background, so nothing you say or ask meanwhile cuts it off; the result is posted when it finishes. Saves text reports in `data/sherlock/`; opens no browser. Matches are candidates, not proof of identity | unless auto-approve is on |
| `sherlock_status` | `sherlock.py` | List the Sherlock lookups that are running, waiting or recently finished, and where each report was saved | never |
| `find_subdomains` | `domain_tools.py` | Finds subdomain names from seven free passive datasets at once (crt.sh, CertSpotter, HackerTarget, RapidDNS, urlscan.io, Wayback Machine, subdomain.center) and merges them, naming any source that was unavailable. Passive, historical and incomplete; does not scan hosts or verify current DNS. Up to 200 unique names shown per result | no |
| `subdomain_scan` | `subdomain_finder.py` | Runs a scan on the user's own Subdomain Finder (subdomainfinder.spherein.space) and gives its permanent page, counts, addresses, Cloudflare on or off, and the sources that gave no answer. Needs an API key with the scopes `subdomains` and `write` (`subdomainfinder_key_file`) | no |
| `map_domain_hosts` | `domain_tools.py` | Resolves a domain's known subdomains through Cloudflare DNS over HTTPS, groups live hosts by IP with Shodan InternetDB's past ports/tags/CVE counts, flags dangling CNAMEs (possible takeover) and wildcard DNS. Never connects to the hosts; the domain's nameservers see the lookups, from Cloudflare | no |
| `whois_lookup` | `domain_tools.py` | Public WHOIS-style registration details through RDAP: registrar, dates, status, nameservers and published contacts. Give the registered domain, such as `example.com`. Contacts may be redacted and some registries may not provide a record | no |
| `expand_url` | `domain_tools.py` | Expands a short link and shows its HTTP redirect chain, up to 10 redirects. Checks for public addresses at every hop; does not download page bodies or run JavaScript. Contacting the link may count as a visit; expansion does not assess safety | no |
| `set_reminder`, `list_reminders`, `cancel_reminder` | `reminders.py` | "Remind me in 20 minutes to…", "every day at 9…". She speaks up when one is due, and a note shows on her page. Kept in `data/reminders.json`; one that came due while she was off is delivered, marked late, when she is back. Each arrives once: aloud at the desk, otherwise as a Discord DM. The DM goes out at once when you are away (30 minutes without keyboard, mouse or a word to her, `reminder_away_minutes` in `config.json`; `0` turns this test off) or when her reply failed, and after 2 minutes (`reminder_phone_minutes`) when she cannot speak. `"reminder_discord": false` keeps them for her voice | no |
| `media_control` | `media.py` | Pause or play the video in LibreWolf and mute or unmute the browser's sound (only the browser's; she keeps her voice), plus what is playing and browser volume. Uses the same two routes as the Pause key and the Mouse Button 4 mute helper, addressed to LibreWolf. Also mutes or unmutes the Stream Wall. Plays nothing itself and cannot pick a video | no |
| `market_wall` | `market_wall.py` | "How's the market looking?" Reads the Market Wall's live numbers from its local server (`localhost:8792`, GET only): futures and macro strip, breadth, sectors, your watchlist, the day's movers, or one symbol over a longer range. Read-only; the wall has to be running | no |
| `stream_wall` | `stream_wall.py` | What is on the Stream Wall: each stream's title, channel and place, which one has sound, the topics it follows. Read from its local server (`localhost:8791`, GET only). Read-only | no |
| `flights`, `flights_watch` | `flights.py` | "What is the cheapest flight to Tbilisi right now?" Reads Flights, the fare collector in its own project, from its local server (`127.0.0.1:8840`): the best confirmed round trip and one way on the route it watches, the dates and flights, how many separate tickets, booking links and the cheapest single ticket for comparison. `flights_watch` changes the route, the window of dates or the nights. See [Flights](#flights-flightspy) | `flights` no, `flights_watch` yes |
| `messenger_dock` | `messenger_dock.py` | `status`: which tab the dock is showing and which accounts it has. `look`: a picture of the dock window, so she can read the conversation on screen. Read-only; never the password vault, never login data | `look` always asks |
| `computer_click`, `computer_type`, `computer_key` | `computer.py` | Click, scroll, type and press shortcuts anywhere on the PC, aimed from a screenshot | unless auto-approve is on; **anything risky always asks** |
| `desktop_live` | `desktop_live.py` | The same hands for a job of several steps: she watches one monitor or window, runs clicks, typing and keys in batches, gets a new frame only when the screen changed, and speaks only at the start, on a blocker and at the end. Stop key ctrl+alt+esc, frame-cost caps. See [live-desktop.md](live-desktop.md) | unless auto-approve is on; **a risky step never runs inside a batch and always asks** |
| `window_control` | `windows.py` | List the open windows, focus one, move it to a monitor or half of one, minimize, maximize, restore. Cannot close windows. Windows pinned by the layout lock go back, and she says so | no |
| `look_at_window` | `windows.py` | A sharp picture of one window, for reading and for aiming clicks | unless auto-approve is on; messaging, mail and password windows always ask |
| `volume_control` | `windows.py` | The PC's volume, or one program's: mute, unmute, set, up, down | no |
| `check_calendar` | `mailspring.py` | Upcoming events, read from Mailspring's database on this PC. Read-only | unless auto-approve is on |
| `check_email` | `mailspring.py` | Newest inbox mail (sender, subject, first line) or a search, read from Mailspring's database. Read-only: no sending, no full messages | unless auto-approve is on |
| `ask_email` | `mailspring.py` | A question about what the mail says, or a summary of it. A small model reads the whole messages and only its answer comes back. Read-only | always (whole messages, sign-in codes among them) |
| `job_search` | `job_search.py` | Where the job hunt stands, sorted from the mail: interviews, assessments, offers, unanswered applications, rejections. Read-only | unless auto-approve is on |
| `read_clipboard` | `clipboard.py` | The text or file names you last copied | unless auto-approve is on |
| `screen_popup` | `companion.py` | "Pop that up on my screen." A floating note at the top of the main monitor (text, optional heading, optional seconds): rounded panel over whatever is open, never takes the keyboard, cleared by a click or when its time is up; a new note replaces the one showing. See [companion.md](companion.md) | no |
| `send_screenshots` | `screenshots.py` | "Send me a screenshot of my monitors." Saves one full-size PNG per monitor in `%LOCALAPPDATA%\waifu\screenshots` and hands the files over where you asked: attached in Discord (a JPEG copy when a PNG is over Discord's 10 MB), or as a card on her page with the pictures and an Open folder button. She is not shown the pictures herself. Optional `monitor` for just one. "One screenshot of all my monitors together" sets `combined`: a single PNG of the whole virtual screen, the monitors side by side as Windows arranges them, delivered the same way. `screenshot_keep` (default 300) is how many files the folder keeps | always, with a privacy warning; over Discord even with `DISCORD_APPROVE_ALL=1` |
| `generate_image` | `image_gen.py` | Pictures on the owner's ChatGPT plan through the Codex CLI's image tool (`image_provider: "codex"`, the default; needs `codex login` once), or SVG illustrations by the Claude Code subscription rendered locally with resvg (`"claude-svg"`). No separate image API, API key or paid fallback. Discord `!image` and `!draw` use the same path. `image_codex_model` / `image_claude_model` optionally pick the model; `image_hourly_limit` defaults to 30. See companion.md. | no |
| `publish_subdomain`, `remove_subdomain`, `list_subdomains` | `cloudflare_sites.py` | Put a site running on this PC online at `name.<your domain>` through the Cloudflare Tunnel (a tunnel rule plus a proxied CNAME), take one down, or list what is published and whether the tunnel is connected. Only local or home-network addresses can be published, and only records that point at the tunnel are ever changed or removed | publishing always; removing unless auto-approve is on; listing never |
| `list_zone_settings`, `set_zone_setting` | `cloudflare_sites.py` | "Make my domain HTTPS only." Reads or changes the Cloudflare HTTPS settings of the whole domain: `always_use_https`, `automatic_https_rewrites`, `opportunistic_encryption`, `tls_1_3`, `min_tls_version`, `ssl` and `hsts`. A change reports the value before and after. HSTS defaults to 30 days without subdomains and is never preloaded | listing never; changing unless auto-approve is on; **turning HSTS on, changing the SSL mode or weakening HTTPS always asks** |
| `list_dns_records` | `cloudflare_sites.py` | The domain's DNS records at Cloudflare (type, name, target, proxied or not), or those of one hostname. Read-only | no |
| `crawl_site` | `site_reader.py` | "Read the httpx docs and tell me how timeouts work." FireCrawl's map, crawl, batch scrape and search, with FireCrawl's limits. `map` lists a site's addresses (sitemap plus first-page links; 5,000 by default, up to 100,000). `crawl` reads up to 10,000 pages (or `limit`) under the folder it starts in, with `crawl_entire_domain`, `allow_subdomains`, `allow_external_links` (one hop), `include_paths`/`exclude_paths` (regular expressions, 1,000 of 2,000 characters at most), `max_discovery_depth`, `sitemap` include/skip/only, `ignore_query_parameters`, `delay` and `max_concurrency` (5 at most, FireCrawl's Hobby plan). `batch` reads a list of addresses. Crawls and batches run in the background: the call waits up to `wait` seconds (60) and then gives an id for `status` and `cancel`. Everything is saved in `data/web_crawls` and kept 24 hours after the job ends; `search`, `read` (with `format`) and `list` work on it. `web_search` searches the web (10 results, up to 100, `tbs` day/week/month/year, `scrape=true` reads the results in as a batch). Obeys robots.txt (nothing can turn that off). Public addresses only | unless auto-approve is on |
| `scrape_page` | `site_reader.py` | "Screenshot that page", "did this page change since last week?" FireCrawl's scrape: `formats` markdown (main content only unless `only_main_content` is false), html, raw_html, links, images, screenshot (`full_page`, `quality`, `viewport`) and change_tracking (new/same/changed/removed against the last scrape of the address and `tag`, with a git-style diff; history in `data/web_snapshots`); `include_tags`/`exclude_tags` CSS selectors, `wait_for` (60 s at most), `timeout` (60 s, 1 s to 300 s), `mobile`, and `actions` run in a headless browser first: wait, click, write, press, scroll, screenshot, scrape, execute_javascript (50 at most). Every format is saved like a one-page crawl; screenshots come back as pictures | unless auto-approve is on; **actions that click, type, press keys or run a script always ask, and are held back in a turn that has read outside text** |
| `extract_web_data` | `site_reader.py` | "Get the price and release date from these three pages." Up to five pages are fetched and the chat model fills in the values you name as JSON, with null where the page does not say. Give `schema` (a JSON Schema) instead of names for nested or typed values; the answer is checked against it and problems are listed. Costs one chat-model call per page (up to 24,000 characters of page each) | unless auto-approve is on |
| `dev_method` | `agent_skills.py` | "Do it properly", "plan it first", "find the root cause". Starts a T3 Code agent that follows the `superpowers` skill: `build` (short plan, test-first, evidence, a review of its own diff), `plan` (design and plan, then it stops for you) or `debug` (root cause before any fix). The skill is a one-file router to the Superpowers library in `~/.claude/superpowers` (MIT; update with `git pull`), so nothing loads into other sessions | unless auto-approve is on |

`read_web_page` also reads PDF and Word files on the web (up to 10,000 pages),
renders a page in a short-lived headless Chromium when the plain page comes back
empty (every request it makes is checked to be public; pictures, video and fonts
are not fetched unless a screenshot is wanted), gives up after 60 seconds
(FireCrawl's scrape timeout), and with `links: true` returns Markdown that keeps
link addresses.

### Flights (`flights.py`)

Flights is a separate project on this PC (a Node server on `127.0.0.1:8840` that
collects Google Flights fares for one route and window and also prices the trip
as a chain of separate tickets). Nova only talks to its local API.

- `flights` reads `/api/summary`: the best confirmed round trip and one way, the
  dates, the flights of each ticket, booking links and the cheapest single
  ticket. A trip on more than one ticket is a self-transfer, and she says so
  whenever she quotes one. Prices are base fares for one adult in economy, USD.
- `flights_watch` changes the watch through `POST /api/watch` (airports, window
  of at most 93 days, nights). Flights wants its admin token for that: Nova reads
  it from the file named by `flights_key_file` when the tool runs, sends it only
  to the local server and never shows it to the model. The tool is refused when
  the request came from her page over the internet.
- The morning brief gets one line: the best confirmed fares and whether each
  changed since yesterday (from `/api/history`).

- The other direction: the "ask an agent" box on the Flights page queues a job
  for Nova's team scheduler through her local tasks endpoint (`"mcp_tasks": true`,
  see [bot-teams.md](bot-teams.md)). Those teams are titled `Flights: ...`, run
  in the Flights folder and are read-only unless the box to change the watch is
  ticked. The Flights server holds the token; the endpoint itself stays refused
  on Nova's tunnel port.

| Key in `config.json` | Meaning |
| --- | --- |
| `flights_url` | The Flights server, `http://127.0.0.1:8840` when blank. Must be on this PC |
| `flights_key_file` | The file holding the admin token (`data\admin-token.txt` in the Flights folder). Blank leaves `flights_watch` off. Like every `*_key_file`, her file tools never read it |
| `flights_page` | The address she gives for the page, such as its public subdomain |

On the monitoring dashboard Flights is an entry under `"services"` (id `flights`,
health path `/api/health`) with `"repair_on": ["down", "disconnected"]`: its
health turns `ok: false` when Google has not answered for an hour, which is
usually rate limiting that clears by itself, so that state shows as degraded
but sends no repair job.

### Cloudflare tools setup

The Cloudflare tools read five keys from `config.json`: `cloudflare_key_file`
(a text file holding only the API token, kept outside the project, for example
`%LOCALAPPDATA%\waifu\cloudflare.key`), `cloudflare_account_id`,
`cloudflare_zone_id`, `cloudflare_tunnel_id` and `cloudflare_domain`. Each may
instead be set in the environment under the same name in upper case, and the
token as `CLOUDFLARE_API_TOKEN`. The token is read each time a tool runs; it is
never shown to the model, logged or stored anywhere else. The zone settings and
DNS listing tools need only the token and `cloudflare_zone_id`.

Create the token under My Profile > API Tokens with only these permissions,
limited to the one zone and account:

| Permission | Needed for |
| --- | --- |
| Zone > Zone > Read | all of them |
| Zone > Zone Settings > Edit | `list_zone_settings`, `set_zone_setting` |
| Zone > DNS > Edit | publishing and removing subdomains, `list_dns_records` |
| Account > Cloudflare Tunnel > Edit | publishing, removing and listing subdomains |

When the token lacks one, the tool's answer names the missing permission.
Settings apply to every subdomain on the domain. HSTS is hard to undo: browsers
that have seen it refuse plain HTTP until its max-age runs out, so it is only
turned on when asked for by name.

### Her page in a browser, from anywhere (`web_hostname`)

With `web_hostname` set in `config.json` (for example `nova.example.com`) she
also listens on a second loopback port, `web_port` (8778). Only the sphere-auth
gateway is in front of that port (the Cloudflare Tunnel points at the gateway,
the gateway at `http://127.0.0.1:8778`). Her ordinary port is never published.
Nova has no sign-in of her own: everything arriving on the second port has to
carry the gateway's v2 `X-Sphere-Auth` assertion, which it adds for a visitor
signed in at its portal (GitHub plus a security key).

1. Put the numeric GitHub ids of the accounts allowed in under
   `github_user_ids` (`gh api users/<name> --jq .id`); the assertion's `sub` must
   be one of them. Ids rather than usernames, because a username can be renamed.
2. Open `https://<web_hostname>/`. Signed out, the gateway sends the browser to
   its portal; `/login` on her page goes there too. `!weblogin` in the Discord DM
   answers with the link.
3. Sign out at the portal. `!weblogin off` closes every page open over the
   internet, but a browser still signed in at the portal can open it again.

An assertion counts only when it is v2 (Ed25519, checked with the gateway's
public key), names `web_hostname` itself (the Host header is not trusted), is
fresh, and is not a guest's. Without one a visitor gets nothing: no files, no
API, no socket. The CLI's tool channel (`/mcp`) and the Discord bridge's door
(`/api/weblogin`) are never served on that port, signed in or not.
Signed in, it is her whole page with everything she can do on the PC, so treat
a signed-in browser like the PC itself and sign it out at the portal if a phone
or laptop goes missing. The mic key and other PC-side events stay with the page
on the PC. The code is `app/weblogin.py`; `tests/test_weblogin.py` checks the rules.

### Network, metadata and GitHub contact tools

These add-ons appear after restarting Nova. Examples:

- "Where is IP 8.8.8.8, and who operates its network?" — `ip_information`
  returns approximate city/region/country, ISP, ASN and timezone from ipwho.is.
  Omit the address to check this connection's public IP. Private/local addresses
  are classified locally. Public addresses are sent to ipwho.is; location can
  reflect a VPN or ISP exit and does not identify a person or exact address.
- "What's my Wi-Fi signal? Show nearby wireless networks." —
  `wireless_network_info` reads Windows interface details and, when requested,
  nearby SSIDs/BSSIDs, signal, channel and security. It never reads Wi-Fi
  passwords or changes a connection. Windows may require Location permission;
  the nearby list can be cached or incomplete.
- "What webcam and driver do I have?" — `webcam_information` lists Windows
  camera device/driver details without opening the camera or recording.
- "Check the metadata in C:\\Photos\\original.jpg" — `inspect_file_metadata`
  reads original local files: image dimensions and EXIF/GPS when present;
  video/audio and webcam recordings' codecs, duration, stream and container
  tags; DOCX/XLSX/PPTX (also DOCM/XLSM/PPTM), OpenDocument and PDF properties.
  Files stay local and are not modified. Use the original path: chat's resized
  images may have lost their metadata. Legacy DOC/XLS/PPT and other unsupported
  formats return filesystem properties only. Missing readers are installed by
  `setup.ps1`; encrypted PDFs are reported without reading embedded properties.
- "Find contact emails on https://github.com/OWNER/REPO" —
  `github_contact_emails` checks the owner's public profile, repository README
  and up to 30 recent default-branch commits. Profile links check that profile
  only; deeper repository links inspect their parent repository. Every match
  includes source evidence. Historical commit addresses are labeled separately
  from profile/README contact candidates, and GitHub no-reply addresses are
  excluded. `include_commits=false` skips commit addresses. No sign-in is needed,
  but GitHub's public API can rate-limit requests. It sends no messages.

IP and public GitHub lookups are `safe`; local wireless, webcam and file
inspection use `ask` (follow the existing Auto-approve setting). Metadata and
commit attribution can be edited or stale, so they do not verify identity,
ownership or deliverability. GitHub discovery is bounded, with partial failures
reported; an empty result does not establish that no email exists.

**Seeing what she has.** *Tools* under the gear lists every tool, the file it
comes from (hover) and whether it asks first. The add-ons are also printed in
her console window at start, along with any plugin that failed to load (a
broken plugin is skipped; it never stops her from starting).

In Discord, `!subdomains example.com`, `!hosts example.com`, `!whois example.com` and
`!expand https://example.com/link` run these lookups directly, without the
language model. Aliases: `!subdomain`, `!hostmap`, `!rdap` and `!unshorten`. They appear in
`!help` and work for the owner in DMs and channels the bridge can read.

The network, file and contact tools also have direct Discord commands (no
language model call). Restart the Discord bridge after updating; `!help`
lists them:

| Command | Result |
| --- | --- |
| `!whois example.com` (alias `!rdap`) | Public registration record of one registered domain as plain text (RDAP, the lookup `whois_lookup` uses): the expiry date first with the days left (or that it already expired), then registrar, registration and last-changed dates, status, nameservers and any published contacts. A scheme, path, port or leading `www` is stripped; a subdomain is refused with the registered domain named; malformed names are refused without any lookup. Also works typed to Nova on her page. Contacts are usually redacted, some registries publish no expiry date or have no RDAP at all, and a missing record is not proof the domain is available |
| `!ipgeolocation 8.8.8.8` | Approximate network location of one literal public IPv4/IPv6 address as plain text: country, region, city, latitude/longitude, postal code, ISP/organization, ASN and timezone (ipwho.is). Private, loopback and malformed addresses are refused without any lookup. Also works typed to Nova on her page. It is where the network is, not a person; a VPN or proxy changes it |
| `!claude-usage` (aliases `!claudeusage`, `!limits`) | How much of your Claude subscription's limits is used and left, and when each resets, as plain text: the 5-hour limit, the weekly limit for all models, and the separate weekly limit for one model that Max plans have (shown under Anthropic's own name for it, `weekly Fable`). A limit Anthropic's answer leaves out is named as not counted or not listed, never guessed. The same source as Nova's `plan_usage` tool (Claude Code's sign-in on this PC; Anthropic is asked at most once a minute, and when it answers 429 or cannot be reached the last figures read are shown with their age and the reason); asking her "how much Claude usage do I have left?" gives the same numbers. DM only, no arguments. If the sign-in has expired it says to open Claude Code once |
| `!ip 8.8.8.8` (alias `!geoip`) | Approximate IP location, ISP and ASN; IPv6 works too. `!ip` without an address checks Nova's public IP, in DMs only |
| `!wifi` / `!wifi nearby` (alias `!wireless`) | Nova's Windows Wi-Fi interface / nearby network details; DM only |
| `!webcam` | Windows camera and driver inventory without recording; DM only |
| `!metadata https://example.com/photo.jpg`, or `!metadata` with an image attached (alias `!exif`) | Inspect a linked or attached original's metadata; DM only. A direct file link avoids Discord's metadata stripping (up to 25 MB, public addresses only; webpages are refused). Also accepts `!metadata C:\Photos\original.jpg` for local image/video/audio/document files, including paths with spaces |
| `!github https://github.com/OWNER/REPO` (alias `!ghemails`) | Public email candidates with evidence links, excluding GitHub no-reply addresses. Add `--no-commits` for profile/README contacts only |

These explicit commands run directly for the existing owner account, without
the conversational approval step. Commands that read PC details are rejected
in server/group channels before running. Public GitHub and explicit IP lookups
can run there. Results are split to fit Discord and cannot trigger mentions.
Metadata output is capped, and GitHub replies show up to 20 candidates with
up to three evidence links each; partial failures are reported.
Discord strips EXIF from uploads, so for real metadata put the direct file
link after the command (`!metadata URL`). For attached images, send the image
and `!metadata` together in one DM message.
The bridge inspects the downloaded original without resizing, then deletes its
temporary copy. It accepts up to four PNG/JPEG/WebP/GIF images, with the existing
8 MB per-image and 11 MB combined limits. Discord may already have stripped
EXIF/GPS; upload as a file to preserve it when possible. Filesystem timestamps
in these results describe the downloaded copy, not when the photo was taken.

**Sherlock in Nova and cmd.** Setup installs `sherlock-project==0.16.2` in its
own environment at `%LOCALAPPDATA%\waifu\sherlock-venv`, separate from Nova's
voice packages. For an existing installation, run
`powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-sherlock.ps1`
and restart Nova to load the plugin. Ask "use Sherlock to find the username
example on GitHub and Reddit" or omit the sites for a full search. Nova uses
the bundled site list and a 10-second timeout per request.

Lookups asked of Nova go into a queue. The tool returns at once, and a
background worker runs the queue one lookup at a time, each to completion:
talking to her, asking for something else, stopping her reply or asking for
more usernames does not interrupt a lookup, it only adds to the queue. Each
result is given to you as soon as that lookup is done. Asked on the PC, a card
shows it on her page and she tells you as soon as she is free; asked over
Discord (in writing or in a call), it is posted in your DM with the report
attached. "What is in the Sherlock queue?" lists what is running, waiting and
finished. The queue is kept in `data/sherlock/queue.json`: lookups that were
waiting, or finished but not yet told, survive a restart, and one that was cut
off by Nova closing runs again. A queued lookup is only stopped if it hangs for
ten minutes; the same username and sites are not queued twice. Other plugins
can wait on a lookup through the same queue with `await_sherlock(args, ctx)`.
The installer adds `%LOCALAPPDATA%\waifu\bin` to your user PATH. Open a new
cmd window and run `sherlock example`, `sherlock example --site GitHub`, or
`sherlock --help`. The CLI supports its normal flags; use `--txt` to save a
report in the current directory. Nova never passes the browser-opening flag.

In Discord, use `!sherlock USERNAME` or `!sherlock USERNAME GitHub,Reddit`.
The owner can use it in DMs or channels the bridge can read. It runs directly
without the language model, posts matching links and attaches the full text
report. A search can take up to three minutes and one runs at a time: a
`!sherlock` sent while another is running is queued, not refused, and each
result is posted where it was asked for as soon as it is done. Restart the
Discord bridge after updating to enable the command; `!help` lists it.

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

**After outside text, no actions in that turn.** Once a turn has read text
that someone else wrote (a web page, a search, an email, an MCP server, another
agent's report, or any result marked untrusted), the rest of that turn refuses
the tools that change things: PowerShell, writing files, opening files and
programs (links still open), computer control, starting or steering T3 agents,
publishing, saving memories and routines, and the game clients. Nothing waits
for a click: she tells you what she would do, and when you say "yes, do it" that
is a new turn you wrote, which runs normally. Screenshots do not count, so
looking at the screen and then clicking still works. The lists are in
`app/taint.py`; refusals are logged as `[taint]` lines.

Two cases are not held, so that you do not have to say everything twice (`"outside_leeway": false`
in `config.json` takes both away):

- **Text from your own apps does not hold the tools that belong with it.** A list of your T3
  threads, or your own notes and board, do not stop a message to a thread or a new thread; a board
  listing does not stop a board edit; the thread tracker's list does not stop tracking a thread
  from it; the season list does not stop adding a show. An agent's report (`t3_show`) is not one
  of these: a report can quote a page the agent read.
- **What you asked for in your own words that turn runs.** "Read this page and send it to T3 on
  Opus" starts the thread after the page was read. Only a short list can be asked for this way:
  starting or messaging a T3 thread, tracking a thread, a note or board card, a reminder, adding
  a show, restarting an app. Commands, files, computer control, memories, skills, schedules,
  publishing and answering an agent's request never can. What the thread is told is still
  written by her after reading that page, so read a page from a source you do not trust yourself
  before having her pass it on.

She can also read on inside a GitHub, GitLab or Codeberg repository you linked (its other files
and folders): the page's authors cannot see which of its pages are fetched.

**In later turns, actions ask while that text is still in the conversation.** As long as outside
text from an earlier turn has not been folded into the summary, a tool that changes things shows
an approval card with the reason "text from outside ... is still in this conversation", whatever
*Auto-approve actions* says. `"carry_outside_caution": false` in `config.json` turns this off:
those tools then follow auto-approve as usual. The refusal inside the turn that read the text
(above) stays either way.

**Files that are never read or written.** Whatever she is asked, her file
tools (`read_file`, `write_file`, `open`) refuse key and token files: `.key`,
`.env`, `.pem` and similar names and their backups (`x.env.bak`), `config.json`,
everything in `%LOCALAPPDATA%\waifu` except `images`, `screenshots`, the bridge
folder and log files, and the sign-in folders of SSH, AWS, Azure, Kubernetes,
Docker, the GitHub CLI, cloudflared, Discord and the browsers. `write_file` also
refuses places where a file would run later: the project (except `data/`, and
never `data/inbox`), `.git` folders, `.pth` and `sitecustomize.py` files,
`~/.claude`, `~/.t3`, PowerShell profiles and the Startup folders.

To change a level or switch tools off, add to `config.json` and restart:

```json
"tool_approval": { "check_email": "ask", "run_powershell": "always" },
"disabled_tools": ["read_clipboard", "media"]
```

`disabled_tools` takes tool names (built-in ones too) or a plugin's file name.
Deny rules, "Always allow" and the wait for an answer are under `"approvals"`: see [skills.md](skills.md#approval-rules).

`"sandbox"` names the file that tells her where programs she writes are run (`run_code`): see [sandbox.md](sandbox.md). Without it she runs none.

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

### OSINT lookups (`app/lookups`, `plugins/osint_lookups.py`)

Fourteen plain-text lookups that answer the same way in three places: as a `!`
command in Discord, typed as `!command` on her page (answered by the server,
no model call), and as one of her tools (one `query` argument). The list lives
in `app/lookups/__init__.py`; `tests/test_lookups_registry.py` fails if the
Rust and Node bridge tables drift from it. Everything is public-source and
read-only; answers that come from other people's data are marked as untrusted
in her tool results. Commands marked DM only refuse in shared channels and keep
their arguments out of `bridge.log`.

| Command (aliases) | Tool | Result |
| --- | --- | --- |
| `!oracle TEXT` (`!guided`) | `oracle_research` | Pulls every identifier out of pasted notes (emails, domains, URLs, IPs, phone numbers with +country code, BTC/ETH wallets, VINs, Discord and Steam IDs, @usernames), runs the lookups that fit each at the same time (whois, techstack, mstenant, infostealer, gravatar, urlsafety, ipgeolocation, ipreputation, wallet, vin, discorduser, steam, phone numbering data) and posts one brief with next steps. `--deep` adds holehe for emails. `save to INVESTIGATION_ID` keeps the brief as evidence. Up to 18 lookups, 6 at once; DM only |
| `!accounts EMAIL` (`!emailaccounts`, `!holehe`) | `email_account_check` | Which sites report an account for the email (holehe, about 117 sites, its own venv `%LOCALAPPDATA%\waifu\holehe-venv`). Password-recovery checks are skipped; partial recovery emails and phone numbers holehe can return are dropped. Many sites rate-limit it and a "registered" answer can be wrong; DM only |
| `!gravatar EMAIL` | `gravatar_profile` | Public Gravatar profile (sent as a SHA-256 hash, never the address): name, avatar, location, bio, links, verified accounts; DM only |
| `!infostealer EMAIL`, `DOMAIN` or `username NAME` (`!stealer`) | `infostealer_exposure` | Hudson Rock's free index: number of infected machines, dates, antivirus, malware family. Credential, login, cookie and IP fields are dropped before anything is shown; DM only |
| `!discorduser ID` (`!duser`, `!snowflake`) | `discord_user_lookup` | Account creation time from the ID itself; with `DISCORD_BOT_TOKEN` in `discord.env` also name, avatar, banner, badges and bot flag. The call account's token is never used |
| `!steam ID|NAME|URL` (`!steamid`) | `steam_profile` | Public Steam profile, level, creation date, games, bans. Optional `steam.key` (Steam Web API); without it the public profile XML |
| `!wallet ADDRESS` (`!crypto`, `!btc`, `!eth`) | `crypto_wallet_lookup` | Bitcoin (mempool.space, checksum checked) or Ethereum (Blockscout): balance, totals, transaction count, first and last activity, latest transactions. Keyless |
| `!vin VIN` | `vin_lookup` | NHTSA vPIC decode (make, model, year, engine, plant) and recalls for that make, model and year. Keyless |
| `!techstack DOMAIN|URL` (`!tech`, `!site`, `!fingerprint`) | `site_fingerprint` | One normal visit: TLS certificate, security headers present and missing, server and CDN hints, cookie names with flags (never values), technology hints, robots.txt and sitemap |
| `!mstenant DOMAIN` (`!tenant`, `!m365`) | `microsoft_tenant_lookup` | Microsoft 365 / Entra tenant ID, region, managed or federated sign-in, from Microsoft's public discovery endpoints |
| `!ipreputation ADDRESS` (`!iprep`, `!abuse`) | `ip_reputation` | SANS ISC DShield (threat feeds, blocklists, Tor exits, known research scanners; keyless), Shodan InternetDB, and AbuseIPDB with `abuseipdb.key`. "No reports" is not proof it is clean |
| `!urlsafety URL` (`!urlcheck`, `!phishing`) | `url_safety_check` | OpenPhish (cached an hour), URLhaus with `urlhaus.key` (a free abuse.ch Auth-Key; abuse.ch stopped keyless downloads in October 2026), Google Safe Browsing with `safebrowsing.key`. Never visits the URL |
| `!transcript URL [LANG]` (`!yt`, `!captions`) | `youtube_transcript` | Public captions of a YouTube video with a timestamp about every minute (youtube-transcript-api) |
| `!report [INVESTIGATION_ID]` (`!casereport`) | `case_report` | Lists investigations, or exports one as a self-contained HTML page and a PDF (headless Microsoft Edge) in `data\reports\`, served at `/reports/ID` and `/reports/ID.pdf` (behind GitHub sign-in on the web address); DM only |

`!maigret USER [Site,Site]` is a second engine for the Sherlock queue: the
same report format from maigret's top 1500 sites (of about 3000), in its own
venv `%LOCALAPPDATA%\waifu\maigret-venv`. It shares the one queue with
`!sherlock`, so only one heavy username search runs at a time. Her
`sherlock_search` tool takes `engine: "maigret"` too.

Optional keys are read the same way for every lookup: `NAME_API_KEY` in the
environment, `NAME_api_key` or `NAME_key_file` in `config.json`, or the file
`%LOCALAPPDATA%\waifu\NAME.key`. Names: `steam`, `gravatar`, `abuseipdb`,
`urlhaus`, `safebrowsing`. None is needed for a useful answer.

**For other AI clients (MCP).** With `"mcp_lookups": true` in `config.json`
her server offers these lookups (all but `report`) as an MCP server at
`POST /mcp/lookups`, Streamable HTTP. The first start writes a bearer token to
`%LOCALAPPDATA%\waifu\mcp-lookups.key`; every request needs
`Authorization: Bearer TOKEN`. Through the tunnel
(`https://<web_hostname>/mcp/lookups`) that path is the only one that takes the
token instead of the GitHub session, and it reaches nothing but the lookups:
no other tools, memory or files. At most 30 calls a minute. Results stream with
a keep-alive so slow lookups outlive Cloudflare's 100 second limit. Approval
prompts are skipped there, so treat the token like a password; delete the file
and restart her to make a new one. Example for Claude Code:
`claude mcp add --transport http nova-osint https://<web_hostname>/mcp/lookups --header "Authorization: Bearer TOKEN"`.

## Her brain (`provider` in `config.json`)

| Provider | What it means |
| --- | --- |
| `"claude"` (default) | Fast and reliable. Your messages, her memories about you and tool results are sent to Anthropic. Who pays is set by `backend`, below. |
| `"ollama"` | Fully offline using `ollama_model`. Nothing leaves the PC, but an 8 GB GPU only fits small models, which are slower and sloppier with tasks. |

Speech-to-text (Whisper) is local either way; her voice uses Fish Audio, with a local voice as the fallback (see Voice).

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
`OPENAI_API_KEY` / `OPENROUTER_API_KEY`, and for OpenAI an `openai.key` file
in that folder if there is one. Changing a role's URL discards the key saved for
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
| `"api"` | The Anthropic API, billed per token to `ANTHROPIC_API_KEY`, or to the key in the `.env` file that `anthropic_key_file` points at (the key is read from there, never copied). |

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

Two things keep her quick on this backend, both measured with
`tests\reply_timing.py` (Haiku 5.5 talking, Sonnet 5.5 on the tools):

- **The chat model opens every turn** (`claude_quick_start`, on by default).
  The tools model needs about 1.9 seconds to start an answer against 0.65, so
  a job it opened left five to eight seconds of silence. Opened by the chat
  model, the first tool is running after about a second and the answer comes
  1.5 to 2 seconds sooner, with the same tools chosen. The tools model still
  writes every call after the first, and the answer, and a picture you show
  her still goes to it from the start. Set `"claude_quick_start": false` to
  have the tools model open anything that reads like a job, as before.
- **The cached prompt is kept warm** (`claude_keep_warm_minutes`, 120 by
  default). Her instructions and tool list, about 40,000 tokens, are cached by
  the service for an hour after each model last used them; a model left alone
  longer reads them all again, which adds seconds to its next reply. While
  you have spoken to her in the last two hours, each model is asked for one
  word every fifty minutes, in a process of its own that shares the prompt
  and adds nothing to the conversation. It counts toward your plan like any
  two short messages; `0` switches it off.

If speed matters more to you than the stronger model, the largest gain left
is under the gear, in *Models*: with the same fast model on both roles, a job
that took three to four seconds answers in about two.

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
| `claude_quick_start` | With `"backend": "cli"`: `true` (the default) has the chat model open every turn and the tools model take over once a tool is called, which answers jobs 1.5 to 2 seconds sooner. `false` starts anything that reads like a job on the tools model |
| `quick_lead_in` | `true` (the default): when she starts a tool call on her first round of a reply without a word first, a short line ("One sec.", "Let me check.") is said at once, so the owner is not left in silence while the tool runs. Never for `remember`, a job, or a live desktop session in short-status mode |
| `claude_keep_warm_minutes` | With `"backend": "cli"`: for this long after you last spoke to her (120 by default), each model is asked for one word every fifty minutes so its cached prompt does not go cold. `0` is never |
| `ollama_model` | Any Ollama model with tool support (`ollama pull <model>` first) |
| `avatar_model` | Live2D model to show, a path under `web/` to any Cubism 3/4 `.model3.json` |
| `sleep_after_minutes` | Quiet minutes before she dozes off; `0` keeps her awake |
| `whisper_model` | `base.en` is faster, `small.en` is more accurate |
| `whisper_idle_minutes` | Minutes without speech before Whisper is unloaded to free its memory (about 260 MB for `small.en`). It reloads in about a second when the mic is switched on or you start talking. `0` keeps it loaded from startup |
| `whisper_device` | `auto` (the default) recognises speech on the graphics card when it can, which takes about a third of a second a sentence instead of a second and a half on the CPU. It needs an NVIDIA card and the libraries the Discord bridge installs (`%LOCALAPPDATA%\waifu\discord-bridge\cuda`), holds about a gigabyte of video memory while the mic is in use, and is unloaded with the rest after `whisper_idle_minutes`. Whenever it cannot start or fails, the CPU does the work as before. `cpu` never uses the card |
| `stt_timeout_seconds` | `20`: the longest one clip may spend being recognised before the page is told it failed ("Couldn't make out what you said"), instead of showing "working out what you said" until it ends. The speech model is always loaded from the copy on disk without asking huggingface.co first (that question hung for 20 s and more while DNS was failing); only a model never downloaded is fetched. Each clip logs one `[voice] heard ...` line with its length and where the time went (`fast` graphics card, `load`, `queue`, `cpu`) |

To wipe her memory, close her and delete `data/memory.db`.

## Voice

Claude writes her words; a voice only performs them. She speaks with
**Fish Audio** when it has a key, in any language (it reads Japanese, Chinese,
Korean, Russian and so on correctly in her own voice). Whenever Fish Audio
cannot speak a line, a **local voice** on this PC says it instead, so a
failure costs her usual voice for a while, not her speech. Speech text is
sent to Fish Audio; the local voice sends nothing anywhere.

**Fish Audio (main voice).** Paste an API key from
<https://fish.audio/app/api-keys> between the quotes of `"fish_api_key"` in
`config.json`, or better, put it in a file of its own and name that file in
`"fish_key_file"` (it wins over the inline key), or set the `FISH_API_KEY`
environment variable (which wins over both), then restart her. Settings in `config.json`:

| Key | What it does |
|---|---|
| `fish_voice_id` | Which voice she uses: the id at the end of a voice's address on fish.audio (`fish.audio/m/<id>`). Empty means Fish Audio's default voice. |
| `fish_model` | `s2.1-pro-free` costs nothing but is fair-use limited; `s2.1-pro` is the paid, faster-guaranteed one and needs API credit. |
| `fish_latency` | Optional: `balanced` (default), `low` or `normal`. |
| `fish_timeout_seconds` | Optional: how long to wait for Fish Audio before reporting a failure (default 6). |

Her audio is streamed, so she starts speaking while the rest of the line is
still being generated. Her mood is passed as a short cue (`FISH_CUE` at the
top of `app/voice.py`).

**Local voice (the fallback).** Kokoro, run on the CPU: free, no VRAM, no
network. It is used for a line when Fish Audio has no key, rejects it, has
no credit, errors or takes too long, and for every line in a language listed
in `local_voice_languages`. After a failure Fish Audio is skipped for a
cooldown (a minute; ten after a rejected key or an empty balance) and then
tried again. The page notes once why she switched voices.

The language of a line is worked out from its script, part by part, so a
line that switches language is read by the right voice for each part.
Kokoro has trained voices for English, Japanese, Chinese, Spanish, French,
Italian, Portuguese and Hindi. Korean, Russian, Arabic, Thai, Greek and
Hebrew are spoken by the English voice from that language's sounds: accented,
but not silence. Text in Latin letters is always read as English, so Spanish
or French only sounds right through Fish Audio. The local voice has no mood
cues and is not her Fish Audio voice.

| Key | What it does |
|---|---|
| `local_voice` | `true` (default). `false` switches the local voice off: a Fish Audio failure is then an error note and captions only. |
| `local_voice_languages` | Languages always spoken by the local voice instead of Fish Audio, for example `["ja"]`. Empty by default, because Fish Audio handles them. Codes: `en ja zh ko ru hi ar th el he`. |
| `local_voice_voices` | Optional: which Kokoro voice reads a language, for example `{"en": "af_bella", "ja": "jf_nezumi"}`. Defaults: `af_heart`, `jf_alpha`, `zf_xiaoyi`. |
| `local_voice_speed` | Optional: 1.0 is normal. |
| `local_voice_idle_minutes` | Minutes without use before the model is unloaded (default 10; `0` keeps it loaded). It loads in about a second. |

`setup.ps1` installs it: the packages `kokoro-onnx` and `misaki[ja,zh]` (which
reads Japanese and Chinese), and the model files `kokoro-v1.0.onnx` and
`voices-v1.0.bin` (about 340 MB) in `%LOCALAPPDATA%\waifu\models`.

**Logs.** Every voice failure and every switch to the local voice is written
to the server log as a `[voice]` line with the reason, for example
`[voice] TTS failure: Fish Audio has no API credit left; Fish Audio will be tried again in 600s`
and `[voice] fallback: local voice used (Japanese line, 31 characters, made in 1.1s) because: ...`.
If neither voice can speak, the line is logged as a failure, the page shows
the reason and she uses captions.

## Avatar

`avatar_model` in `config.json` is her body on the page and in Discord calls (restart
her after changing it). **Body** under the gear tries another on
that browser only.

Hiyori Momose, a Live2D sample model: brown twin-tails, red ribbons, a cream
cardigan and blue bow
([`model/hiyori/Hiyori.model3.json`](../web/model/hiyori/Hiyori.model3.json)).

The experimental fox model and editable artwork remain saved in
`web/model/nova-fox/` and `art/nova-fox/`. To use it again, set `avatar_model` to
`model/nova-fox/NovaFox.model3.json` in `config.json` and restart the companion.
[Experimental model credits](../web/model/nova-fox/CREDITS.txt)

Nova Neko (`web/model/nova-neko/`, source in `art/nova-neko/`) is a waist-up
girl with animal ears, redrawn upright in layers so that she moves like Hiyori:
`model/nova-neko/NovaNeko.model3.json`. Her model and artwork are kept on the
owner's PC and are not in the repository; without them that choice does not load.

Her body follows what is going on: she turns to watch you type, leans in while
listening, looks away while thinking, puts her head down and gets busy while a
task runs, tilts her head when she needs your OK, and bobs along with her own
voice. Each emotion has its own posture, and she adds gestures herself (nod,
shake, wave, cheer, shy, bounce, lean, wink, dance, yawn). She also laughs,
giggles, sighs and gasps out loud: her voice makes the sound and her body acts
it as it is heard, on the page and in Discord calls (`SOUNDS` in `app/voice.py`,
the moves in `web/avatar.js`). Leave her alone
for `sleep_after_minutes` and she yawns, nods off and falls asleep; move the
mouse, type or speak and she wakes up.

If her files do not arrive or the browser takes her graphics context away, the
page builds her again by itself (after 2, 5, 10, then every 30 seconds) and
writes the reason to Nova's log as a `[page] avatar ...` line. The page looks
at her once a second, so a context lost while she was still loading is caught
too, a library that did not arrive is fetched again, and a moment with no
graphics context at all is not remembered as "this browser cannot draw her".

She is also lighter on the graphics card when it struggles. She is never drawn
at more than about 60 frames a second. Each time the card takes her context
away or has none to give, she comes back one level lighter: 30 frames a second
and a smaller drawing surface first, then 20 frames a second, no edge smoothing
and half-size textures. Frames that keep arriving late for 15 seconds take the
first step too. After 10 calm minutes she goes back up a level (the wait
doubles, up to an hour, when trouble returns right after), and the log gets a
`[page] avatar drawn at load level N (...)` line at every change.

You can touch her with the mouse, and the cursor shows where:

- **Head pats** work on her hair. Rub back and forth, drag, or
  click to pat. She closes her eyes, blushes, and leans into your hand.
- Click her **nose** to boop her. A poke to either **cheek** closes that eye
  and nudges her aside. Click a loose lock by her cheek to tug it.
- Click her **body** to poke her. Four pokes in a row and she sulks and ignores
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
- `app/voice.py` — Whisper (speech-to-text), the Fish Audio voice and when the local one takes over
- `app/local_voice.py` — the local Kokoro voice and working out a line's language
- `web/app.js` — chat, voice and mic; `web/avatar.js` — her body language
- `web/assets/backgrounds/` — the scenes behind her
- `web/model/` — the Live2D model; `web/vendor/` — the Live2D runtime
- `%LOCALAPPDATA%\waifu` — Python environment, the local voice model and saved keys

## Optional desktop helpers

Some plugins talk to companion desktop apps that live outside this repository
(Market Wall, Stream Wall, Messenger Dock, a screen translator). Each one is
read-only and simply reports that the helper is not running when it is absent.

Screen Translate: `plugins/screen_translate.py` checks the desktop-tools
translator helper on startup and every 30 seconds while Nova runs; the
helper's mutex prevents duplicate copies. Set `keepRunning` to `false` on the
`screen-translate` entry in that folder's `desktop-tools.json` to opt out of
automatic restarts. `desktop_tools_dir` and `desktop_tools_python` in
`config.json` set the helper folder and Python interpreter.
