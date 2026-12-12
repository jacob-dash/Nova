"""Work that proves itself: a spec before agents start, screen checks at many
sizes, the evidence folder's finish step, waivers, and the repo's verification
ledger. See docs/verified-work.md. All on demand (find_tools), none offered on
every turn."""
import asyncio
import json
import time
from pathlib import Path

from app import bot_teams as teams, evidence, ledger, t3, toolkit, ui_check as screens, workspec


@toolkit.tool(
    "work_spec",
    "Turn a short coding request into a full build spec before anything is built or delegated: goal, rules, "
    "the riskiest part, what must not break, and every ask with how it will be checked. Returns the spec as "
    "JSON (for t3_team_start's spec_json) and as a prompt (for t3_start).",
    {"request": ("string", "The user's request, in their words, with every constraint"),
     "project": ("string", "Optional T3 project name or folder, for context")},
    required=["request"], approval="safe",
    keywords=["spec", "specification", "plan the prompt", "write the prompt", "acceptance criteria"],
    guide="Before handing a coding job of more than a few lines to agents, write the spec first: call work_spec "
          "(or write the spec yourself) and pass it to t3_team_start as spec_json, or send its prompt with t3_start. "
          "Show the user the goal, the riskiest part and the asks in a few lines.",
)
async def work_spec(args, ctx):
    spec = await workspec.draft(ctx.cfg, args["request"], args.get("project", ""))
    return json.dumps(dict(spec=spec, prompt=workspec.render(spec, ui_command=teams.UI_COMMAND)), ensure_ascii=False)


@toolkit.tool(
    "ui_check",
    "Check one page of an app running on this PC at many screen sizes (phones to wide desktops) in a headless "
    "browser: text that spills or is cut off, sideways scrolling, buttons too small to tap, tiny text, broken or "
    "blurry pictures, console errors and failed requests. Takes a picture at each size. Only loopback pages or "
    "local files; nothing outside the PC is loaded.",
    {"url": ("string", "http://127.0.0.1:<port>/path, http://localhost:..., or a local .html file"),
     "sizes": ("string", f"Optional comma list: {', '.join(screens.SIZE_NAMES)}, phones, desktops (default all)"),
     "team_id": ("string", "Optional team whose evidence folder gets the result"),
     "ask": ("string", "With team_id: the spec ask this check proves")},
    required=["url"], approval="safe", keywords=["screen sizes", "responsive", "mobile layout", "ui check", "layout"],
)
async def ui_check_tool(args, ctx):
    url, sizes = args["url"], args.get("sizes") or None
    if args.get("team_id"):
        teams.Teams(ctx.data_dir).get(args["team_id"])   # a real team
        folder = evidence.Folder(ctx.data_dir, args["team_id"])
        result = await asyncio.to_thread(folder.ui_check, url=url, sizes=sizes, ask=args.get("ask", ""), by="nova",
                                         run=lambda **kw: asyncio.run(screens.check(**kw)))
        where = f"\nFiled in {folder.path / 'ui'}"
    else:
        out = Path(ctx.data_dir) / "ui_checks" / time.strftime("%Y%m%d-%H%M%S")
        result = await screens.check(url, sizes, out)
        where = f"\nPictures in {out}"
    return screens.summary(result, 3500) + where


@toolkit.tool(
    "team_finish",
    "Write a team's final report and decision log from its evidence folder, or say exactly what is still "
    "missing: unfinished jobs, asks without proof, open reviewer findings, verification ledger rows that do not hold.",
    {"team_id": ("string", "Team id"),
     "check_only": ("boolean", "true to list what is missing without writing the report")},
    required=["team_id"], approval="safe", keywords=["finish", "report", "evidence", "team report"],
    guide="When a team is done, run team_finish before telling the user it works. If it refuses, tell the user "
          "what is missing; never summarise the work as done from the agents' reports instead.",
)
async def team_finish(args, ctx):
    team = teams.Teams(ctx.data_dir).get(args["team_id"])
    folder = evidence.Folder(ctx.data_dir, team["id"])
    result = await asyncio.to_thread(evidence.finish, folder, team, ctx.cfg, not args.get("check_only"))
    if not result["ok"]:
        return ("Not finished; no report written. Missing:\n- " + "\n- ".join(result["problems"][:25])
                + ("\nWeak points:\n- " + "\n- ".join(result["weak"][:10]) if result["weak"] else ""))
    if args.get("check_only"):
        return "Nothing is missing." + ("\nWeak points:\n- " + "\n- ".join(result["weak"][:10]) if result["weak"] else "")
    text = Path(result["report"]).read_text(encoding="utf-8")
    return text[:3500] + (f"\n... (full report: {result['report']})" if len(text) > 3500 else f"\nReport: {result['report']}")


def _waive_risk(args, ctx):
    return f"excuse {str(args.get('target'))[:60]} from team {str(args.get('team_id'))[:20]}'s proof"


@toolkit.tool(
    "team_waive",
    "Excuse one item a team's finish step refuses on, with the user's reason: an ask (ask:<id>, also how the "
    "user confirms a manual ask), a verification ledger row (ledger:<row id>) or a reviewer finding "
    "(finding:<review job>:F<n>). Shown in the report.",
    {"team_id": ("string", "Team id"), "target": ("string", "ask:<id>, ledger:<row id> or finding:<review job>:F<n>"),
     "reason": ("string", "The user's reason, at least 15 characters")},
    required=["team_id", "target", "reason"], approval="ask", risk=_waive_risk, keywords=["waive", "waiver"],
)
async def team_waive(args, ctx):
    teams.Teams(ctx.data_dir).get(args["team_id"])
    evidence.Folder(ctx.data_dir, args["team_id"]).waive(args["target"], args["reason"], by="owner")
    return f"Waived {args['target']}; it will be listed in the report."


@toolkit.tool(
    "verify_ledger",
    "Status of a project's verification ledger (verify/ledger.tsv): each promise about the code, and whether it "
    "holds, is stale (the code it covers changed since it was checked), unchecked or broken. Reads only.",
    {"project": ("string", "T3 project name or folder")},
    required=["project"], approval="safe", keywords=["ledger", "verification", "stale"],
)
async def verify_ledger(args, ctx):
    folder = t3._project_path(args["project"])
    rows = await asyncio.to_thread(ledger.status, folder)
    if not rows:
        return f"{folder} has no verification ledger (verify/ledger.tsv)."
    lines = [f"{r['status']:<9} {r['id']}: {r['property'][:120]} ({r['why']})" for r in rows]
    bad = sum(r["status"] not in ledger.OK for r in rows)
    return f"{len(rows)} rows, {bad} not holding.\n" + "\n".join(lines)[:3500]
