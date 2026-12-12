# Report: 100x-engineer-skill ideas in Nova (2026-12-12)

Source read: github.com/DeadInternetStudios/100x-engineer-skill at commit
43be298972a2eb015afd6383a68b1c179d36636b, cloned into a throwaway scratch folder
and read only. Nothing from it was installed, run or copied. Every piece below is
Nova's own code, written against `app/bot_teams.py` and its tests. How to use it:
`docs/verified-work.md`.

## Added

| idea | where | what it does |
|---|---|---|
| Spec first | `app/workspec.py`, `t3_team_start` `spec_json`, `qa` action `spec` | goal, rules, riskiest part, must-not-break, asks with check and proof kind; drafted by the chat model when not given; opens every job prompt; tells agents to report `EVIDENCE`, `FAILS FIRST`, `DECISION` lines |
| Second-model review in rounds | `app/bot_teams.py` (`reviewer_model`, `review_rounds`, `BACK_TO_BUILDER`, `NEXT_ROUND`, `SAME_MODEL`) | reviewer on another provider's model (`bot_team_reviewer`, default auto), numbered findings, `ASK <id>: met/not met`, builder answers each finding fixed/disagree/defer, next round rules on the answers; up to `bot_team_review_rounds` (default 2, was a fixed 1) |
| Screens at many sizes | `app/ui_check.py`, `qa` action `ui`, CLI for agents | 12 sizes, 320 to 2560 px; sideways scroll, zoomed-out phone page, spilled or cut text, off-screen elements, targets < 24 px (< 44 px touch), text < 12 px, broken/blurry pictures, blank page, missing viewport tag, console errors, failed requests; picture per size; loopback and local files only, outside requests refused |
| Evidence folder + finish | `app/evidence.py`, `qa` actions `finish`, `waive` | `data/evidence/<team>/` filled as work happens; finish refuses (writes nothing) while a job is unfinished, an ask lacks proof, a serious finding is open or a ledger row does not hold; REPORT.md and DECISIONS.md generated only from the folder's files |
| Verification ledger | `app/ledger.py`, `verify/ledger.tsv`, `verify/history.tsv`, `qa` action `ledger` | rows hash the files they cover (SHA-256, CRLF-normalised); stale on change, broken on failure, only a passing run plus `sync --note` makes a row hold; Nova's own ledger has 6 rows for this work |

Also taken from the rest of the repo, because they fit:

- **Must not break, shown failing first.** The spec's `must_not_break` becomes ask
  `mnb`; finish needs a `FAILS FIRST mnb:` line (the test seen failing on a planted bug).
- **Decision log while nobody is asked.** Scheduler retries and send-backs, the
  reviewer model it picked, agents' `DECISION:` lines, the owner's accepts and waivers.
- **Look first.** The report opens with weak points: no second model, no project
  checks, no review, no ledger, screen warnings, waivers.
- **Waivers with reasons** (at least 15 characters), logged and shown in the report.
- **Stranger's seat review** when no second model exists (from its solo mode).
- **Ledger safety the original lacks:** `run` refuses while `verify/ledger.tsv` has
  uncommitted changes (the command column is shell code anyone who commits can
  write), and Nova never runs ledger commands herself.

Tools are on demand only, folded into one family `qa` (spec, ui, finish, waive,
ledger), so the always-offered catalog stays within its 40,000-character budget
(it sits at 39,997; other uncommitted work in the tree had used most of the margin).
Taint: `ui_check`, `team_finish`, `verify_ledger` count as outside text;
`team_waive` counts as acting and always asks.

## Skipped, and why

- **Preview deploys by default** (`deploy.preview: auto`): publishes without asking. Not wanted here.
- **Unattended "ask nothing" children, scheduled watchdog wake-ups, the morning
  gallery server with a Run button:** Nova already has her own scheduler, holds and
  agent watcher; the gallery's Run API is the riskiest part of that repo (see below).
- **HMAC seals on tool output:** agents here run with full access to the PC and
  could read a per-machine key, so a seal would add little. The report instead
  names the file behind every piece of proof and which were Nova's own runs.
- **Full mutation engine** (`100x verify mutate`): large; the `FAILS FIRST` rule and
  the planted-bug run below cover the same need at Nova's scale.
- **Property-checker models, fill clock, polish passes with loop judges, bake-off
  evals, multi-harness installer, Cursor SDK helper** (pulls in a Statsig
  telemetry client): out of scope for Nova's team scheduler or unwanted.
- **Spend caps:** Nova already holds launches on plan usage (`bot_team_quota_hold_percent`).

## Things in the 100x repo to know about (security read)

No malware, exfiltration, hidden payloads, eval of fetched code, postinstall
scripts, secret reads or prompt-injection text was found. Risky by design:

1. `deploy.preview` defaults to `auto` (`lib/config.defaults.json`, `skills/100x/references/ship.md`).
2. Watchdog on by default: tells the agent to create a scheduled task that wakes it every 20 minutes (`lib/watchdog.mjs`).
3. Night children are told "Ask nothing. Decide, log the decision and keep going" (`lib/night.mjs`), limits by prompt only.
4. `review.command` runs a judge with approvals off and full permissions (documented in its SECURITY.md).
5. `100x verify run` and `verify mutate` run the ledger's command column with `shell: true`; a hostile repo's ledger is an arbitrary-command file (`lib/verify.mjs`, `lib/mutate.mjs`).
6. Morning gallery (`lib/morning-server.mjs`): HTML from a run folder is served on the same origin as the Run API, so a malicious page there could start other registered runs' commands (low severity).
7. Vendored companion `unslop-text` has no upstream repo to verify against (`companions.json`).
8. `100x helper setup` installs `@cursor/sdk`, which brings the Statsig analytics client (`lib/pins.mjs`).

Looked fine: the installer writes only its own folder and skill links (no
settings, hooks or permissions), pinned SHA-512 dependencies with `--ignore-scripts`,
actions pinned by SHA in CI, untrusted text fenced in prompts.

## How each piece was checked

- `tests/test_verified_work.py`, 17 tests, run alone: spec validation and parsing;
  a full spec team through the scheduler with T3 mocked (builder, reviewer on
  `codex`, send-back, round 2 with the builder's answers, checks run for real,
  finish refusing then writing the report); refusals and waivers; teams without a
  spec; ledger life cycle, CRLF/LF, staleness, broken rows, path escapes, the
  uncommitted-ledger refusal; `ui_check` in a real headless Chromium on fixture
  pages, from a file and from a loopback HTTP server (outside font refused, 404 seen).
- Existing suites still pass: `test_bot_teams`, `test_team_features` (one test
  updated for the new default of 2 review rounds; two now pass `spec_json: "none"`),
  `test_taint`, `test_tool_catalog`, `test_skills`, `test_agent_skills`, `test_t3_*`
  (`tests/run_all.py --no-rust team taint tool_catalog verified agent_skills skills t3`: 13 of 13).
- Planted bugs, one at a time, file restored after each; all five were caught:
  ledger staleness check removed; FAILS FIRST requirement removed; screen width
  read from `innerWidth`; reviewer model not passed to T3; open-finding check
  limited to Minor.
- `ruff check` clean on every new or changed file.
- `python -m app.ledger status`: 6 of 6 rows hold. Editing `app/bot_teams.py` after
  syncing turned `review-second-model` stale, as designed; it was run and synced again.
- A live read-only screen check of Nova's own status page (5 sizes): 0 broken,
  187 "text under 12 px" notes. Reported only, not changed.

## Not done

- Nothing was committed: the branch also holds another session's uncommitted work.
- Nova was not restarted, so the `qa` tools and the new team behaviour load at her
  next restart.
- `config.example.json` and `docs/bot-teams.md` have another session's uncommitted
  edits and were left alone; the two new settings are documented in
  `docs/verified-work.md`.
