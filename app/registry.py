"""One service registry: the gateway's sphere.config.json for the web sites, config.json for the rest.

The gateway's site list (auth-spherein-space/sphere.config.json, "sites") already names every
site's host, local upstream and access mode. A site entry that also carries any of the fields
below is one of Nova's services; the others (www, the vault host, status) are ignored here.

    id           Nova's service id, when it is not the host's first label ("noo" -> "zenith")
    health       the path the App Monitor fetches (its health_path)
    task         the scheduled task that runs it (sphere_app restarts it through sphere-restart.ps1)
    statusGroup  the status page row it is shown in; statusOrder its place in that row
    statusName   what the status page calls it
    public       true: shown on the status page

The site's upstream becomes the service's url (localhost written as 127.0.0.1) and its "mode"
says whether a signed-out visitor can open it ("public", "sso"). An entry in config.json's
"services" with the same id overrides any of these (snake_case there: status_group, ...) and
adds the rest (project, process, logs, repair, ...); services that are not web sites (the walls,
the vault engine, the thread tracker, the gateway itself) live only in config.json.

Read again only when the file changes (its mtime); a missing or broken file gives no sites.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
INFRA = ROOT.parent
DEFAULT_PATH = INFRA / "auth-spherein-space" / "sphere.config.json"
# sphere.config.json field -> Nova's key
FIELDS = {"health": "health_path", "task": "task", "statusGroup": "status_group", "statusName": "status_name",
          "statusOrder": "status_order", "public": "public"}
_cache = {}   # path -> (mtime_ns, sites)


def path(cfg=None):
    """config.json "sphere_config", else NOVA_SPHERE_CONFIG (the tests' fixture), else the gateway's file."""
    given = (cfg or {}).get("sphere_config") if isinstance(cfg, dict) else None
    given = given or os.environ.get("NOVA_SPHERE_CONFIG")
    return Path(given) if given else DEFAULT_PATH


def mtime(cfg=None):
    try:
        return os.stat(path(cfg)).st_mtime_ns
    except OSError:
        return None


def _local(url):
    """The upstream as a 127.0.0.1 origin (the gateway writes some as localhost)."""
    parts = urlsplit(str(url or ""))
    if parts.hostname == "localhost":
        parts = parts._replace(netloc=f"127.0.0.1:{parts.port}" if parts.port else "127.0.0.1")
    return urlunsplit((parts.scheme, parts.netloc, "", "", "")) if parts.scheme else ""


LOOPBACK = ("127.0.0.1", "localhost", "::1")
# A site whose upstream is not on this PC (a k3s Service, http://<app>.sphere.svc.cluster.local:<port>)
# is checked through the gateway on 127.0.0.1:8700 with its own Host, the same path a visitor takes.
# Its health path must be in the site's "open" list. Such a site gets no local repairs: the port in
# its url is the gateway's (8700, wslrelay on Windows), so a process match would hit the wrong thing.
# The cluster itself is watched and repaired by the "cluster" service (app/cluster.py).
GATEWAY = "http://127.0.0.1:8700"


def _in_cluster(url):
    try:
        parts = urlsplit(str(url or ""))
        return bool(parts.scheme and parts.hostname) and parts.hostname not in LOOPBACK
    except ValueError:
        return False


def _cluster_fields(entry):
    entry.update(url=GATEWAY, headers={**(entry.get("headers") or {}), "Host": entry["host"]},
                 repair=False, cluster=True)
    entry.pop("port", None)
    entry.pop("task", None)
    return entry


def _site_entry(site):
    if not isinstance(site, dict) or not any(k in site for k in ("id", *FIELDS)):
        return None
    host = str(site.get("host") or "").lower()
    if not host:
        return None
    entry = {"id": str(site.get("id") or host.split(".")[0]), "name": str(site.get("name") or host)[:40],
             "host": host, "mode": str(site.get("mode") or "enforce")}
    if _in_cluster(site.get("upstream")):
        for key, ours in FIELDS.items():
            if key in site:
                entry[ours] = site[key]
        return _cluster_fields(entry)
    url = _local(site.get("upstream"))
    if url:
        entry["url"] = url
        port = urlsplit(url).port
        if port:
            entry["port"] = port
    for key, ours in FIELDS.items():
        if key in site:
            entry[ours] = site[key]
    return entry


def sites(cfg=None):
    """The sites that are services, in the gateway's order: [{id, name, host, mode, url, port, health_path, ...}]."""
    p = path(cfg)
    stamp = mtime(cfg)
    hit = _cache.get(str(p))
    if hit and hit[0] == stamp:
        return [dict(s) for s in hit[1]]
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f).get("sites")
    except (OSError, ValueError, AttributeError):
        raw = None
    listed = [e for e in (_site_entry(s) for s in (raw if isinstance(raw, list) else [])) if e]
    _cache[str(p)] = (stamp, listed)
    return [dict(s) for s in listed]


def site(ident, cfg=None):
    return next((s for s in sites(cfg) if s["id"] == ident), None)


def merged(cfg):
    """Every service: the site entries, each overridden by config.json's entry with its id, then the
    config.json entries that are not sites, in their order. Values only, no checks: the App Monitor
    (app/dashboard.py) validates what it uses."""
    out = sites(cfg)
    by_id = {s["id"]: s for s in out}
    given = cfg.get("services") if isinstance(cfg, dict) else None
    for entry in given if isinstance(given, list) else []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        if "public" in entry and not isinstance(entry["public"], bool):
            entry = {k: v for k, v in entry.items() if k != "public"}   # only a real true / false changes it
        known = by_id.get(entry["id"])
        if known:
            known.update(entry)
            if known.get("cluster"):   # a Windows url/port/repair left in config.json must not win
                _cluster_fields(known)
        else:
            out.append(dict(entry))
            by_id[entry["id"]] = out[-1]
    return out
