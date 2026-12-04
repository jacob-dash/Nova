"""Run holehe's site checks for one email and print one JSON object.

This file is run by holehe's own isolated Python
(%LOCALAPPDATA%\\waifu\\holehe-venv), never imported by Nova:

    python -I holehe_runner.py EMAIL

It prints {"results": [{"name", "domain", "exists", "rateLimit"}, ...],
"skipped": [names]}. The partial recovery email, phone number and "others"
fields holehe can return are dropped here, so they never reach Nova. Modules
that work through a site's password recovery (holehe marks them with
method = "password recovery" and its own --no-password-recovery list: adobe,
mail_ru, odnoklassniki, samsung) are skipped, so no reset is ever started."""
import json
import sys

import httpx
import trio
from holehe.core import get_functions, import_submodules

RECOVERY = {"adobe", "mail_ru", "odnoklassniki", "samsung"}
TIMEOUT = 10
AT_ONCE = 20


def uses_recovery(function):
    consts = getattr(getattr(function, "__code__", None), "co_consts", ()) or ()
    return function.__name__ in RECOVERY or "password recovery" in consts


async def check(email):
    functions = get_functions(import_submodules("holehe.modules"))
    skipped = sorted(f.__name__ for f in functions if uses_recovery(f))
    functions = [f for f in functions if not uses_recovery(f)]
    found, limiter = [], trio.CapacityLimiter(AT_ONCE)

    async def one(function, client):
        async with limiter:
            out = []
            try:
                await function(email, client, out)
            except Exception:
                out = []
            row = next((r for r in out if isinstance(r, dict)), None)
            if row is None:
                found.append({"name": function.__name__, "domain": "", "exists": False,
                              "rateLimit": True, "error": True})
            else:
                found.append({"name": str(row.get("name") or function.__name__),
                              "domain": str(row.get("domain") or ""),
                              "exists": row.get("exists") is True,
                              "rateLimit": bool(row.get("rateLimit"))})

    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        async with trio.open_nursery() as nursery:
            for function in functions:
                nursery.start_soon(one, function, client)
    return {"results": sorted(found, key=lambda r: r["name"]), "skipped": skipped}


def main():
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        print(json.dumps({"error": "usage: holehe_runner.py EMAIL"}))
        return 2
    print(json.dumps(trio.run(check, sys.argv[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
