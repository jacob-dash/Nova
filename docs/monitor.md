# nova-monitor: the App Monitor as a process of its own

Status: prepared, runs in shadow. Nothing changes until `monitor_service` is switched on in config.json.

## Why
Until now the App Monitor (health looks, phone alerts, repairs, the status page) runs inside Nova. When she restarts or
hangs, nobody watches and status.spherein.space is down. She also cannot run in the signed-in session, because the task
that keeps her alive does not. A monitor of its own survives her restarts and can say that she is the one that is down.

## Who does what
| Process | Does |
|---|---|
| `nova-monitor` (Rust, `monitor/`) | looks every 15 s, history, phone alerts, trends, bridge watch, outside heartbeat, repair decisions, other PCs' reports, the status page (`status_port`), an API on loopback (`port`, 8784) |
| `python -m app.monitor_job` (a few seconds, then gone) | the rare work, with the modules Nova already has: read the service list when a config file changes, send a repair job to T3 Code and ask after it, read the error tables, the ops checks |
| Nova | her tools and pages, which read the monitor's API (`app/monitor_client.py`); watches the monitor and says so when it is silent |
| the keeper (NewsMap's repo) | starts and restarts all of them; the monitor watches the keeper and never starts a process itself |

## Language: measured on 2026-12-24, the same 39 looks, private memory
| Version | Resident |
|---|---|
| Python, the modules as they are (httpx, FastAPI) | 58 to 67 MB |
| Python, own HTTP client, no web framework (and no server yet) | 42 MB |
| Rust, all of it, status page and API included | 6.5 MB, up to 10.3 MB within an hour of running |

Rust for what is always in memory. What runs a few times a day stays in Python, so the T3 Code, SQL and git code is not
written twice. The decisions (alerts, trends, repairs, what the status page may show) exist in both languages until the
cutover has proved itself: `tests/test_monitor_parity.py` runs both over the same timelines and wants the same words.
It covers alerts, trends, repairs and the public page; the checks themselves are compared by the shadow run. The cluster
check here already has the rule "a pod may be starting for two minutes, and sandbox runs do not count". app/cluster.py must
have the same rule before the cutover, or `monitor_compare.py` shows the difference.

When the PC is out of processor time, a timeout repeats a service's last answer for five minutes at most. Nova notices
that by her own process standing still, nova-monitor by reading the PC's load (97 % or more during that look), so the two
can differ on a busy PC.

## One switch, one sender
`"monitor_service": {"enabled": true}` in config.json decides for both sides.
- `status_hostname` has to be set for the cutover: without it Nova holds no status port, so nothing keeps the two apart.
- **Off:** Nova monitors, as always. nova-monitor, if it runs, is a shadow: its own copies of the state under
  `data/monitor-shadow/`, messages into an outbox there that nothing posts, no heartbeat, no repair jobs, no status port.
- **On:** Nova starts no monitor, does not open the status port and only reads. nova-monitor is live.
- The status port is the lock. A live monitor first waits until it holds that port (Nova lets go of it when she stops)
  and only then reads config.json again and the state files, and sends. Nova holds the port until her process has ended
  (`monitor_client.hold`), not only until her web server stops. So there are never two senders, whatever order things start in.
- Live state stays in the same files in `data/`, so alerts already told are not told again, in either direction.
- nova-monitor notices a change of the switch within seconds and ends; the keeper starts it in the new role.

## When something is broken
- A message is saved together with the state that calls it told, before it is queued. Dying in between can repeat a
  message; it cannot lose one.
- A repair job that was being sent when the monitor stopped is told as failed after the restart: it may have started.
- `ok` in `/healthz` is for the keeper, whose restart helps against a stuck copy. That nothing has been looked at
  (`last_look` missing or over 3 minutes old, say because the service list cannot be read) is Nova's to tell.
- Nova down: after `after_seconds` an alert, like any service. A repair job only after 5 minutes: the keeper is first.
- The monitor down: the keeper restarts it, and Nova sends a DM once it has been silent for 3 minutes.
- Both, or the whole PC: the outside heartbeat stops.
- The Python helper fails: looks, alerts and the status page go on with the last service list, kept on disk. A helper
  that keeps failing is an alert of its own.

## API (127.0.0.1:8784)
`GET /healthz` (open): 200, or 503 when no single check has finished for 90 s;
`role` is `live`, `shadow` or `waiting` (for the status port). Everything else needs Nova's local key
(`X-Nova-Token`, `app/local_token.py`): `GET /api/dashboard`, `GET /api/repair`, `POST /api/repair/pause`,
`POST /api/repair/told`. `/status...` is the status page as her own ports show it.

The helper runs cost 0.5 s (errors, every 2 minutes) to 1 s of processor time each and are gone again.

## Trying it
`monitor\build.bat` builds it into `%LOCALAPPDATA%\waifu\monitor`. As a shadow it can run beside Nova at any time:

    %LOCALAPPDATA%\waifu\monitor\nova-monitor.exe                (working folder: the checkout)
    python scripts\monitor_compare.py --home . --port 8784 --minutes 60

The second line prints every difference from her own monitor that lasts more than one round, and what the shadow would have
sent. `--home <folder>` gives a trial a config.json and a `data` folder of its own.
Tests: `cargo test` in `monitor/`, `tests.test_monitor_service`, `tests.test_monitor_parity`, `tests.test_monitor_process`.

## Cutover
1. The code is merged and Nova has been restarted on it, the switch still off. nova-monitor runs as a shadow, started by the
   keeper, and `monitor_compare.py` shows no lasting difference.
2. In config.json set `"monitor_service": {"enabled": true, "port": 8784}`. Within seconds nova-monitor ends and is started
   again; it now answers `"role": "waiting"`, because Nova still holds the status port. She goes on monitoring.
3. Restart Nova. When she lets go of the port, nova-monitor takes it, reads the state files and is live.
4. Check: `/healthz` on 8784 says `"role": "live"`, the status page loads, her `service_repair` tool answers.
5. NewsMap or the keeper must no longer end Nova over the status port (agreed with the newsmap side).

**Rollback:** set `enabled` to false. nova-monitor lets go of the port within seconds and goes back to being a shadow. Then
restart Nova, who monitors again from the same state files. Between the two steps nobody watches, so do them together.
