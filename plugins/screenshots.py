"""send_screenshots: pictures of the user's monitors, delivered to them as files.

look_at_screen lets her see the screens. This hands the pictures to the user
instead: every monitor is saved as a full-size PNG in
%LOCALAPPDATA%\\waifu\\screenshots (app/screenshots.py), or with combined all
the monitors are saved together as one PNG of the whole virtual screen, and
the files go to wherever they asked from:

    Discord   the bridge attaches them in the chat. It finds them from the
              "Screenshot saved:" lines at the top of the result, one per file,
              and only ever sends files from that folder (discord/src/bridge.rs,
              discord/bridge.mjs).
    the page  a card with the pictures, to enlarge or open the folder from
              (the "screenshots" event in web/app.js).

She is not shown the pictures herself: handing them over needs no model to
look at them, so nothing on the screens goes to a model provider.

A screen can show anything (messages, mail, a password manager), so the tool
asks every time, whatever auto-approve says, and the card says why. The
Discord bridge asks for this tool even with DISCORD_APPROVE_ALL=1.

"screenshot_keep" in config.json is how many files the folder keeps (300); the
oldest go first.
"""
import asyncio

from app import screenshots, toolkit


def _risk(args, ctx):
    where = ("they are posted to you in Discord" if ctx.origin
             else "they are saved on this PC and shown on Nova's page")
    return ("share private things that are on your screens right now, such as messages, "
            f"mail or passwords. Every monitor is captured as it is; {where}")


def _monitor(args):
    value = args.get("monitor")
    if value in (None, "", 0, "0"):
        return None
    return int(value)


def _combined(args):
    value = args.get("combined")
    return value is True or str(value).strip().lower() in ("true", "1", "yes")


@toolkit.tool(
    "send_screenshots",
    "Take a screenshot of every one of the user's monitors and give the pictures to "
    "the user as image files: one full-size PNG per monitor, saved on the PC and "
    "delivered where they asked (attached in Discord, or shown on your page). Use it "
    "when they want the screenshots themselves: 'send me a screenshot', 'screenshot "
    "my monitors', 'save a picture of my screens'. You do not see the pictures; to "
    "look at the screen yourself use look_at_screen instead. Set combined when they "
    "want one picture of all the monitors together instead of one each.",
    {"monitor": ("integer", "Optional. Only this monitor, counted from the left starting at 1. "
                            "Leave out for every monitor, which is the usual request"),
     "combined": ("boolean", "Optional. True for a single picture of all the monitors together, "
                             "side by side as they are arranged, instead of one picture per "
                             "monitor. Only when they ask for one combined, consolidated, "
                             "stitched or single screenshot of everything")},
    approval="always", risk=_risk,
    keywords=["screenshot", "screenshots", "screen shot", "screen shots", "screencap", "screen capture"],
    guide="When the user asks you to send, share, save or take screenshots of their "
    "monitors, use send_screenshots: it saves one PNG per monitor and delivers the "
    "files to them itself (as Discord attachments when they asked from Discord, on "
    "your page otherwise). When they ask for one consolidated, combined or stitched "
    "screenshot of all their monitors, or everything in a single picture, set "
    "combined to true: that saves and delivers one PNG of all the monitors together "
    "instead of one each. They are asked for their OK first because screens can show "
    "private things, so do not ask again yourself. Afterwards say in a sentence that "
    "the pictures are sent or on the page; never read out file names or paths, and "
    "do not describe what is in them, since you have not seen them. look_at_screen "
    "is for when you need to see the screen yourself.",
)
async def send_screenshots(args, ctx):
    try:
        only = _monitor(args)
    except (TypeError, ValueError):
        return "Error: monitor must be a whole number, counted from the left starting at 1."
    combined = _combined(args)
    if combined and only:
        return ("Error: combined is one picture of all the monitors together, so it cannot be "
                "limited to one monitor. Leave out monitor, or leave out combined.")
    remote = ctx.origin
    try:
        keep = int(ctx.cfg.get("screenshot_keep") or screenshots.KEEP)
    except (TypeError, ValueError):
        keep = screenshots.KEEP

    def work():
        shots = screenshots.save(screenshots.capture_combined() if combined else screenshots.capture(only))
        for shot in shots:
            shot["send"] = screenshots.for_discord(shot) if remote else shot["path"]
            if not remote:
                shot["thumb"] = screenshots.thumb(shot["image"])
        screenshots.prune(keep)
        return shots

    try:
        shots = await asyncio.to_thread(work)
    except ValueError as e:
        return f"Error: {e}."
    except Exception as e:
        return f"Error: could not take the screenshots ({type(e).__name__}: {e})."
    count = f"{len(shots)} screenshot{'s' if len(shots) != 1 else ''}"
    which = ("all the monitors together in one picture" if combined
             else f"monitor {only} only" if only else "one per monitor, leftmost first")
    listed = "; ".join(shot["label"] for shot in shots)

    if remote:
        lines = [f"Screenshot saved: {shot['send']}" for shot in shots]
        note = (f"Took {count} ({which}): {listed}. They are being posted to the user in "
                f"{remote} as attachments right now, so just say they are on the way. Do not "
                "read out file names or paths.")
        shrunk = [str(shot["index"]) for shot in shots if shot["send"] != shot["path"]]
        if shrunk and combined:
            note += (" The combined PNG was too big for a Discord attachment, so a JPEG copy is "
                     f"posted instead; the full PNG is on the PC in {screenshots.FOLDER}.")
        elif shrunk:
            note += (f" The PNG of monitor {', '.join(shrunk)} was too big for a Discord attachment, "
                     f"so a JPEG copy is posted instead; the full PNG is on the PC in {screenshots.FOLDER}.")
        return "\n".join(lines + [note])

    shown = await ctx.tell_page(
        type="screenshots", folder=str(screenshots.FOLDER),
        shots=[{"src": f"/api/screenshots/{shot['path'].name}", "name": shot["path"].name,
                "label": shot["label"], "thumb": shot["thumb"]} for shot in shots],
    )
    lines = [f"Saved on the PC: {shot['path']}" for shot in shots]
    note = (f"Took {count} ({which}): {listed}. Saved as PNG files in {screenshots.FOLDER}. "
            + ("They are on your page now, where the user can enlarge them or open the folder. "
               if shown else "No page is open to show them on, so tell the user which folder they are in. ")
            + "Do not read out file names.")
    return "\n".join(lines + [note])
