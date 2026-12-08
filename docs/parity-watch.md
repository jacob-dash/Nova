# Parity watcher: Meridian and Zenith

Meridian (Hytale) and Zenith (Minecraft) do the same kinds of things for two
games: a proxy with modules, a world map, pathfinding, a Discord relay, Nova
control and a panel. When one of them gets something new, the other often
wants it too. Nova watches both repositories, has Opus judge what is worth
bringing across, asks you, and hands a yes to T3 Code.

Code: `app/parity_watch.py` (looking, the question, the T3 request) and
`plugins/parity_watch.py` (the background loop, her asking, the tools).
State: `data/parity_watch.json`.

## How it goes

1. **Looking, free.** Every 5 minutes, `git fetch` and `git log` on
   `Desktop\Hytale-V\meridian` and `Desktop\Zenith`: HEAD, its upstream branch
   and `origin/HEAD`. No model is called. The first look only notes where each
   repo is; nothing old is brought up.
2. **Batching.** New commits wait until that side has had no new commits for
   15 minutes, so a burst of work is one question, not ten.
3. **Filtering, free.** Merges, commits touching only docs, lock files or
   ignored folders (Zenith's `scratch/` and `testenv/`), and commits that are
   ports themselves (a `Parity-Port:` line in the message) never reach the
   model.
4. **One Opus question.** Commit subjects, short bodies and the changed files
   with their line counts, plus the other side's last 30 subjects so Opus can
   see what is already there. No diffs. It runs in a throwaway Claude CLI
   process on the subscription with its tools off, on effort low: a few
   thousand tokens and about 10 seconds. At most 6 automatic questions a day.
   Opus answers with up to 3 suggestions; low-confidence ones are dropped.
5. **Nova asks you** about each suggestion, briefly, when you are at the desk
   (held while you are away or in quiet company, like agent news).
6. **Yes:** `parity_port` starts a T3 Code thread in the other project
   (Hytale-V or Zenith) that names the commits to read, asks for the idea
   built the way that project already does things, tests run, a commit ending
   in `Parity-Port: <side>@<sha>`, and no push. Agent news then tells you when
   it finishes. **No:** the suggestion is dismissed. **No answer:** it stays
   listed.

The `Parity-Port:` line is what stops ping-pong: a port into Zenith is never
suggested back to Meridian. Add the line yourself when you port something by
hand.

## Saying it

| You say | Nova does |
|---|---|
| "Yes, port the schematic printer" | `parity_port` with that suggestion's id |
| "Do it, but skip the UI part, on opus" | `parity_port` with your notes and model |
| "Not that one" | `parity_watch` dismiss |
| "Anything to bring across?" | `parity_watch` status |
| "Check Meridian and Zenith now" | `parity_watch` check: one Opus call now, no waiting |
| "Pause the parity watcher" | `parity_watch` pause (resume brings it back) |

`parity_port` uses the `ask` approval level like `t3_start`: it starts an
agent with full access to this PC, so it is approved unless auto-approve is on.

## Settings

All optional, under `"parity_watch"` in `config.json` (`false` switches it off):

| Key | Default | What |
|---|---|---|
| `enabled` | `true` | Off with `false` |
| `poll_seconds` | 300 | How often git is read (never under 60) |
| `settle_minutes` | 15 | Quiet time before new commits are asked about |
| `max_checks_per_day` | 6 | Automatic Opus questions per 24 hours (a check you ask for always runs) |
| `model` | `claude-opus-5-5` | The judging model |
| `effort` | `low` | Its effort |
| `fetch` | `true` | `false` reads only local commits |
| `sides` | Meridian and Zenith | Per side: `label`, `repos`, `project` (the T3 Code project), `about`, `ignore` (path prefixes). A side given here replaces its defaults key by key |
