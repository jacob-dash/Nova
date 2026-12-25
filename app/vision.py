"""Her eyes: pictures the user shares and screenshots of their monitors.

An image is passed around as {"media_type", "data" (base64), "label" (optional
caption), "thumb" (small data URL for the page)}. Every image is shrunk before
it reaches the model, because image cost grows with pixel area. Raw image data
is never written to the memory database; only a short note is (see note_for).
"""
import base64
import io

from PIL import Image, ImageOps

MAX_EDGE = 1568           # longest side sent to the model; "image_max_edge" in config.json overrides
THUMB_EDGE = 220          # longest side of the thumbnail shown on the page
MAX_IMAGES = 6            # per message
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
KEEP_IMAGE_ROWS = 2       # how many image-bearing messages stay visible to her
Image.MAX_IMAGE_PIXELS = 80_000_000


def _jpeg(img, edge, quality) -> str:
    """img, shrunk in place to fit edge (it only ever shrinks), as a base64 JPEG."""
    img.thumbnail((edge, edge), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=True)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _pack(img, cfg, label="") -> dict:
    """Any picture -> a model-sized JPEG plus a thumbnail."""
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):          # flatten transparency onto white
        img = img.convert("RGBA")
        flat = Image.new("RGB", img.size, "white")
        flat.paste(img, mask=img.split()[-1])
        img = flat
    else:
        img = img.convert("RGB")
    # img is a copy of our own by now. It is shrunk once, to the model's size,
    # and the thumbnail is made from that instead of from the full picture again.
    data = _jpeg(img, int(cfg.get("image_max_edge") or MAX_EDGE), 85)
    return {
        "media_type": "image/jpeg",
        "data": data,
        "label": label,
        "thumb": "data:image/jpeg;base64," + _jpeg(img, THUMB_EDGE, 70),
    }


def from_upload(items, cfg) -> list:
    """Pictures sent by the page ([{"data": base64 or data URL}, ...]), decoded,
    checked to be real images and shrunk. Raises ValueError on anything else."""
    if not isinstance(items, list):
        raise ValueError("images must be a list")
    images = []
    for item in items[:MAX_IMAGES]:
        data = str((item or {}).get("data", "")) if isinstance(item, dict) else ""
        data = data.partition(",")[2] if data.startswith("data:") else data
        if not data or len(data) > MAX_UPLOAD_BYTES * 4 // 3:
            raise ValueError("that image is empty or too large")
        try:
            img = Image.open(io.BytesIO(base64.b64decode(data)))
            img.load()
        except Exception:
            raise ValueError("that file is not an image she can read") from None
        images.append(_pack(img, cfg))
    return images


def from_scan(data, cfg, label) -> dict:
    """A scanned page of a shared file (app/documents.py), already a JPEG of our own making."""
    img = Image.open(io.BytesIO(base64.b64decode(data)))
    img.load()
    return _pack(img, cfg, label)


def capture_screens(cfg) -> list:
    """One screenshot per monitor, ordered left to right. Blocking; run in a thread."""
    import mss

    with mss.MSS() as screen:
        monitors = sorted(screen.monitors[1:], key=lambda m: (m["left"], m["top"]))
        images = []
        for index, mon in enumerate(monitors):
            shot = screen.grab(mon)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            where = []
            if len(monitors) > 1:
                if index == 0:
                    where.append("leftmost")
                elif index == len(monitors) - 1:
                    where.append("rightmost")
                else:
                    where.append("middle")
            if mon.get("is_primary"):
                where.append("primary")
            where.append("portrait" if mon["height"] > mon["width"] else "landscape")
            label = (
                f"Monitor {index + 1} of {len(monitors)} ({', '.join(where)}), "
                f"{mon['width']}x{mon['height']} pixels:"
            )
            images.append(_pack(img, cfg, label))
    return images


def note_for(images, screens=False) -> str:
    """The only trace of an image kept in long-term memory."""
    n = len(images)
    if screens:
        return f"[user shared a screenshot of each of their {n} monitors]" if n > 1 else "[user shared a screenshot of their screen]"
    return "[user shared an image]" if n == 1 else f"[user shared {n} images]"


def image_blocks(images) -> list:
    """Anthropic content blocks: each image, preceded by its caption if it has one."""
    blocks = []
    for img in images or []:
        if img.get("label"):
            blocks.append({"type": "text", "text": img["label"]})
        blocks.append({
            "type": "image",
            "source": {"type": "base64", "media_type": img["media_type"], "data": img["data"]},
        })
    return blocks


def thumbs(images) -> list:
    return [{"src": i["thumb"], "label": i.get("label", "")} for i in images]


class Recent:
    """Images of the last few messages, held in memory only so she can still see
    them for follow-up questions. Gone on restart; never stored."""

    def __init__(self):
        self.by_row = {}

    def add(self, row_id, images):
        self.by_row[row_id] = images
        for old in sorted(self.by_row)[:-KEEP_IMAGE_ROWS]:
            del self.by_row[old]

    def for_rows(self, rows) -> dict:
        ids = {row_id for row_id, _ in rows}
        return {r: imgs for r, imgs in self.by_row.items() if r in ids}
