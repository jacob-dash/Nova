# Nova: notes for agents

Nova is the owner's desktop AI companion (FastAPI server in `app/`, pages in `web/`, tools in
`plugins/`, Discord bridge in `discord/`). She also runs the App Monitor (`app/dashboard.py`), phone
alerts (`app/phone_alerts.py`, `app/trends.py`), auto-repair (`app/repair.py`) and the status page.
Her data is in PostgreSQL behind a RAM working set (`app/db.py`). Machine specifics (ports, paths,
tasks, other services) are in the owner's private notes (SPHERE.md), not here.

## Tests
- Python is Nova's venv (see SPHERE.md for where it is); run from the repo root.
- One module per process: `python -m unittest tests.test_<name>`. Several modules import the same
  plugin twice when loaded together.
- Tests never use the live PostgreSQL. `tests/__init__.py` gives every run a throwaway schema (`NOVA_PG_SCHEMA`) on the
  server `SPHERE_TEST_PG_URL` names, and an empty site registry; a live-looking address is refused, and without one the
  stores live in RAM and the database tests are skipped. `python tests/pg_server.py tests.test_db` starts a server for
  the modules you name, `tests/run_all.py` for the whole run (`app/throwaway_pg.py` has the rules). Always import tests through the `tests` package. Never import `app.db`
  against the live data folder outside Nova (a probe once imported into the live database while she ran).
- Do not run `tests/test_hytale_nova.py` (it reaches the live game proxy) or `tests/run_all.py`
  without a filter (it includes that module).
- `.githooks/pre-push` runs a fast safe subset; `SPHERE_CHECKS=off` skips it.
- Memory search (`app/memory_search.py`): measure a change with `python -m evals.memory_search <folder>` on the private
  question set (where it is: the owner's notes). The questions and conversations never go into the repo; tests use made-up ones.
- Write new tests in their own module where you can; do not need the live services or network.

## Tools
- The tool-catalog budget test (`tests/test_tool_catalog.py`) caps the tools offered every turn and
  the characters of their specs and guides. Fold a new tool into an existing family
  (`app/tool_families.py`) or trim text before adding another.
- Every tool must be sorted in `app/taint.py` on both questions: does it bring outside text in
  (SOURCES / SOURCE_WHEN / PATH_SOURCES / OWN_RESULTS) and does it change things (ACTING /
  ACTING_WHEN / HARMLESS). `tests.test_taint` fails on an unsorted tool, and at run time an unsorted
  tool counts as both.
- After adding or moving a tool, run `python -m app.evaluate --cli` (fixtures only).
- `python -m app.evaluate --guarded` plays conversations with injected instructions through her real loop, taint guard
  and approvals (`evals/guarded.json`; `--role chat` with her real model). Set `NOVA_PG_SCHEMA=nova_test_eval_<n>` first
  (without `SPHERE_TEST_PG_URL` her stores are then in RAM only).

## Running Nova
- Do not restart her unless the task needs it. Restart with NewsMap's `scripts/stop-nova.ps1`;
  NewsMap starts her again within about 15 s. A restart also takes down nova.spherein.space and
  status.spherein.space, so batch restarts.
- Batch `config.json` edits into one restart. Check the file still parses and its Windows paths kept
  their backslashes before restarting. `config.example.json` documents the keys.
- Anything that walks every process (psutil) runs in a child process, never a thread: it holds the GIL.

## Messages and style
- No emojis in anything she sends (Discord DMs, alerts, follow-ups, commit messages). Plain text,
  bold labels are fine.
- Alerts name services and states only: no ports, paths, processes or log lines.
- No personal data in the repo: no real names, emails, machine paths, tokens or secret locations.
  A privacy guard checks every commit and push; fix the content rather than bypassing it.

## Her behaviour rules
- Her live instructions are built in one place: `system_prompt` in `app/server.py` (plus each tool's
  `guide`). A rule written only in `docs/` does not reach her.
- Act first: she does read-only work (search, reading pages, `t3_show`, status, logs, files) at once
  and reports it, and asks first only before deleting, buying, sending, restarting, deploying,
  changing settings, or when a request is unclear. Do not add guides or prompt text that tell her to
  offer or ask permission for a read (`tests.test_act_first`, the `act_first_*` eval cases).

## Bugs and regressions
- Before fixing a bug, write a test that fails because of it, then fix it and watch the test pass. Keep the test.
- For a production incident, reproduce it locally from the live state (a copy of the data, never the live store) before changing code, and call it fixed only when that same reproduction is clean.
