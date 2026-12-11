"""Three kinds of work handed to a T3 Code agent with a skill that knows the method.

    bug_hunt     security testing of a target the user may test, with the
                 bug-hunt skill (the Claude-BugHunter bundle).
    icm_design   design a process or body of knowledge into an ICM workspace
                 (folder structure as agent architecture), or restructure an
                 existing folder into one, with the icm-architect skill.
    dev_method   a coding job done the careful way with the superpowers skill
                 (the Superpowers library in ~/.claude/superpowers): design and
                 plan, test-first build with evidence and a review, or
                 root-cause debugging.

The skills are installed for every T3 Code thread (~/.claude/skills and
~/.codex/skills), so a thread started by hand can be told "bug hunt X", "ICM
this" or "use superpowers" as well. These tools only write the brief and start
the thread; the user hears on Discord when it finishes (plugins/agent_watch.py).

All are in taint.ACTING: a turn that read outside text cannot start an agent
that tests a site, rearranges a folder or changes code.
"""
import asyncio
from pathlib import Path

from app import t3, toolkit

HUNT_PROJECT, ICM_PROJECT = "bug-hunts", "icm-workspaces"
MODES = ("build", "restructure")
METHODS = {
    "build": ("Use the superpowers skill to build this, on its 'build from a plan or a clear spec' path",
              "Write a short plan first (the tasks, the files, the command that proves each one), then build "
              "test-first, verify with real output, and finish with the skill's code review of your own diff. "
              "The user has approved going from plan to code without waiting; stop and ask only when the "
              "request can be read two ways that lead to different code."),
    "plan": ("Use the superpowers skill to design and plan this, on its 'only design or plan' path",
             "Use what is written here first and ask only what is still missing. Save the design and the "
             "plan as the skill says, change no code, and end your turn with where they are and a short "
             "summary, so the user can approve or correct them."),
    "debug": ("Use the superpowers skill to debug this, on its 'a bug, a failing test' path",
              "Find the root cause before changing anything: read the whole error, reproduce it, look at "
              "what changed, test one idea at a time. Fix it with a failing test first where the project "
              "has tests, and show the output that proves the fix."),
}


def _agent_risk(args, ctx):
    """Every call starts a coding agent with full access to this PC, so it is
    always checked with the owner, whatever auto-approve says."""
    where = " ".join(str(args.get("project") or "").split())[:80]
    return f"start a coding agent with full access to this PC{' in ' + where if where else ''}"


def _text(args, key, limit=2000) -> str:
    return " ".join(str(args.get(key) or "").split())[:limit]


def hunt_brief(target: str, basis: str, focus: str = "", notes: str = "") -> str:
    lines = [
        f"Use the bug-hunt skill to security test: {target}",
        "",
        f"Why this is allowed (the user's own words): {basis}",
        "Write that and the exact in-scope hosts into scope.md before the first request. If the scope above "
        "is not clear enough to do that, stop and ask instead of guessing.",
        "",
        f"What to do: {focus or 'a full hunt: recon, then the vulnerability classes that fit what the target runs'}.",
    ]
    if notes:
        lines += ["", f"More from the user: {notes}"]
    lines += [
        "",
        "Keep request rates low, nothing that could take the target down, and no finding without the "
        "skill's validation gate. Finish with a short report: what was tested, what was found (with steps "
        "to reproduce and the fix), and what was checked and is fine. Do not change the target's code "
        "unless the request above asks for fixes.",
    ]
    return "\n".join(lines)


def icm_brief(subject: str, mode: str = "", folder: str = "", notes: str = "") -> str:
    if mode == "restructure":
        lines = [f"Use the icm-architect skill in Restructure mode on: {folder or subject}"]
        if folder and subject:
            lines += ["", f"What the user wants from it: {subject}"]
        lines += ["", "Inventory first and move nothing until the migration map is approved: the skill's "
                      "'propose before moving' step is a real stop, so end your turn there with the target "
                      "tree and the map and wait for the user."]
    else:
        lines = [f"Use the icm-architect skill in Build mode to design: {subject}"]
        if folder:
            lines += ["", f"Put the workspace in: {folder}"]
        lines += ["", "The skill starts by asking how the work runs. Use what is written here first, then "
                      "ask only what is still missing, a few questions at a time. Scaffold the smallest "
                      "structure that carries the work and finish with the walk test."]
    if notes:
        lines += ["", f"More from the user: {notes}"]
    return "\n".join(lines)


def method_brief(task: str, method: str = "build", notes: str = "") -> str:
    opening, how = METHODS[method]
    lines = [f"{opening}:", "", task, "", how]
    if notes:
        lines += ["", f"More from the user: {notes}"]
    lines += [
        "",
        "Other sessions may be editing this folder: keep your changes to what the task needs and leave "
        "other uncommitted work alone. Do not merge, push or open a pull request, and commit only if the "
        "project's own instructions say to. Finish with a short report: what changed, the evidence (commands "
        "and the end of their output), and anything left open.",
    ]
    return "\n".join(lines)


async def _project(name: str, default: str) -> str:
    """The project to start in: the one named, or the default, made on first use."""
    if name:
        return name
    known = await asyncio.to_thread(t3.projects)
    if not any(p["title"].lower() == default for p in known):
        await t3.create_project(default)
    return default


async def _start(project: str, message: str, title: str, model: str, cfg: dict) -> str:
    if model:
        chosen = await asyncio.to_thread(t3.pick_model, model, cfg)
        thread = await t3.start_job(project, message, cfg, title=title[:80],
                                    provider=chosen["provider"], model=chosen["slug"])
    else:
        thread = await t3.start_job(project, message, cfg, title=title[:80])
    return (f"Started a T3 Code thread in {project} (id {thread['threadId']}); "
            "the user hears on Discord when it finishes or needs them.")


@toolkit.tool(
    "bug_hunt",
    "Start a T3 Code agent that security tests a target with the bug-hunt skill: recon, "
    "vulnerability hunting by class, validation of each finding and a report. Only for a "
    "target the user may test: their own sites and apps, a bug bounty program's in-scope "
    "assets, an engagement they hold, or a practice lab. Returns at once; the agent works in "
    "the background.",
    {"target": ("string", "What to test, as the user said it: a host, URL, app or program, such as "
                          "music.spherein.space"),
     "authorization": ("string", "Why the user may test it, in their words: 'my own site', the bug bounty "
                                 "program's name, 'signed engagement', or 'practice lab'. Ask if they did "
                                 "not say; never fill it in for them unless the target is one of their own "
                                 "spherein.space sites or local apps"),
     "focus": ("string", "Optional. What to look for or do, such as 'IDOR and auth bypass', 'recon only', "
                         "'triage this finding'. Leave out for a full hunt"),
     "notes": ("string", "Optional. Anything else they gave: test accounts, out-of-scope hosts, rate limits"),
     "project": ("string", "Optional. The T3 Code project to run in. Give the site's own project when the "
                           "target is one of the user's apps, so the agent can read the source. Leave out "
                           "for the shared bug-hunts project"),
     "model": ("string", "Optional. Only when the user names a model for the agent, as they said it")},
    required=["target", "authorization"],
    approval="ask", risk=_agent_risk,
    keywords=["bug hunt", "bug hunting", "bughunt", "hunt bugs", "pentest", "pen test", "security test",
              "red team", "bug bounty", "find vulnerabilities"],
    guide="When the user asks to bug hunt, pentest or security test something, use bug_hunt. It needs "
    "what to test and why they are allowed to: their own spherein.space sites and local apps count as "
    "'my own site'; for anything else ask which program or engagement covers it before calling. For one "
    "of their own apps pass its T3 Code project so the agent can read the code.",
)
async def bug_hunt(args, ctx):
    target, basis = _text(args, "target", 300), _text(args, "authorization", 400)
    if not target:
        return "Error: say what to test."
    if not basis:
        return ("Error: not started. Ask the user why they may test this (their own site, a bug bounty "
                "program, an engagement, or a practice lab) and call again with their answer.")
    try:
        project = await _project(_text(args, "project", 200), HUNT_PROJECT)
        message = hunt_brief(target, basis, _text(args, "focus", 400), _text(args, "notes"))
        return await _start(project, message, f"Bug hunt: {target}", _text(args, "model", 60), ctx.cfg)
    except RuntimeError as e:
        return f"Error: {e}"


@toolkit.tool(
    "icm_design",
    "Start a T3 Code agent that designs an ICM workspace with the icm-architect skill: a "
    "folder structure that does the orchestration (numbered stages, contracts, checks), for a "
    "process, idea or body of knowledge. Mode build makes a new one from a description; "
    "restructure audits an existing folder, repo or vault and proposes a migration before "
    "moving anything. Returns at once; the agent works in the background.",
    {"subject": ("string", "What to design, in the user's words with every detail they gave: the process, "
                           "the idea, or what they want from the folder being restructured"),
     "mode": ("string", "Optional. 'build' (the default) or 'restructure' for an existing folder"),
     "folder": ("string", "Optional. Full path of the folder to restructure, or where to put a new workspace"),
     "notes": ("string", "Optional. Anything else they gave: who uses it, what stays the same every run"),
     "project": ("string", "Optional. The T3 Code project to run in, such as the project being restructured. "
                           "Leave out for the shared icm-workspaces project"),
     "model": ("string", "Optional. Only when the user names a model for the agent, as they said it")},
    required=["subject"],
    approval="ask", risk=_agent_risk,
    keywords=["icm", "icm this", "icm architecture", "icm workspace", "structure this for agents",
              "context map", "second brain", "build me a workspace"],
    guide="When the user asks to 'ICM' something, design an ICM architecture or workspace, structure a "
    "folder for agents, or build a second brain or context map, use icm_design. Use mode restructure and "
    "the folder (and its project, if it is one) when they point at something that already exists.",
)
async def icm_design(args, ctx):
    subject, folder = _text(args, "subject"), str(args.get("folder") or "").strip().strip('"')
    mode = _text(args, "mode", 20).lower() or "build"
    if mode not in MODES:
        return "Error: mode must be build or restructure."
    if not subject and not folder:
        return "Error: say what to design."
    if mode == "restructure" and folder and not Path(folder).is_dir():
        return f"Error: {folder} is not a folder on this PC. Nothing was started."
    try:
        project = await _project(_text(args, "project", 200), ICM_PROJECT)
        message = icm_brief(subject, mode, folder, _text(args, "notes"))
        title = f"ICM: {subject or Path(folder).name}"
        return await _start(project, message, title, _text(args, "model", 60), ctx.cfg)
    except RuntimeError as e:
        return f"Error: {e}"


@toolkit.tool(
    "dev_method",
    "Start a T3 Code agent that does a coding job the careful way with the superpowers skill. "
    "method build (the default): a short written plan, test-first implementation, proof that it "
    "works and a review of its own diff. method plan: design and plan only, then it stops for the "
    "user to approve. method debug: root-cause debugging of a bug or failing test before any fix. "
    "Returns at once; the agent works in the background.",
    {"task": ("string", "What to build, plan or debug, in the user's words with every detail and constraint "
                        "they gave"),
     "project": ("string", "The T3 Code project to work in, by name or folder"),
     "method": ("string", "Optional. build (the default), plan or debug"),
     "notes": ("string", "Optional. Anything else they gave: how to test it, what must not change"),
     "model": ("string", "Optional. Only when the user names a model for the agent, as they said it")},
    required=["task", "project"],
    approval="ask", risk=_agent_risk,
    keywords=["superpowers", "test first", "test-first", "tdd", "plan it first", "do it properly",
              "do it carefully", "root cause", "debug systematically"],
    guide="When the user wants a coding job done carefully or 'properly', planned before it is built, done "
    "test-first, or a bug traced to its root cause, or says to use superpowers, use dev_method: method "
    "plan when they want to see the plan first, debug for a bug, build otherwise. A quick or small change "
    "is still t3_start, and work that splits into independent parts is t3_team_start (with review=true "
    "when it should be reviewed).",
)
async def dev_method(args, ctx):
    task, project = _text(args, "task", 6000), _text(args, "project", 200)
    method = _text(args, "method", 20).lower() or "build"
    if method not in METHODS:
        return f"Error: method must be one of {', '.join(METHODS)}."
    if not task or not project:
        return "Error: say what to do and in which project."
    try:
        title = f"{method.capitalize()}: {task}"
        return await _start(project, method_brief(task, method, _text(args, "notes")), title,
                            _text(args, "model", 60), ctx.cfg)
    except RuntimeError as e:
        return f"Error: {e}"
