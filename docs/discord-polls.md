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
- The Node fallback (`bridge.mjs`, used only where the Rust bridge is not built) has no polls.

## Not in this change
- A Nova tool for asking a poll herself (the tool-catalog budget is nearly used up).
- Polls for T3 Code's own approval and question cards (`app/t3_live.py` answers those).
