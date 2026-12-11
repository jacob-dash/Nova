"""Show a coding agent the bug: screen recordings made with Clipy, handed to T3 Code.

    screen_recording    start, stop, cancel or check a take of one monitor (and the
                        mic). Started with a project, the finished take goes
                        straight to a new T3 Code thread in it.
    recording_to_agent  hand a finished take (the latest by default) to T3 Code.
    recording_import    turn a video file, YouTube or Loom link into the same kind
                        of folder, optionally for T3 Code too.

Everything stays on this PC (app/clipy.py): the CLI runs in --local mode, speech
is transcribed on this machine and no model provider is set. Takes are kept in
%LOCALAPPDATA%\\waifu\\recordings (the newest 40).

All three are in taint.ACTING: a turn that read outside text cannot start a
recording that later briefs a full-access agent, or brief one itself.
"""
import asyncio

from app import clipy, discord_outbox, t3, toolkit

LINK_HINT = ("youtube.com", "youtu.be", "loom.com")


def _flag(value, default: bool) -> bool:
    if value in (None, ""):
        return default
    return value is True or str(value).strip().lower() in ("true", "1", "yes", "on")


def _after(args) -> dict:
    return {k: str(args.get(k) or "").strip() for k in ("project", "request", "model")}


async def _send(cfg: dict, arec, after: dict, result: dict | None = None, title: str = "") -> str:
    """Start a T3 Code thread on a take; returns a sentence for her."""
    message = clipy.agent_brief(arec, after.get("request", ""), result)
    title = (title or "Fix what the recording shows")[:80]
    if after.get("model"):
        chosen = await asyncio.to_thread(t3.pick_model, after["model"], cfg)
        thread = await t3.start_job(after["project"], message, cfg, title=title,
                                    provider=chosen["provider"], model=chosen["slug"])
    else:
        thread = await t3.start_job(after["project"], message, cfg, title=title)
    return (f"Sent to a new T3 Code thread in {after['project']} (id {thread['threadId']}); "
            "the user hears on Discord when it finishes.")


def _finished(cfg: dict):
    async def on_finish(take: clipy.Take):
        result = take.result or {}
        if not result.get("ok"):
            take.handoff = f"the recording failed: {result.get('error') or 'no result'}"
        elif take.after.get("project"):
            take.handoff = await _send(cfg, result["arec"], take.after, result,
                                       title=take.after.get("request") or "")
        if take.stopped_by == "max":   # nobody is waiting on a tool call, so say so
            text = (f"**Screen recording stopped** at its {take.max_seconds // 60} minute limit. "
                    + (f"{clipy.summary(result)}. {take.handoff}" if result.get("ok") else take.handoff))
            discord_outbox.post(text.strip(), kind="clipy")
    return on_finish


def _recording_risk(args, ctx):
    """Starting a take records the screen and (by default) the microphone, and
    a project hands the take to a coding agent with full access: both are
    checked with the owner whatever auto-approve says. status and cancel are not."""
    action = str(args.get("action") or "").strip().lower()
    project = " ".join(str(args.get("project") or "").split())[:80]
    parts = []
    if action == "start":
        parts.append("record your screen" + ("" if _flag(args.get("mic"), True) is False else " and microphone"))
    if project and action in ("start", "stop"):
        parts.append(f"send the take to a coding agent with full access to this PC in {project}")
    return " and ".join(parts) or None


def _to_agent_risk(args, ctx):
    project = " ".join(str(args.get("project") or "").split())[:80]
    return f"start a coding agent with full access to this PC{' in ' + project if project else ''}"


def _status() -> str:
    take = clipy.current()
    if not take:
        return "No screen recording has been made since Nova started."
    if clipy.recording():
        where = f" It goes to T3 Code in {take.after['project']} when it stops." if take.after.get("project") else ""
        return (f"Recording {take.display}{' with the mic' if take.mic else ''} for {take.elapsed()} s "
                f"(stops by itself at {take.max_seconds // 60} min).{where}")
    return _report(take)


def _report(take: clipy.Take) -> str:
    result = take.result or {}
    if take.stopped_by == "cancel":
        return "The recording was thrown away."
    if not result.get("ok"):
        return f"Error: the recording failed: {result.get('error') or 'no result'}. Log: {take.log}"
    lines = [f"Recording saved: {result['arec']}", f"Take: {clipy.summary(result)}."]
    if take.handoff:
        lines.append(take.handoff)
    else:
        lines.append("To have an agent fix what it shows, use recording_to_agent with a project.")
    return "\n".join(lines)


@toolkit.tool(
    "screen_recording",
    "Record one of the user's monitors (and their microphone) with Clipy while they show "
    "a bug or a change they want and talk it through, then turn the take into a folder a "
    "coding agent can read: transcript, key moments and a screenshot of each. Everything "
    "stays on this PC. action start begins it and returns at once; stop ends it and waits "
    "until it is built; cancel throws it away; status says what is going on. Give a "
    "project (a T3 Code project) at start or stop and the finished take goes to a new T3 "
    "Code thread there that fixes what was shown.",
    {"action": ("string", "start, stop, cancel or status"),
     "display": ("string", "Optional, for start. 'main' (the default), or a number from 1 in the order "
                           "status lists them, or display:N"),
     "mic": ("boolean", "Optional, for start. Record the microphone too (default true). False only when "
                        "they say not to"),
     "max_minutes": ("integer", "Optional, for start. Stops by itself after this many minutes "
                                "(default 10, at most 30)"),
     "project": ("string", "Optional. The T3 Code project the finished take is sent to for fixing, "
                           "as they name it. Leave out to only save the take"),
     "request": ("string", "Optional. What the agent should do with it, in the user's words, such as "
                           "'fix the login bug I show'. Leave out for 'fix what I show'"),
     "model": ("string", "Optional. Only when the user names a model for the agent, as they said it")},
    required=["action"],
    approval="ask", risk=_recording_risk,
    keywords=["record my screen", "screen recording", "record the bug", "clipy", "show you the bug",
              "record this", "stop recording", "stop the recording"],
    guide="When the user wants to show a bug or a change on screen rather than type it ('record "
    "my screen', 'let me show you the bug', 'record this for the agent'), use screen_recording "
    "with action start, and a project when they say which app it is for. Tell them in one "
    "sentence that it is recording and to say stop when done. When they say stop or done, call "
    "it with action stop (and the project if they name it only now). It records only the chosen "
    "monitor; never read out paths.",
)
async def screen_recording(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    try:
        if action == "status":
            text = _status()
            if not clipy.recording():
                screens = await asyncio.to_thread(clipy.displays, ctx.cfg)
                text += f"\nMonitors: {clipy.describe_displays(screens)}."
            return text
        if action in ("stop", "cancel"):
            take = clipy.current()
            if not take or not clipy.recording():
                return "Nothing is recording right now.\n" + _status()
            after = _after(args)
            if after["project"]:
                take.after = after
            take = await clipy.stop(cancel=action == "cancel")
            return _report(take)
        if action != "start":
            return "Error: action must be start, stop, cancel or status."
        if clipy.recording():
            return "Error: a recording is already running. " + _status()
        screens = await asyncio.to_thread(clipy.displays, ctx.cfg)
        display = clipy.pick_display(args.get("display"), screens)
        try:
            minutes = int(args.get("max_minutes") or clipy.DEFAULT_MAX // 60)
        except (TypeError, ValueError):
            return "Error: max_minutes must be a whole number."
        seconds = max(1, min(minutes * 60, clipy.LONGEST))
        mic = _flag(args.get("mic"), True)
        take = await clipy.start(ctx.cfg, display, mic, seconds, _after(args), on_finish=_finished(ctx.cfg))
    except (RuntimeError, ValueError, FileNotFoundError) as e:
        return f"Error: {e}."
    where = f" When it stops it goes to T3 Code in {take.after['project']}." if take.after.get("project") else ""
    return (f"Recording {display}{' and the mic' if mic else ''} now (stops by itself after "
            f"{seconds // 60} min).{where} Say stop when you are done.")


@toolkit.tool(
    "recording_to_agent",
    "Hand a finished Clipy screen recording to a new T3 Code thread, which reads the "
    "transcript and screenshots and fixes what the user showed. The latest take by default.",
    {"project": ("string", "The T3 Code project, as the user names it"),
     "request": ("string", "Optional. What the agent should do, in the user's words. Leave out for "
                           "'fix what the recording shows'"),
     "recording": ("string", "Optional. A recording.arec path or its folder. Leave out for the latest take"),
     "model": ("string", "Optional. Only when the user names a model, as they said it")},
    required=["project"],
    approval="ask", risk=_to_agent_risk,
    keywords=["send the recording", "give the recording", "recording to"],
)
async def recording_to_agent(args, ctx):
    if clipy.recording():
        return "Error: a recording is still running; stop it first (screen_recording with action stop)."
    try:
        arec = clipy.resolve(args.get("recording") or "latest")
        return await _send(ctx.cfg, arec, _after(args), title=str(args.get("request") or ""))
    except (RuntimeError, FileNotFoundError) as e:
        return f"Error: {e}."


@toolkit.tool(
    "recording_import",
    "Turn a video into the folder a coding agent reads (transcript, key moments, "
    "screenshots) with Clipy: a video file on this PC is transcribed here, a YouTube or "
    "Loom link uses its captions. With a project it then goes to a new T3 Code thread.",
    {"source": ("string", "A video file path, or a YouTube or Loom link"),
     "title": ("string", "Optional. A title for it"),
     "project": ("string", "Optional. The T3 Code project to send it to"),
     "request": ("string", "Optional, with project. What the agent should do with it"),
     "model": ("string", "Optional. Only when the user names a model, as they said it")},
    required=["source"],
    approval="ask",
    keywords=["loom", "import the video", "this video to"],
)
async def recording_import(args, ctx):
    source = str(args.get("source") or "").strip().strip('"')
    if not source:
        return "Error: give a video file or a YouTube or Loom link."
    if source.startswith("-"):
        return "Error: give a video file or a YouTube or Loom link."   # the CLI would read it as an option
    if source.lower().startswith("http"):
        from urllib.parse import urlsplit
        try:
            host = (urlsplit(source).hostname or "").lower()
        except ValueError:
            host = ""
        if not any(host == h or host.endswith("." + h) for h in LINK_HINT):
            return "Error: only YouTube and Loom links can be imported; download other videos first."
    try:
        result = await clipy.import_video(ctx.cfg, source, str(args.get("title") or ""))
    except (RuntimeError, TimeoutError) as e:
        return f"Error: {e}."
    except Exception as e:
        return f"Error: {type(e).__name__}: {e}."
    arec = result.get("arec") or result.get("bundlePath")
    if not result.get("ok", True) or not arec:
        return f"Error: Clipy could not import it: {result.get('error') or 'no result'}."
    lines = [f"Recording saved: {arec}"]
    after = _after(args)
    if after["project"]:
        try:
            lines.append(await _send(ctx.cfg, arec, after, title=str(args.get("title") or "")))
        except (RuntimeError, FileNotFoundError) as e:
            lines.append(f"Error sending it to T3 Code: {e}.")
    return "\n".join(lines)
