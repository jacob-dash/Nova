"""Checkpoints: the file as it was, kept each time her write_file tool is about to replace it.

write_file overwrites without a trace. Before it does, the old content (or the fact that there was
no file) is put in data/checkpoints/<id>/, and the undo_file tool can list those and put one back.
Putting one back checkpoints the current file first, so an undo can itself be undone.

Only what write_file changes is covered. PowerShell and coding agents are not: agents work in git.
The newest 300 are kept, and nothing over 5 MB is copied (the write still happens, unrecorded).
"""
import json
import shutil
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 5 * 1024 * 1024
KEEP = 300


def folder(data_dir=None) -> Path:
    return Path(data_dir or ROOT / "data") / "checkpoints"


def save(path, data_dir=None, why="write_file"):
    """Keep the file as it is now. Returns the checkpoint id, or None when nothing was kept."""
    path, base = Path(path), folder(data_dir)
    try:
        existed = path.is_file()
        if path.exists() and not existed:
            return None   # a folder: write_file will fail by itself
        size = path.stat().st_size if existed else 0
        if size > MAX_BYTES:
            return None
        ident = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}"
        spot = base / ident
        spot.mkdir(parents=True)
        if existed:
            shutil.copyfile(path, spot / "content")
        (spot / "meta.json").write_text(json.dumps(
            dict(id=ident, path=str(path), at=time.time(), existed=existed, size=size, why=why)), encoding="utf-8")
        _prune(base)
        return ident
    except OSError:
        return None   # a checkpoint that cannot be kept never stops the write


def _prune(base):
    spots = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name)
    for old in spots[:-KEEP]:
        shutil.rmtree(old, ignore_errors=True)


def listing(data_dir=None, path=None, limit=20):
    """Newest first. path narrows it to one file (any part of the path matches)."""
    base, out = folder(data_dir), []
    if not base.is_dir():
        return out
    want = str(path or "").replace("/", "\\").lower()
    for spot in sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        try:
            meta = json.loads((spot / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if want and want not in str(meta.get("path", "")).lower():
            continue
        out.append(meta)
        if len(out) >= limit:
            break
    return out


def restore(ident, data_dir=None, refuse=None):
    """Put a checkpoint back. refuse(path) may name a reason not to write there (tools.write_refusal).
    Returns a sentence saying what was done. Raises ValueError for an unknown id."""
    spot = folder(data_dir) / str(ident).strip()
    try:
        meta = json.loads((spot / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"No checkpoint '{ident}'") from None
    path = Path(meta["path"])
    why = refuse(path) if refuse else None
    if why:
        return f"Not restored: {why}."
    kept = save(path, data_dir, why="undo_file")
    if meta["existed"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(spot / "content", path)
        done = f"Put {path} back as it was at {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(meta['at']))}"
    else:
        path.unlink(missing_ok=True)
        done = f"Removed {path}, which did not exist before that write"
    return done + (f". The version just replaced is checkpoint {kept}." if kept else ".")
