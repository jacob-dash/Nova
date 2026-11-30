"""Screenshots as files: one full-size PNG per monitor, or one PNG of all the
monitors together, for the user to keep.

This is the other half of look_at_screen. That one shrinks the screens for the
model to look at and saves nothing; this one saves what is on the monitors at
full size and hands the files to the user (plugins/screenshots.py), without
showing them to the model at all.

The files go in %LOCALAPPDATA%\\waifu\\screenshots, beside her other private
files and outside OneDrive: a screenshot can show anything, so it is not
synced anywhere. The page fetches them from /api/screenshots/<name>, which
serves that folder's own files only, and the Discord bridge attaches them
from there.
"""
import base64
import io
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image

FOLDER = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu" / "screenshots"
# The only names ever written here, and so the only ones served or deleted.
NAME = re.compile(r"screens-\d{8}-\d{6}-(\d{1,2}of\d{1,2}|all)(-discord)?\.(png|jpg)")
KEEP = 300                            # files kept; "screenshot_keep" in config.json overrides
DISCORD_BYTES = 9_500_000             # Discord takes 10 MB a file from an ordinary account
THUMB_EDGE = 220


def capture(only=None) -> list:
    """Every monitor as it looks right now, leftmost first, all taken in one go:
    [{"index", "total", "label", "image"}]. only: one monitor, counted from 1.
    Blocking; run in a thread."""
    import mss

    with mss.MSS() as screen:
        monitors = sorted(screen.monitors[1:], key=lambda m: (m["left"], m["top"]))
        total = len(monitors)
        if only is not None and not 1 <= only <= total:
            raise ValueError(f"there is no monitor {only}: there are {total}, counted from the left starting at 1")
        shots = []
        for index, mon in enumerate(monitors, 1):
            if only is not None and index != only:
                continue
            shot = screen.grab(mon)
            where = []
            if total > 1:
                where.append("leftmost" if index == 1 else "rightmost" if index == total else "middle")
            if mon.get("is_primary"):
                where.append("primary")
            where.append("portrait" if mon["height"] > mon["width"] else "landscape")
            shots.append({
                "index": index, "total": total,
                "label": f"Monitor {index} of {total} ({', '.join(where)}), {mon['width']}x{mon['height']}",
                "image": Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX"),
            })
    return shots


def capture_combined() -> list:
    """All the monitors together as one picture: the whole virtual screen, laid
    out as Windows arranges the monitors, in the same shape capture() returns
    (a list of one shot, "index" "all"). Where the monitors do not fill the
    rectangle (a portrait one beside landscape ones) the gap is black.
    Blocking; run in a thread."""
    import mss

    # Real pixels, not scaled ones: without this a scaled desktop reports
    # smaller virtual screen bounds and the picture is cut short. mss asks for
    # the same thing itself; this is so it does not depend on that.
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass                          # already set (the usual case), or not Windows
    with mss.MSS() as screen:
        whole = screen.monitors[0]    # the virtual screen: every monitor's bounds together
        total = len(screen.monitors) - 1
        shot = screen.grab(whole)
        what = f"All {total} monitors together" if total > 1 else "The whole screen"
        return [{
            "index": "all", "total": total,
            "label": f"{what} in one picture, {whole['width']}x{whole['height']}",
            "image": Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX"),
        }]


def save(shots, folder=None) -> list:
    """Write each shot as a PNG and note its "path" on it. Blocking."""
    folder = Path(folder or FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for shot in shots:
        part = "all" if shot["index"] == "all" else f"{shot['index']}of{shot['total']}"
        path = folder / f"screens-{stamp}-{part}.png"
        shot["image"].save(path, "PNG", compress_level=6)
        shot["path"] = path
    return shots


def for_discord(shot, limit=DISCORD_BYTES) -> Path:
    """The file to attach in Discord: the PNG when it fits, else a JPEG copy
    made beside it (full size first, then smaller until it fits). Blocking."""
    path = shot["path"]
    if path.stat().st_size <= limit:
        return path
    copy = path.with_name(path.stem + "-discord.jpg")
    img = shot["image"]
    for edge, quality in ((None, 92), (None, 82), (None, 70), (2560, 82), (1920, 80), (1280, 75)):
        small = img
        if edge and max(img.size) > edge:
            small = img.copy()
            small.thumbnail((edge, edge), Image.LANCZOS)
        small.save(copy, "JPEG", quality=quality, optimize=True)
        if copy.stat().st_size <= limit:
            break
    return copy


def thumb(image) -> str:
    """A small data URL of a shot, for the page."""
    small = image.copy()
    small.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.LANCZOS)
    out = io.BytesIO()
    small.save(out, "JPEG", quality=70, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def prune(keep=KEEP, folder=None) -> int:
    """Delete the oldest screenshots beyond the newest keep. Only files this
    module named are ever touched. Returns how many went."""
    folder = Path(folder or FOLDER)
    try:
        files = sorted((f for f in folder.iterdir() if f.is_file() and NAME.fullmatch(f.name)),
                       key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return 0
    gone = 0
    for old in files[max(1, int(keep)):]:
        try:
            old.unlink()
            gone += 1
        except OSError:
            pass
    return gone


def make_router():
    router = APIRouter(prefix="/api/screenshots")

    @router.get("/{name}")
    async def one(name: str):
        path = FOLDER / name
        if not NAME.fullmatch(name) or not path.is_file():
            return JSONResponse({"error": "no such screenshot"}, status_code=404)
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    @router.post("/open")
    async def open_folder():
        """Show the folder in Explorer. It is always this one folder."""
        FOLDER.mkdir(parents=True, exist_ok=True)
        os.startfile(FOLDER)
        return {"ok": True}

    return router
