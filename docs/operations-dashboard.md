# Application monitoring dashboard

Open <http://127.0.0.1:8777/dashboard>. This is one read-only monitoring page for
**NewsMap, MarketWall, Nova and StreamWall**. It has no tool forms, research controls,
application launchers or mutation API. Nova's research and security tools remain
available through Nova and Discord: [tooling reference](nova-tooling.md).

## Panels

- Four application status cards, API response times and latency sparklines.
- Combined response-time graph and observed health timeline for all four apps.
- NewsMap: current event count, triage queue, uptime, triage mode, event/queue
  history and category counts from the last 24 hours.
- MarketWall: watchlist prices and percentage-change bars, number of tracked and
  priced instruments, open markets, breadth and latest quote age.
- Nova: model calls and input/output tokens today, uptime, input/output token
  throughput calculated from observed counter increments, and voice readiness.
- StreamWall: occupied/capacity tiles, reported live streams, followed topics,
  occupancy history, tile indicators and selection mode.

## Collection

The monitor starts with Nova and samples local APIs every fifteen seconds, even
when this page is closed. It retains up to 720 samples and removes data older
than one hour. History is in memory and resets when Nova restarts. The page can
show the last 15 minutes or hour, pause rendering, or refresh manually.

History starts when the monitor starts; there is no invented past activity.
Unmeasured periods are gaps. Healthy percentages are healthy checks divided by
observed checks, excluding gaps; they are not a long-term uptime SLA. A NewsMap
HTTP 503 health response appears as degraded, rather than offline, when its health
payload is readable. Unreachable or invalid primary APIs appear offline. Missing
auxiliary stats appear as unavailable, not zero. If the dashboard itself loses
contact with Nova, all displayed values are marked stale and current health unknown.

These are app-reported stats. HTTP success does not prove every app feature works,
and StreamWall's live flags do not verify browser playback. Nova usage includes
cached input. Token rates use actual sample intervals; gaps and midnight counter
resets are excluded. Quote timestamps can be old while a market is closed.

## Endpoints

| App | Read-only local sources |
| --- | --- |
| NewsMap | `/api/health`, `/api/events?hours=24` on its configured local port |
| MarketWall | `127.0.0.1:8792/api/board`, `/api/extras` |
| Nova | Its configured local port: `/api/status`, `/api/usage` |
| StreamWall | `127.0.0.1:8791/api/state` |

NewsMap's port and allowed Host header are read from `newsmap_dir/.env`, using
only PORT and PUBLIC_URL. No NewsMap admin session, private routes or credentials
are used. MarketWall and StreamWall honor the existing `market_wall_url` and
`stream_wall_url` config entries. Monitoring accepts loopback HTTP(S) origins
only, uses no environment proxy, follows no redirects and accepts no URL input
from the dashboard. The page uses no external scripts, fonts or services.

This remains a standalone page for review. It has not been added to any app view.

## On the internet

The same page is public and read-only at <https://status.spherein.space>. Nova
listens on a third loopback port, `status_port` (8779), and the Cloudflare Tunnel
points `status_hostname` at that port only (`app/statuspage.py`). Requests on that
port never reach the app. Only `/`, `/dashboard`, `dashboard.css`, `dashboard.js`
and a cleaned `/api/dashboard` are answered. Everything else, including websockets,
returns 404, and anything other than GET/HEAD returns 405. The cleaned snapshot drops local URLs,
ports, PIDs, check wording, T3 Code thread ids and repair summaries. Set
`status_hostname` to blank to turn this off; the tunnel route is managed with the
`publish_subdomain` / `remove_subdomain` tools (`plugins/cloudflare_sites.py`).

The browser tab shows the logo and the current state: "All systems up", or what
is wrong ("1 down", "Connection lost"). Its logo and icons are in `web/status/`: `logo.svg`
is the source, and the PNGs were rendered from it. The iPhone touch icon has square
corners because iOS rounds them itself. Phones that add the page to the home screen
get the "Status" icon from `site.webmanifest`. The page links its CSS, JS and icons
by content hash, because Cloudflare caches those files for hours.

## Services

The page shows whatever the service registry lists (`Monitor.services` in
`app/dashboard.py`): NewsMap, MarketWall, Nova, StreamWall and the Hytale game
link are built in, and `"services"` in `config.json` adds more. A service added
there gets its tile, its health strip, its response-time line and automatic
repair with no code change.

```json
"services": [
  {"id": "myapp", "name": "My App", "url": "http://127.0.0.1:9100", "health_path": "/health",
   "project": "MyApp", "process": ["myapp.py"], "logs": ["C:\\code\\myapp\\logs\\*.log"],
   "notes": "Restart it with Start my app.cmd."},
  {"id": "relay", "name": "Relay", "port": 9200, "project": "C:\\code\\relay"},
  {"id": "streamwall", "project": "Pepsi", "logs": ["C:\\tools\\stream-wall.log"]}
]
```

| Key | Meaning |
| --- | --- |
| `id` | Lowercase letters, digits, `-` and `_`. Using a built-in id (`newsmap`, `marketwall`, `nova`, `streamwall`, `hytale`) sets keys on that service instead of adding one |
| `url`, `health_path` | Local origin and the path fetched from it. Up on a success answer; degraded on an error status or a JSON body with `"ok": false`; down with no answer |
| `port` | For a service with no HTTP: up when the local port accepts a connection |
| `project` | The T3 Code project repair jobs go to, by name or folder. Without one they go to the Nova project |
| `process` | Words that pick the service's process out by name or command line |
| `logs` | Log files, wildcards allowed; the newest match is read for the repair job |
| `notes` | Anything a repair agent should know, such as how the service is restarted |
| `repair` | `false` to never send a repair job for this service |
| `repair_on` | Which fault states get a job, from `down`, `disconnected`, `unhealthy`. All three by default |
| `repair_after_minutes` | How long a fault must last before a job, on top of `checks`. For a service whose faults usually clear by themselves |

## Automatic repair

With `"service_repair": {"enabled": true}` in `config.json`, a service that
stays broken gets a repair job: a T3 Code thread in the service's project, told
to find and fix the root cause, verify the fix and report back. The rules are
in `app/repair.py`. Nova never restarts or stops a process herself.

Fault states, judged on every five-second check:

- **down**: no answer, and no live process found for the service.
- **disconnected**: a process is alive (it holds the service's port, matches
  `process`, or is named in the service's control file) but the check gets no
  proper answer; or the game companion runs without a session on a server.
- **unhealthy**: the service answers and reports itself degraded.

Not a fault: the game companion off a server while its AutoReconnect is still
rejoining (the server dropped it, most often for its own restart). The page
shows "Reconnecting"; after 30 minutes of that it counts as disconnected again.

A job also lists the service's last five repair jobs and is told that its fix
must stop the fault from sending another job, so a fault that clears by itself
is fixed by teaching the check to recognise it.

A job carries the service name and state, what was checked and the result, the
ports, the live processes (PID, start time, command line), stale PID records
that were skipped, and the last log lines. Tokens, keys, passwords and long
opaque strings are masked first, and files that look like they hold secrets
(`.env`, `.key`, vaults, databases) are never read. The agent is told not to
print or commit secrets, to coordinate with other running threads before
editing shared files, to touch no process that is not the service, to start no
further jobs, and to end with a `REPAIR RESULT:` line.

Settings, all under `service_repair`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | The kill switch. Needs a restart of Nova to change |
| `checks` | 12 | Consecutive failed checks (one minute) before a job for down or disconnected. One passing check starts the count again |
| `unhealthy_checks` | 60 | The same for unhealthy (five minutes) |
| `cooldown_minutes` | 60 | Per service, from its last job's start and end |
| `max_jobs` | 2 | Open repair jobs across all services |
| `max_per_day` | 3 | Jobs per service in 24 hours |
| `job_timeout_minutes` | 120 | After this a job is given up on and its slot freed. The thread is left alone |
| `startup_grace_seconds` | 180 | No job this soon after Nova starts |
| `verify_minutes` | 5 | How long a finished job has for the service to pass its checks |
| `log_lines` | 40 | Log lines sent per file |
| `fallback_project` | Nova | Project for services that name none |
| `t3_provider` / `t3_model` | `claudeAgent` / `claude-opus-5-5` | Model every repair job runs on, whatever the project's default |

There is one open job per service. A fault that begins while any repair job is
open is held until that job closes, and every fault must then fail a fresh run
of checks, so a repair that restarts things cannot set off more repairs. The
outcome comes from the monitor, not from the agent: **fixed** only when the
service passes six checks in a row after the job; otherwise **not fixed**,
**needs user**, **failed**, **timed out** or **could not start**.

Each tile shows its repair line: the open job with its id and state (the T3
Code thread id is in the hover text), why no job has been sent yet (watching,
cooldown, paused, daily limit), or how the last job ended. The Service health
heading shows whether automatic repair is on and how many jobs are running.

Nova says so when a job is sent, when a fix lands and when one fails, and holds
the news while the desk is empty. Ask her "what is being repaired?", or to
pause or resume repairs for everything or one service (the `service_repair`
tool); a pause takes effect at once and survives a restart. Jobs, pauses and
news are kept in `data/service-repair.json`.

The monitor runs inside Nova, so nothing watches while Nova herself is not
running. A service you stop on purpose counts as down: pause its repairs first,
or set `repair_on` for it.
