# Nova's T3 Code teams

Restart Nova to load the `bot_teams` plugin. No new package or T3 sign-in is
needed: it uses the same installed CLI as `t3_start`. Existing single-thread
handoffs and agent announcements continue to work.

Tell Nova what you want built, in which project, and any constraints. For example:

> Use a team in NewsMap: split the API and UI work, then review, integrate and
> test everything. Preserve my existing edits.

Nova chooses a small set of explicit assignments when splitting is useful.
`t3_team_start` receives the original request and a JSON plan. Every job has an
id, message, optional project override, mode and dependency ids. Plans are
validated before any job starts. There are at most 12 jobs, with no cycles or
unknown dependencies. The plan follows Nova's existing action approval settings.
Approval covers the plan's later queued launches; it does not bypass T3's own
approval prompts. Individual agents are instructed not to spawn further teams.

```json
[
  {"id":"api","mode":"worktree","base":"HEAD","message":"Implement the requested API; test it and commit your changes."},
  {"id":"ui","mode":"worktree","base":"HEAD","message":"Implement the requested UI against the agreed API contract; test and commit."},
  {"id":"integrate","mode":"shared","depends_on":["api","ui"],"message":"Review both branches, integrate their commits while preserving existing changes, resolve conflicts, and run the full relevant tests. Report remaining issues."}
]
```

Modes:

- `worktree`: T3 creates a new Git worktree from `base` (default `HEAD`) on a
  unique `nova/<team>/<job>` branch. Parallel coding jobs do not share files.
  The project must be a Git repository with a valid base commit. Uncommitted
  project changes are not copied. Nova passes branch names and agent reports
  downstream. Worktree teams require a final `shared` job depending on every
  other job directly or transitively. That agent reviews and integrates changes;
  Nova's scheduler never merges branches itself.
- `shared`: edits the existing project folder. These jobs wait for other team
  jobs accessing that folder outside worktrees. Existing user changes remain
  the agent's responsibility to preserve.
- `read_only`: asks an agent to inspect and report without modifications.
  This is a prompt instruction, not an enforced T3 permission sandbox.

The scheduler runs every ten seconds and starts eligible jobs up to each team's
`max_parallel` (default 3, allowed 1–4). `bot_team_max_parallel` in `config.json`
caps all team jobs together, default 3 and clamped to 1–4. Running, waiting and
uncertain jobs occupy slots. The cap and folder coordination apply to jobs
managed by this plugin; unrelated manually started or single-handoff T3 threads
remain outside it. Independent worktrees begin at their specified Git refs;
dependencies supply reports, not automatic merges of upstream branches.

`t3_team_status` lists recent teams or shows one team's thread ids, states,
dependency blockers, reports and errors. Use `t3_show` for more of an individual
agent's output and `t3_send` for follow-up instructions. Nova's existing agent
watcher reports individual completions, failures and questions. Local teams also
offer a completion announcement after all planned jobs finish. Discord-created
teams persist and run, but use status requests to check their combined results;
this plugin does not send unsolicited Discord messages.

`t3_team_manage` supports:

- `pause` / `resume`: stop or allow queued launches. Running agents keep going
  and their statuses are still tracked. Use T3 itself to interrupt an active agent.
- `retry`, with `job_id`: explicitly queue a fresh attempt after confirmed
  failure/interruption/cancellation. Previous thread/branch/report references are
  retained. Worktree retries use a new branch from the original base.
- `attach`, with `job_id` and `thread_id`: reconcile an uncertain launch after
  checking T3's thread list for the correct existing thread. A timeout or restart
  during launch may mean T3 already accepted it; Nova never auto-repeats that job.
  If no thread exists, investigate the launch failure in T3 and start a corrected
  plan rather than blindly repeating an uncertain launch.

Teams live in `data/bot_teams.db`. Known running threads are rechecked after a
restart, and queued dependencies continue. A failed status read holds the job
and its slot; it never counts as completion. Only T3's explicit `completed`
status unlocks dependents. Agent completion and reported tests are not independent
verification of correctness. Failed predecessors block downstream integration
until explicitly retried and completed. Worktrees and branches are retained for
inspection; the plugin does not delete them or archive any thread.

Disable `bot_teams` in `disabled_tools` to unload the tools and scheduler, or
disable `t3_team_start` to prevent queued launches. Existing T3 agents continue.

## Running work while you are away

These are all off until you turn them on in `config.json`, then restart Nova.

### Start later (`start_at`)

Say "do it tonight" or "start at 06:00" and Nova passes `start_at` to
`t3_team_start`: `now` (default), `tonight` (the next `bot_team_night_start`,
default `01:00`), `HH:MM` (its next occurrence) or an ISO date and time within
14 days. The team shows as `scheduled` with `starts_at` until then.
"Start that team now" uses `t3_team_manage` `start_now`.

### Checks before a job counts as done (`bot_team_checks`)

```json
"bot_team_checks": {"Nova": ["%LOCALAPPDATA%\waifu\venv\Scripts\python.exe -m unittest tests.test_bot_teams"]}
```

Keys are T3 project names or folders; values are commands Nova runs herself,
in order, in the job's folder (its worktree, or the project folder for a
shared job), each with a time limit of `bot_team_check_seconds` (default 900).
Only this file supplies commands; never an agent, issue or task file. While
they run the job shows `verifying` and its dependents wait. When they pass the
job is `completed` and `checks` lists them. When one fails the agent gets one
more turn with the failing output; if they fail again the job is
`failed_checks`, which blocks dependents like any failure and can be retried.
`read_only` jobs are not checked.

### Evidence and independent review (`review`)

Every writing job is told to run the command that proves its work and put the
command and the end of its real output under an "Evidence" heading in its
report.

With `review: true` on `t3_team_start` (or `review: yes` in a drop-folder file,
`"review": true` for the tasks endpoint), each writing job is followed by a
read-only reviewer job, `review-NAME`, run by a separate agent. It checks first
that the work does what was asked, then that it is built well, and ends with
`REVIEW VERDICT: pass` or `REVIEW VERDICT: changes needed`. Jobs that waited for
the work wait for its review too. A job in the plan can opt out with
`"review": false`, or opt in alone with `"review": true`.

When the reviewer asks for changes, its findings go to the job's own thread once,
the job runs again (and its checks with it), and the reviewer reads the result. If
it still finds Critical or Important problems, the review job stops in
`failed_review` and blocks what depends on it: read its report, then
`t3_team_manage` with `accept` (go on as it is) or `retry` (review again). Each
review is one more agent, so keep it for large or risky changes.

### Events that start work (`webhooks`)

A failed CI run or a new Sentry error can queue a job by itself. In
`config.json`:

```
"webhooks": {"enabled": true, "tunnel": false, "hooks": {
  "ci":     {"kind": "github", "project": "Nova", "repos": ["owner/repo"]},
  "errors": {"kind": "sentry", "project": "Flights", "mode": "shared"},
  "other":  {"kind": "generic", "project": "Nova", "instructions": "What to do"}}}
```

Each hook answers on `POST /hooks/NAME` and has its own secret, one line in
`%LOCALAPPDATA%\waifu\webhook-NAME.key`, made at the next start. The sender signs
the body with it (HMAC-SHA256): GitHub's webhook "Secret" (events: Workflow runs,
Check suites), a Sentry internal integration's client secret, or for `generic` an
`X-Nova-Signature: sha256=HEX` header on a body of `{"title", "text", "key"}`.

A job from a hook is `read_only` (find the cause and report) unless the hook says
`"mode": "shared"`. What the agent is told to do comes from `config.json` only;
the event's own text is cut short and labelled as data. One job per failing
commit or Sentry issue a day, six an hour per hook (`per_hour`), and the owner
gets a Discord line for each. `repos`, `branches` (GitHub) and `projects`
(Sentry) narrow what is taken.

The endpoint is on Nova's local port. To take events from the internet, set
`"tunnel": true` (the path is then let through on the signed-in web port without
a session, signature still required) and open `/hooks/` for that site in the
gateway in front of it.

### Temporary errors are retried

A thread that fails with an overloaded, 429 or 5xx error from the provider is
queued again by itself, at most twice, after 2 and then 4 minutes, on a new
branch for worktree jobs. Other failures, usage limits included, still wait for
you. Launches whose outcome is unknown are still never repeated.

### Holding launches

- `bot_team_host_limits`: `{"cpu": 85, "memory": 90}` holds new launches while
  the PC is busier than that (a game, a stream). 0 means no limit.
- `bot_team_quota_hold_percent`: e.g. `95` holds new launches while the Claude
  plan's 5-hour or weekly usage is at or over that. Running agents are not
  stopped. `t3_team_status` shows `launches_held` with the reason.

### Claude plan usage

Ask "how much of my Claude plan is left?" (`plan_usage`), send `!claude-usage`
(or `!limits`) in the Discord DM, or open `/api/plan-usage`. Nova reads it the way Claude Code does, with Claude Code's
sign-in on this PC. The sign-in is never logged, shown or refreshed by Nova; if
it has expired, open Claude Code once. Anthropic's usage endpoint answers 429
when asked often, so it is asked at most once a minute, a 429 is waited out
(Retry-After, else 5 minutes, doubling up to an hour) and the last figures read
(`data/plan_usage.json`, no sign-in in it) are shown with their age meanwhile.

### GitHub issues to draft pull requests (`issue_worker`)

```json
"issue_worker": {"enabled": true, "repos": {"jacob-dash/Nova": "Nova"},
                 "label": "for:nova", "poll_minutes": 5, "night_only": false}
```

`repos` maps each GitHub repo to its T3 project (name or folder, a clone of
that repo). Every `poll_minutes` Nova lists open issues with the label.
Two locks, checked by GitHub account id (so a username change does not matter),
with no setting that widens them:

- **Your own repos only.** A repo must be owned by the account `gh` is signed
  in as. Organization repos are refused even if listed, including
  organizations you belong to or own, and so are other people's repos. The
  project's `origin` remote must also be that repo, so a push cannot land
  anywhere else. Both are checked again before anything is pushed or posted.
- **Your own issues only.** Only issues opened by that same account are taken.
  Anyone else's, bots included, are ignored, because their text would steer an
  agent with full access to this PC.

Each issue becomes a one-job team in a worktree from the
repo's default branch (fetched first). The agent commits but does not push.
When the job is done and the checks pass, Nova pushes the branch, opens a draft
pull request that says `Closes #N`, and comments the link on the issue. A
blocked job, or one with no commits, gets one comment instead. Nothing is ever
merged. `night_only` starts issue teams at `bot_team_night_start`. To redo one,
retry its job; a new pull request follows.

### Drop folder (`task_inbox`)

With `"task_inbox": true`, files saved in `data/inbox` become teams:

```
project: Nova
title: Fix the README spelling
start: tonight

Fix the spelling mistakes in README.md and docs/guide.md.
```

`.txt`/`.md` take the header lines above (`project` required, `mode` is
`shared` or `read_only`). `.json` takes `{"project", "request", "mode",
"start_at"}` for one job, or the full `t3_team_start` fields with a `plan`.
Done files move to `data/inbox/done`, rejected ones to `data/inbox/failed` with
a `.error.txt`.

### Other agents on this PC (`mcp_tasks`)

With `"mcp_tasks": true`, Nova serves `POST http://127.0.0.1:8777/mcp/tasks`
(Streamable HTTP MCP) with `queue_task`, `task_status` and `plan_usage`. The
bearer token is made on first start in `%LOCALAPPDATA%\waifu\mcp-tasks.key`.
It is refused through the tunnel even with the token. For Claude Code:

```
claude mcp add --transport http nova-tasks http://127.0.0.1:8777/mcp/tasks --header "Authorization: Bearer TOKEN"
```

Tasks queued this way skip Nova's approval prompt, so treat the token like a
password. At most 20 tasks an hour.
