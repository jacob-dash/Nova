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

The monitor starts with Nova and samples local APIs every five seconds, even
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
