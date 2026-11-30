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
