"""Run Blackbird's account checks for one email or username and print one JSON object.

This file is run by Blackbird's own isolated Python
(%LOCALAPPDATA%\\waifu\\blackbird-venv), never imported by Nova, with the
Blackbird checkout (%LOCALAPPDATA%\\waifu\\blackbird) as the working folder:

    python -I blackbird_runner.py email|username VALUE

It prints {"kind", "checked", "found": [{"name", "url", "category",
"metadata": [{"name", "value"}]}], "errors": N}. Blackbird's console output is
swallowed, its AI features, HTML dumps, CSV/PDF exports and proxies are never
used, and NSFW sites are left out. The username list (WhatsMyName) is fetched
when missing or older than a week; the email list ships with Blackbird."""
import asyncio
import io
import json
import logging
import os
import sys
import time

TIMEOUT = 15
AT_ONCE = 30
LIST_AGE = 7 * 24 * 3600


def setup(here):
    logging.disable(logging.CRITICAL)   # Blackbird logs every failed site with a traceback
    sys.path.insert(0, os.path.join(here, "src"))
    from rich.console import Console
    import config
    config.console = Console(file=io.StringIO(), force_terminal=False, color_system=None)
    for name, value in dict(verbose=False, dump=False, ai=False, pdf=False, csv=False, json=False,
                            filter=None, no_nsfw=True, proxy=None, timeout=TIMEOUT,
                            max_concurrent_requests=AT_ONCE, instagram_session_id=None,
                            currentUser=None, currentEmail=None, saveDirectory=here,
                            dateRaw=time.strftime("%m_%d_%Y")).items():
        setattr(config, name, value)
    from modules.utils.userAgent import getRandomUserAgent
    config.userAgent = getRandomUserAgent(config)
    return config


def fresh_username_list(config):
    path = config.USERNAME_LIST_PATH
    if os.path.isfile(path) and time.time() - os.path.getmtime(path) < LIST_AGE:
        return
    from modules.whatsmyname.list_operations import downloadList
    try:
        downloadList(config)
    except Exception:
        if not os.path.isfile(path):
            raise


def main():
    kind, value = sys.argv[1], sys.argv[2]
    config = setup(os.getcwd())
    from modules.utils.filter import applyFilters
    from modules.whatsmyname.list_operations import readList
    if kind == "email":
        from modules.core.email import fetchResults
        config.currentEmail = value
        config.email_sites = sites = applyFilters(readList("email", config)["sites"], config)
    elif kind == "username":
        from modules.core.username import fetchResults
        fresh_username_list(config)
        config.currentUser = value
        config.metadata_params = readList("metadata", config)
        config.username_sites = sites = applyFilters(readList("username", config)["sites"], config)
    else:
        raise SystemExit("kind must be email or username")
    checked = len(sites)
    # The URL Blackbird checks is often an API endpoint; show the profile page when the list has one.
    pretty = {s.get("name"): str(s["uri_pretty"]).replace("{account}", value) for s in sites if s.get("uri_pretty")}
    results = [r for r in asyncio.run(fetchResults(value, config))["results"] if isinstance(r, dict)]
    found = [{"name": str(r.get("name") or ""), "url": pretty.get(r.get("name")) or str(r.get("url") or ""),
              "category": str(r.get("category") or ""),
              "metadata": [{"name": str(m.get("name") or ""), "value": str(m.get("value") or "")[:300]}
                           for m in (r.get("metadata") or []) if isinstance(m, dict)][:12]}
             for r in results if r.get("status") == "FOUND"]
    print(json.dumps({"kind": kind, "checked": checked, "found": sorted(found, key=lambda r: r["name"].lower()),
                      "errors": sum(1 for r in results if r.get("status") in ("ERROR", "NONE"))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
