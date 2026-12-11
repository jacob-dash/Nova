"""Undo for her file writes (app/checkpoints.py) and the approval rules (app/approvals.py)."""
import json
import time

from app import checkpoints, toolkit
from app.approvals import Rules


@toolkit.tool(
    "undo_file",
    "Files you changed with write_file are kept as they were. 'list' shows the kept versions (newest "
    "first, optionally for one path); 'restore' puts one back by its id.",
    {"action": ("string", "list or restore"),
     "path": ("string", "For list, optional: part of the file's path"),
     "checkpoint": ("string", "For restore: the id from list")},
    required=["action"], approval="ask", keywords=["undo", "put it back", "revert", "restore the file"],
    guide="When the user wants a file you wrote with write_file put back the way it was, use undo_file: "
    "list to find the version, then restore. It does not cover changes made by PowerShell or by coding agents.",
)
def undo_file(args, ctx):
    from app import tools
    action = str(args.get("action") or "").strip().lower()
    if action == "list":
        found = checkpoints.listing(ctx.data_dir, args.get("path"))
        return "\n".join(
            f"{m['id']}: {m['path']} as of {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(m['at']))}"
            + (f" ({m['size']:,} bytes)" if m["existed"] else " (the file did not exist yet)")
            for m in found) or "Nothing is kept for that."
    if action == "restore":
        return checkpoints.restore(args.get("checkpoint"), ctx.data_dir, tools.write_refusal)
    raise ValueError("action must be list or restore")


def _rules_risk(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action == "forget":
        return None   # taking a permission away is always fine
    if action in ("deny", "undeny"):
        return f"change what you are forbidden to run: {args.get('rule')}"
    return None


@toolkit.tool(
    "approval_rules",
    "The standing rules about what you may run: calls the user said to always allow, and deny rules "
    "that are refused outright. 'list' shows them, 'forget' removes an always-allow by its index, "
    "'deny' adds a rule ('tool: pattern'), 'undeny' removes one.",
    {"action": ("string", "list, forget, deny or undeny"),
     "index": ("integer", "For forget: the index from list"),
     "rule": ("string", "For deny and undeny: 'tool: pattern', * for anything, e.g. 'run_powershell: *wsl*--shutdown*'")},
    required=["action"], approval="safe", risk=_rules_risk, keywords=["always allow", "never run", "deny rule", "approval rule"],
    guide="You cannot give yourself permission: an always-allow rule is only made by the user pressing "
    "Always allow on an approval card. With approval_rules you can show the rules, remove an always-allow, "
    "and add or remove a deny rule when the user asks for one.",
)
def approval_rules(args, ctx):
    rules, action = Rules(ctx.data_dir, ctx.cfg), str(args.get("action") or "").strip().lower()
    if action == "list":
        return json.dumps(rules.listing(), ensure_ascii=False)
    if action == "forget":
        return "Removed." if rules.forget(args.get("index", -1)) else "No always-allow rule with that index."
    if action == "deny":
        rules.set_deny(args.get("rule"))
        return "That is refused from now on."
    if action == "undeny":
        return "Removed." if rules.set_deny(args.get("rule"), on=False) else "No such deny rule (rules in config.json are edited there)."
    raise ValueError("action must be list, forget, deny or undeny")
