# SPEC: Discord polls (a decision by reaction)

When a coding agent in T3 Code (or Nova) needs a decision while the owner is away from the desk, it
leaves a poll for the Discord bridge. The bridge posts it in the owner's DM with one number reaction
per option. The owner taps a number; the bridge sends that choice to the waiting T3 Code thread as a
message, with the question and context repeated, so the agent does not have to ask again.

## Parts
- `app/discord_polls.py` (stdlib only): `ask()` writes the request file; also a command line,
  `python -m app.discord_polls --question ... --option ... --option ... --default 2`. The thread
  defaults to `T3CODE_THREAD_ID`, so an agent in a T3 Code thread need not name itself.
- `discord/src/polls.rs`: everything that decides (reading a request, the poll's text, whose reaction
  counts, first choice wins, the time limit, the message for the thread, the log). No network.
- `discord/src/bridge.rs` and `discord.rs`: the thin part that posts, adds the reactions, hears
  `MESSAGE_REACTION_ADD` and runs `t3 thread send`.

## Files (all under `data/discord/polls/`, never in the repo)
- `poll-<number>.json`: the request, then the poll's state. The requester writes `id`, `question`,
  `context`, `options` (2 to 9), `default` (1-based), `thread`, `minutes`. The bridge adds `message`,
  `channel`, `posted`, `buttons`, and later `chosen`, `how` (`reaction` or `timeout`), `decided`.
  The file is the only state, so a bridge restart loses nothing. It is deleted once the choice is
  delivered.
- `log.jsonl`: one line per event (`asked`, `chosen`, `timeout`, `delivered`, `undelivered`,
  `refused`), newest 500 kept.
- `failed/`: requests that can never be posted (broken, too few options, a thread id that is not one).

## Rules
- Posted only in the owner's own DM (`owner_channel`), pinging nobody, no link previews.
- The poll's text is plain: emoji in the question, context or options are stripped. The only emoji are
  the reactions, and those are the plain keycap numbers 1 to 9.
- A reaction counts only when its `user_id` is exactly `DISCORD_OWNER_ID`, it is on the poll's own
  message in the poll's own channel, it is a keycap number within the options, and the poll has no
  choice yet. The bridge's own reactions, other bots and everyone else are ignored.
- One choice per poll: the first valid reaction wins; later ones, and removed reactions, change nothing.
- No reaction within `minutes` of the poll being posted (default `DISCORD_POLL_MINUTES`, else 30;
  1 to 1440): the default option is chosen, and the DM says so.
- The choice goes to the thread with `t3 thread send <id> -` (the same command Nova uses). If T3 Code
  cannot be reached the DM says so once, and the bridge tries again at every look for 24 hours, then
  gives up and says that too. A poll with no thread is only logged.
- `DISCORD_POLLS=0` switches the whole feature off.

## Discord side
- The bot signs in with one more intent, DIRECT_MESSAGE_REACTIONS (not a privileged one, nothing to
  switch on in the Developer Portal). No permission changes.

## Tests
- `cargo test polls` in `discord/`: fake `MESSAGE_REACTION_ADD` events against a throwaway folder.
- `python -m unittest tests.test_discord_polls`: the request file.
- `nova-bridge --polltest <folder> <owner id> <bridge id>`: a dry run over a copy of a polls folder.
  It prints each poll as it would be posted, then takes each line on stdin as one
  `MESSAGE_REACTION_ADD` event and prints what the thread would be sent. Nothing signs in to Discord
  and no thread is told.

## Deploying
- `discord/build.bat` builds the bridge; the running one must be stopped for its last step (the
  copy), so keep a `nova-bridge.before-polls.exe` first. Nova herself needs no restart.
- The Node fallback (`bridge.mjs`, used only where the Rust bridge is not built) has no polls: a T3 request's
  poll that nobody posted within 90 seconds goes out as a post to reply to. A poll an agent queued itself waits.

## Polls for what a thread waits on in T3 Code (added 2026-12-14)
An approval card or a question card in T3 Code is asked as a poll too, without the agent doing
anything: `app/t3_polls.py`, run by a loop in `plugins/t3_actions.py`.
- Every 30 s (only while a thread waits, or a poll is open) Nova compares `t3_live.waiting()` with
  what she asked already (`data/t3_polls.json`, by request ref). A request not asked yet gets its
  polls, so one that waited before she started is covered and none is asked twice. A request that
  is gone (answered in T3 Code, or its thread moved on) has its open polls withdrawn.
- An approval is one poll of the choices offered. A question is one poll; several questions are one
  poll each, and the request is answered when the last has its choice. Where several choices are
  allowed (`multi`), numbers are ticked (taking a reaction away unticks) and the check mark sends.
- Such a request file carries `ref` (the request's ref), `key` (which question) and `default: 0`:
  no default and no time limit, nothing is ever answered for the owner. The bridge leaves the
  choice in `answers/answer-<number>.json` instead of messaging the thread; Nova passes it to
  `t3_live.respond()` with the ref (the path `t3_answer` takes), so a choice cannot land on a newer
  request, and says in the DM how it went (**Answered** / **Not answered**).
- Withdrawing: Nova leaves `poll-<number>.withdrawn` beside the request; the bridge deletes the post
  and clears both.
- No poll: a question with no choices, with more than 9, or a request where any one question is
  like that. It goes out as a post to reply to, choices numbered (the agent watcher's "Needs you"
  post, or this module's own when that one was not sent); the reply reaches Nova, and `t3_answer`
  takes a choice's number. Requests only the user can answer in T3 Code get neither.
- `"discord_request_polls"` in config.json: `"always"` (default), `"away"`, or `false`.
- Deploy the bridge before Nova: an older bridge refuses these request files. If that happens
  anyway, Nova sees the poll in `failed/` and asks by a post instead.
- Tests: `python -m unittest tests.test_t3_polls`; `cargo test polls`; `--polltest` also takes
  `"removed": true` events and prints the answer left for Nova.

## Not in this change
- A Nova tool for asking a poll herself (the tool-catalog budget is nearly used up).
