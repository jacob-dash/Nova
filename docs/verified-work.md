# Work that proves itself

Nova's teams of coding agents (`docs/bot-teams.md`) now work the way the
100x-engineer-skill describes, rebuilt in Nova's own code (nothing from that
repo is installed or run). Five pieces:

1. **Spec first** (`app/workspec.py`). Before a team starts, the request becomes a
   spec: the goal, the rules ("X, not Y"), the riskiest part (tried first), the one
   thing that must not break, and every ask with how it is checked and what proves
   it (`test`, `ui`, `review` or `manual`). `t3_team_start` takes it as `spec_json`;
   without one Nova drafts it with her chat model (`qa` action `spec` does the same
   for a single `t3_start`), and `"none"` skips it for a trivial job. Every job's
   prompt opens with the spec and tells the agent how to report proof:

   ```
   EVIDENCE a2: pytest tests/test_csv.py -> 4 passed
   FAILS FIRST mnb: dropped the last row -> 1 failed
   DECISION: kept UTF-8 without a BOM because the rules say so
   ```

2. **A second model reviews, in rounds** (`app/bot_teams.py`). With `review: true`,
   each reviewer job runs on a model from another provider than the builders'
   (`bot_team_reviewer`: `"auto"` by default = the newest model of the first other
   provider switched on in T3 Code, `"same"` for the project default, or a model's
   name such as `"opus 5.5"`). The reviewer numbers its findings
   (`F1 [Important] file:line: ...`) and answers every spec ask (`ASK a1: met ...`).
   A job sent back answers each finding: `F1: fixed`, `F2: disagree (why)`,
   `F3: defer (why)`. The next reviewer gets the earlier review and those answers
   and rules on each (`resolved`, `still open`, `accept`). Rounds:
   `bot_team_review_rounds` (default 2, at most 5); after that the job stops in
   `failed_review` for the owner, as before.

3. **Screens at many sizes** (`app/ui_check.py`, `qa` action `ui`). One page of an
   app on this PC, at 12 sizes from a 320 px phone to a 2560 px screen, in a headless
   Chromium: sideways scrolling, a phone browser zooming out, text spilling or cut
   off, elements off the screen, targets under 24 px (and under 44 px on touch
   screens), text under 12 px, broken and blurry pictures, blank pages, a missing
   viewport tag, console errors and failed requests. A picture per size. Only
   loopback pages and local files open, and any request to outside the PC is
   refused and counted. Agents run it themselves for `ui` asks:
   `python -m app.ui_check http://127.0.0.1:5173/ --team <id> --ask a1`
   (Nova's venv, in Nova's folder; the exact line is in their prompt).

4. **Evidence folder and finish** (`app/evidence.py`, `qa` actions `finish` and
   `waive`). Each team writes `data/evidence/<team>/` as it goes: the spec, every
   agent report word for word, every check output, screen checks, findings and the
   answers to them, and a decision log (the scheduler's retries and send-backs,
   the reviewer model it picked, the agents' DECISION lines, the owner's accepts
   and waivers). `finish` refuses, and writes nothing, while a job is unfinished,
   an ask has no proof, a Critical or Important finding is open, or a ledger row
   in the project does not hold. When nothing is missing it writes `REPORT.md`,
   `DECISIONS.md` and `finish.json` from those files only. Proof per ask: the
   agent's EVIDENCE line plus something independent of it (a project check Nova
   ran, the reviewer's "met", or a clean screen check for `ui`); `manual` asks and
   anything else can be closed by the owner with a waiver and a reason, which the
   report lists under "Look first" together with the weak points (no second
   model, no project checks, no review, no ledger).

5. **Verification ledger** (`app/ledger.py`, `qa` action `ledger`). `verify/ledger.tsv`
   in a repo: one promise per row, the command that checks it and a hash of the
   files it covers. Change a covered file and the row is stale until someone runs
   it and syncs it with a note on what they read. Nova's own ledger is in this repo.

   ```
   python -m app.ledger status              exit 1 when a row does not hold
   python -m app.ledger run [id ...]        runs the command column (read it first)
   python -m app.ledger sync <id> --note "what changed and why it is still right"
   python -m app.ledger add <id> <kind> "<property>" "<covers>" "<command>"
   ```

   `run` executes whatever the ledger's command column says, so it refuses while
   `verify/ledger.tsv` has uncommitted changes unless `--yes`. Nova never runs
   ledger commands herself; her finish step only reads the status.

## Settings (config.json)

| key | default | what |
|---|---|---|
| `bot_team_reviewer` | `"auto"` | reviewer model: `auto`, `same`, or a model's name |
| `bot_team_review_rounds` | `2` | times a reviewer may send a job back (1 to 5) |

## Limits worth knowing

- Agents run with full access to the PC, so they could write into the evidence
  folder. The report names the file behind every piece of proof and which ones
  were Nova's own runs (checks, screen checks); treat agent lines as claims.
- "A second model" depends on T3 Code having another provider switched on. When it
  has none, the review runs on the project default and the report says so.
- The screen check finds layout and loading problems, not whether the design is
  good. It checks one page as it loads; flows behind clicks need their own URLs.
