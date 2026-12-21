# pc-report: the other PCs on the status page

The status page (`app/statuspage.py`) shows the other PCs that run part of the Sphere stack: an
**Other PCs** row (one member per PC) and a panel with each PC's CPU, memory, GPU and drives, their
totals, and 24 hours of CPU and memory. Nova's App Monitor treats each PC as a service (`pc-<label>`),
so phone alerts DM the owner when one **stops reporting** (no report for 3 minutes) or has a drive
**under 10 % free**. Busy CPU or full memory is normal on these PCs and never alerts.

Each PC runs `sphere-pc-report.ps1` as the task `SpherePcReport` (SYSTEM, at startup). Once a minute
it posts its figures to `https://status.spherein.space/status/api/pcs/report` with a sphere API key.
Nothing is opened on the PC. A report holds only numbers and the label chosen at setup: no process,
user, host or network names (`app/pcs.py` `parse` keeps an allowlist and refuses anything else).

## Set up a PC

1. In the portal at auth.spherein.space, make a sphere API key for it. Any scope is fine; the key
   only has to be valid. The server checks it against the gateway's `/v1/me`.
2. Copy this folder to the PC and, in an elevated PowerShell, run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File setup-pc-report.ps1 -Label "OMEN"
   ```

   Paste the key when asked. Setup stores it encrypted for that machine (DPAPI) in
   `%ProgramData%\sphere-pc-report`, which only SYSTEM and Administrators can read. It registers the
   task, sends one report, prints the answer and starts the task.
3. Run `sphere-pc-report.ps1 -Print` to see what would be sent without sending it. Run it with
   `-Once` to send one report and see the answer. `setup-pc-report.ps1 -Remove` uninstalls the task
   and the folder.

## One-time gateway change

The gateway's bot check (Anubis) answers non-browser requests to status.spherein.space with 401,
"Open ... in a browser first". The report route therefore has to be in its exempt list in
`sphere.config.json` (the gateway hot-reloads that file):

```json
"anubis": { "exempt": { "status.spherein.space": ["/status/api/pcs/report"] } }
```

Merge that entry into the existing `exempt` object; don't replace the object.

## Settings (Nova's config.json, `pc_reports`)

`enabled`, `public` (false keeps them off the status page), `stale_seconds` (180),
`low_disk_percent` (10), `forget_days` (7: a PC silent this long leaves the page and the monitor),
`key_check_url` / `key_check_host`. To stop alerts for a PC that is often off on purpose, add its id
(`pc-<label>`) to `phone_alerts.skip`.
