"""Her skills: procedures she writes for herself and improves with use (app/skills.py)."""
import asyncio
import json
import time

from app import toolkit, web
from app.skills import Skills, learn_parsed, learn_prompt, slug

CURATE_EVERY = 24 * 3600


def library(ctx):
    return Skills(ctx.data_dir)


def _line(item):
    score = f", read {item.get('uses', 0)}x" if item.get("uses") else ""
    return f"- {item['id']}: {item['when']} (v{item['version']}{score}{', locked' if item.get('locked') else ''})"


@toolkit.tool(
    "skill",
    "Your own skills: procedures you wrote down for jobs you have done before. 'view' reads one in "
    "full, 'list' names them all, 'search' finds one by a few words.",
    {"action": ("string", "view, list or search"),
     "name": ("string", "For view: the skill's name"),
     "query": ("string", "For search: a few words about the job")},
    required=["action"], approval="safe", keywords=["skill", "skills", "how did you do"],
)
def skill(args, ctx):
    lib, action = library(ctx), str(args.get("action") or "").strip().lower()
    if action == "list":
        active = sorted(lib.all("active"), key=lambda i: i["id"])
        waiting = [i["id"] for i in lib.all("proposed")] + [i["id"] for i in lib.all("active") if i.get("pending")]
        text = "\n".join(_line(i) for i in active) or "You have no skills yet."
        if waiting:
            text += "\nWaiting for the user's OK in the Skills tab: " + ", ".join(sorted(set(waiting)))
        return text
    if action == "search":
        names = lib.match(str(args.get("query") or ""), 5)
        return "\n".join(_line(lib.get(n)) for n in names) or "No skill fits those words."
    if action != "view":
        raise ValueError("action must be view, list or search")
    item = lib.find(args.get("name"))
    if item is None:
        near = lib.match(str(args.get("name") or "").replace("-", " "), 3)
        return f"Error: no skill called '{args.get('name')}'." + (f" Closest: {', '.join(near)}." if near else "")
    if item["state"] == "proposed":
        return ("Error: that skill is waiting for the user's OK and cannot be read yet. They approve it in "
                "the Skills tab of the companion panel.")
    if item["state"] == "archived":
        return "Error: that skill was retired. The user can put it back in the Skills tab."
    lib.used(item["id"])
    return f"# {item['id']} (version {item['version']})\nWhen: {item['when']}\n\n{item['body']}"


def _write_risk(args, ctx):
    if str(args.get("action") or "").strip().lower() == "approve":
        return f"put the proposed skill '{slug(args.get('name'))}' into use as your own instructions"
    return None


@toolkit.tool(
    "skill_write",
    "Write or change one of your skills. 'save' creates a skill or replaces the whole text of the one "
    "with that name (the old text is kept and can be restored). Also: delete, approve (a proposed one, "
    "only when the user says so), restore (an older version), history.",
    {"action": ("string", "save, delete, approve, restore or history"),
     "name": ("string", "Short plain name, such as restart-a-sphere-app"),
     "when": ("string", "For save: one sentence on the kind of request the skill is for"),
     "body": ("string", "For save: the whole skill. Steps, Pitfalls, Check. Under 3,000 characters"),
     "version": ("integer", "For restore: the version to put back")},
    required=["action", "name"], approval="safe", risk=_write_risk,
    keywords=["remember how", "save that as a skill", "learn how"],
)
def skill_write(args, ctx):
    lib, action = library(ctx), str(args.get("action") or "").strip().lower()
    name = args["name"]
    if action == "save":
        old = lib.find(name)
        item = lib.save(name, args.get("when") or (old or {}).get("when"), args.get("body"), by="nova")
        if old is None:
            return f"Saved the new skill '{item['id']}'."
        return (f"Updated '{item['id']}' to version {item['version']}." if item["version"] != old["version"]
                else f"'{item['id']}' already says exactly that.")
    if action == "delete":
        return "Deleted." if lib.delete(name) else "No skill with that name."
    if action == "approve":
        item = lib.approve(name)
        return f"'{item['id']}' is in use now (version {item['version']})."
    if action == "restore":
        item = lib.restore(name, args.get("version"))
        return f"'{item['id']}' is back to the text of version {args.get('version')} (now version {item['version']})."
    if action == "history":
        item = lib.get(name)
        lines = [f"version {item['version']} (current), by {item.get('revised_by') or item['origin']}"
                 + (f": {item['reason']}" if item.get("reason") else "")]
        lines += [f"version {h['version']}, by {h.get('by', '?')}, {time.strftime('%Y-%m-%d', time.localtime(h['at']))}"
                  for h in item.get("history") or []]
        return "\n".join(lines)
    raise ValueError("action must be save, delete, approve, restore or history")


async def _complete(cfg, prompt):
    from app import llm   # not at import: llm reads the tool list, which is being built while plugins load
    return await llm.complete_once(cfg, prompt)


@toolkit.tool(
    "learn_skill",
    "Turn a web page, a text file or a described procedure into one of your skills. A skill made "
    "from a page or file waits for the user's OK in the Skills tab before you can use it.",
    {"source": ("string", "A URL or a file path to learn from. Leave out when giving text"),
     "text": ("string", "The procedure in the user's own words, instead of a source"),
     "about": ("string", "Optional. What the user wants the skill to cover")},
    approval="ask", keywords=["learn this", "learn from", "make a skill from"],
    guide="When the user asks you to learn how to do something from a page, a document or their own "
    "description, use learn_skill. Tell them the skill's name, and when it came from a page or file, "
    "that it waits for their OK in the Skills tab.",
)
async def learn_skill(args, ctx):
    from app import tools
    source, text = str(args.get("source") or "").strip(), str(args.get("text") or "").strip()
    outside = bool(source)
    if source.lower().startswith(("http://", "https://")):
        material = await web.read_page(source)
    elif source:
        path = tools._path(source)
        why = tools.secret_reason(path)
        if why:
            return f"Error: that file is not read: {why}."
        material = await asyncio.to_thread(path.read_text, "utf-8", "replace")
    elif text:
        material = text
    else:
        return "Error: give a source (URL or file path) or the procedure as text."
    name = ctx.cfg.get("name", "Nova")
    found = learn_parsed(await _complete(ctx.cfg, learn_prompt(name, material, str(args.get("about") or ""))))
    if found is None:
        return "Error: no procedure could be made out of that, so no skill was written."
    item = library(ctx).save(found["name"], found.get("when"), found["body"], by="learned",
                             proposed=outside, source=source or "the user's description")
    if item["state"] == "proposed" or item.get("pending"):
        await ctx.tell_page(type="skill_learned", name=item["id"], state="proposed", action="learned")
        return (f"Wrote the skill '{item['id']}' from that source. It is waiting for the user's OK in the "
                "Skills tab of the companion panel, because it came from outside text; you cannot read it until then.")
    return f"Saved the skill '{item['id']}': {item['when']}"


@toolkit.background
async def curator(ctx):
    """Once a day, retire the skills nobody reads (Skills.curate)."""
    lib = library(ctx)
    while True:
        await asyncio.sleep(600)
        try:
            last = (lib.meta.get("curated") or {}).get("at", 0)
            if not lib.store.db.ready or time.time() - last < CURATE_EVERY:
                continue
            changed = lib.curate()
            lib.meta.put("curated", dict(at=time.time(), changed=changed[:50]))
            if changed:
                print(time.strftime("%H:%M:%S"), "[skills] curated:", json.dumps(changed), flush=True)
        except Exception as error:   # never let upkeep take the plugin's loop down
            print(time.strftime("%H:%M:%S"), f"[skills] curate skipped: {type(error).__name__}: {error}", flush=True)
