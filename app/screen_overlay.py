"""A floating note on the primary monitor: a rounded, shadowed panel over whatever is open.

Not a message box: it has no title bar, no button and no taskbar entry, it never takes the keyboard
(WS_EX_NOACTIVATE, and it refuses activation on a click), and it goes away on a click or when its
time is up. A new note replaces the one showing.

Three parts, so that everything but the window itself can be tested without a screen:

  plan(args)                 the checked request: text, heading, seconds
  place(size, work, scale)   where the panel goes in the primary monitor's work area
  render(spec, scale, room)  the panel as a picture (Pillow), shadow included

show(args) is what the tool calls: it starts `python -m app.screen_overlay` as a child, which draws
the picture into a per-pixel-alpha layered window, and returns as soon as the note is up. The child
ends by itself, so nothing waits on it.

show_reply(text) is the same panel for her replies when "Silent replies" is ticked under the gear
on her page: wider, with room for more, at the same top centre of the main screen.
"""
import json
import math
import re
import subprocess
import sys
import threading
import time

MAX_TEXT = 600
MAX_HEADING = 60
MIN_SECONDS, MAX_SECONDS = 1, 600
MAX_LINES = 12
WINDOW_CLASS = "NovaScreenNote"

# The warm panel palette her sites share.
PANEL, LINE, INK, MUTED, ACCENT = "#22211e", "#3a3834", "#ece8e1", "#b8b2a8", "#d97757"
WIDTH, PAD, RADIUS, MARGIN = 440, 20, 14, 28          # at 100 % scaling; multiplied by the monitor's
SHADOW, SHADOW_DROP = 22, 8
FADE_IN_MS, FADE_OUT_MS, SLIDE = 170, 220, 14
# A reply shown instead of spoken: more of it fits, and it stays 20 s (or until clicked away).
REPLY_TEXT, REPLY_WIDTH, REPLY_LINES, REPLY_SECONDS = 1500, 620, 22, 20.0
REPLY_REPEAT_SECONDS = 5      # the same reply from a second open page of hers is not shown twice

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁦-⁩]")
_children = []


# ---------------------------------------------------------------- the request ----
def _clean(value, limit, lines=True):
    text = _CONTROL.sub("", str(value or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))
    if not lines:
        text = " ".join(text.split())
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def reading_seconds(text, most=30) -> float:
    """Long enough to read it: 6 s for a line, more for more words, 30 s at most."""
    return float(min(most, max(6, round(3 + len(text.split()) * 0.45))))


def plan(args, reply=False) -> dict:
    """The request, checked. Raises ValueError with words for her to read.
    reply: one of her replies (show_reply), not a note she was asked for; never set from tool args."""
    args = args if isinstance(args, dict) else {}
    text = _clean(args.get("text"), REPLY_TEXT if reply else MAX_TEXT)
    if reply:
        if not text:
            raise ValueError("There is nothing to show: give the text")
        return dict(text=text, heading="", seconds=REPLY_SECONDS, reply=True)
    if not text:
        raise ValueError("There is nothing to show: give the text")
    heading = _clean(args.get("title"), MAX_HEADING, lines=False)
    given = args.get("seconds")
    if given in (None, ""):
        seconds = reading_seconds(text)
    else:
        try:
            seconds = float(given)
        except (TypeError, ValueError):
            raise ValueError("seconds must be a number") from None
        if not math.isfinite(seconds) or not MIN_SECONDS <= seconds <= MAX_SECONDS:
            raise ValueError(f"seconds must be {MIN_SECONDS} to {MAX_SECONDS}")
    return dict(text=text, heading=heading, seconds=seconds)


# ------------------------------------------------------------------ the place ----
def place(size, work, scale=1.0) -> tuple:
    """Top centre of the work area (left, top, right, bottom), a margin below its top edge. Notes and
    replies alike. The picture's shadow border may hang over the margin, never over the work area's
    edge."""
    width, height = size
    left, top, right, bottom = work
    x = left + (right - left - width) // 2
    y = top + round(MARGIN * scale) - round((SHADOW - SHADOW_DROP) * scale)
    x = max(left, min(x, right - width))
    y = max(top, min(y, bottom - height))
    return x, y


# ---------------------------------------------------------------- the picture ----
def _fonts(scale):
    from PIL import ImageFont

    def font(names, size):
        for name in names:
            try:
                return ImageFont.truetype(name, max(8, round(size * scale)))
            except OSError:
                continue
        return ImageFont.load_default()
    return (font(("seguisb.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"), 11.5),
            font(("seguisb.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"), 16),
            font(("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"), 15))


def wrap(text, font, width, limit=MAX_LINES) -> list:
    """The text as lines no wider than width pixels; a word too long for a line is cut across lines."""
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split(" "):
            trial = f"{line} {word}" if line else word
            if font.getlength(trial) <= width:
                line = trial
                continue
            if line:
                lines.append(line)
            while font.getlength(word) > width and len(word) > 1:
                cut = len(word) - 1
                while cut > 1 and font.getlength(word[:cut]) > width:
                    cut -= 1
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    if len(lines) > limit:
        last = lines[limit - 1]
        while last and font.getlength(last + "…") > width:
            last = last[:-1]
        lines = lines[:limit - 1] + [last.rstrip() + "…"]
    return lines


def render(spec, scale=1.0, room=None):
    """The note as an RGBA picture: transparent border wide enough for the shadow, then the panel.
    room is the widest the picture may be (the work area's width)."""
    from PIL import Image, ImageDraw, ImageFilter
    s = float(scale)
    px = lambda n: round(n * s)   # noqa: E731
    border = px(SHADOW)
    reply = bool(spec.get("reply"))
    width = px(REPLY_WIDTH if reply else WIDTH)
    if room:
        width = max(px(160), min(width, int(room) - 2 * border))
    label_font, heading_font, body_font = _fonts(s)
    inner = width - 2 * px(PAD) - px(14)        # room beside the accent bar
    heading = wrap(spec["heading"], heading_font, inner, 2) if spec.get("heading") else []
    body = wrap(spec["text"], body_font, inner, REPLY_LINES if reply else MAX_LINES)
    label_h, heading_h, body_h = px(16), px(23), px(22)
    height = px(PAD) + label_h + px(6) + len(heading) * heading_h + (px(3) if heading else 0) + len(body) * body_h + px(PAD)

    canvas = Image.new("RGBA", (width + 2 * border, height + 2 * border), (0, 0, 0, 0))
    shadow = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (border, border + px(SHADOW_DROP), border + width, border + height + px(SHADOW_DROP) - px(4)), px(RADIUS), fill=150)
    shadow = shadow.filter(ImageFilter.GaussianBlur(border / 2.2))
    canvas.putalpha(shadow)

    # The panel is drawn four times the size and scaled down, which is what smooths its corners.
    big = 4
    panel = Image.new("RGBA", (width * big, height * big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, width * big - 1, height * big - 1), px(RADIUS) * big, fill=PANEL, outline=LINE,
                           width=max(1, round(s)) * big)
    bar_left, bar_top = px(PAD) * big, (px(PAD) + px(3)) * big
    draw.rounded_rectangle((bar_left, bar_top, bar_left + px(3) * big, (height - px(PAD) - px(3)) * big), px(2) * big, fill=ACCENT)
    panel = panel.resize((width, height), Image.LANCZOS)
    canvas.alpha_composite(panel, (border, border))

    draw = ImageDraw.Draw(canvas)
    x, y = border + px(PAD) + px(14), border + px(PAD)
    # Always signed, whatever the heading says: a note cannot pass for a Windows or browser message.
    draw.text((x, y), "NOVA", font=label_font, fill=ACCENT)
    y += label_h + px(6)
    for line in heading:
        draw.text((x, y), line, font=heading_font, fill=INK)
        y += heading_h
    y += px(3) if heading else 0
    for line in body:
        draw.text((x, y), line, font=body_font, fill=INK if not heading else MUTED)
        y += body_h
    return canvas


def premultiplied(picture) -> bytes:
    """The picture's pixels as Windows wants them for a layered window: BGRA, colour times alpha."""
    return picture.convert("RGBa").tobytes("raw", "BGRa")


# --------------------------------------------------------------- what she calls ----
_last_reply = {"text": None, "at": 0.0}
_reply_lock = threading.Lock()


def show_reply(text, spawn=subprocess.Popen, wait=8.0, clock=time.monotonic):
    """One of her replies at the top centre of the main screen, instead of spoken. Every open page of hers
    asks for it, so the same words asked for again within a few seconds are not shown a second time.
    True if a note went up, False if it was that repeat."""
    spec = plan({"text": text}, reply=True)
    with _reply_lock:                # two pages ask at the same moment: one note
        now = clock()
        if spec["text"] == _last_reply["text"] and now - _last_reply["at"] < REPLY_REPEAT_SECONDS:
            return False
        _launch(spec, spawn, wait)
        _last_reply.update(text=spec["text"], at=now)
        return True


def show(args, spawn=subprocess.Popen, wait=8.0):
    """Put the note up and come back once it is showing. The child ends by itself."""
    spec = plan(args)
    _launch(spec, spawn, wait)
    return f"The note is on the main screen. It clears after {spec['seconds']:g} s or on a click."


def _launch(spec, spawn, wait):
    _children[:] = [child for child in _children if child.poll() is None]
    child = spawn([sys.executable, "-m", "app.screen_overlay"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    child.stdin.write(json.dumps(spec))
    child.stdin.close()
    # The child says "shown" once the window is up, or its error and ends: either way one short read.
    began, shown, said = time.monotonic(), False, []
    while not shown and time.monotonic() - began < wait:
        line = child.stdout.readline()
        if not line:
            break
        shown = line.strip() == "shown"
        said.append(line)
    if not shown:
        if child.poll() is None:
            child.kill()
        raise RuntimeError("The note could not be shown: " + ("".join(said).strip()[-300:] or "the window did not open"))
    child.stdout.close()
    _children.append(child)


# ------------------------------------------------------------------ the window ----
def main():
    import ctypes
    from ctypes import wintypes

    spec = json.loads(sys.stdin.read())
    user, gdi, kernel = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.kernel32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (OSError, AttributeError):
        pass

    LRESULT, WPARAM, LPARAM = ctypes.c_ssize_t, ctypes.c_size_t, ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

    class WNDCLASS(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_byte)]

    user.DefWindowProcW.restype = LRESULT
    user.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user.CreateWindowExW.restype = wintypes.HWND
    user.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HANDLE,
                                     wintypes.HINSTANCE, wintypes.LPVOID]
    user.FindWindowExW.restype = wintypes.HWND
    user.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user.LoadCursorW.restype = wintypes.HANDLE
    user.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPVOID]
    user.GetDC.restype = wintypes.HDC
    user.GetDC.argtypes = [wintypes.HWND]
    user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
    user.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user.DestroyWindow.argtypes = [wintypes.HWND]
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                         ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                         wintypes.DWORD, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
    user.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT]
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi.CreateDIBSection.restype = wintypes.HANDLE
    gdi.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                     wintypes.HANDLE, wintypes.DWORD]
    gdi.SelectObject.restype = wintypes.HANDLE
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    kernel.GetModuleHandleW.restype = wintypes.HINSTANCE
    kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

    # The primary monitor's work area (the screen less the taskbar), in real pixels, and its scaling.
    work = wintypes.RECT()
    user.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)
    try:
        scale = max(1.0, user.GetDpiForSystem() / 96)
    except AttributeError:
        scale = 1.0
    picture = render(spec, scale, room=work.right - work.left)
    width, height = picture.size
    left, top = place((width, height), (work.left, work.top, work.right, work.bottom), scale)
    slide = round(SLIDE * scale)

    state = dict(phase="in", began=time.monotonic(), shown_at=0.0, alpha=0)

    def paint(alpha, lift):
        blend = BLENDFUNCTION(0, 0, max(0, min(255, int(alpha))), 1)
        user.UpdateLayeredWindow(hwnd, screen, ctypes.byref(wintypes.POINT(left, top - lift)),
                                 ctypes.byref(wintypes.SIZE(width, height)), memory,
                                 ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), 2)
        state["alpha"] = alpha

    def leave():
        if state["phase"] != "out":
            state.update(phase="out", began=time.monotonic(), from_alpha=state["alpha"])

    def step():
        now = time.monotonic()
        if state["phase"] == "in":
            t = min(1.0, (now - state["began"]) * 1000 / FADE_IN_MS)
            eased = 1 - (1 - t) ** 3
            paint(255 * eased, round(slide * (1 - eased)))
            if t >= 1:
                state.update(phase="up", shown_at=now)
        elif state["phase"] == "up":
            if now - state["shown_at"] >= spec["seconds"]:
                leave()
        else:
            t = min(1.0, (now - state["began"]) * 1000 / FADE_OUT_MS)
            paint(state.get("from_alpha", 255) * (1 - t), round(slide * t * 0.6))
            if t >= 1:
                user.DestroyWindow(hwnd)

    def handle(window, message, wparam, lparam):
        if message == 0x0021:                      # WM_MOUSEACTIVATE: a click never makes this the active window
            return 3                               # MA_NOACTIVATE
        if message in (0x0202, 0x0205, 0x0208):    # a mouse button let go on it: left, right or middle
            leave()
            return 0
        if message == 0x0113:                      # WM_TIMER
            step()
            return 0
        if message == 0x0010:                      # WM_CLOSE: a newer note is taking its place
            user.DestroyWindow(window)
            return 0
        if message == 0x0002:                      # WM_DESTROY
            user.PostQuitMessage(0)
            return 0
        return user.DefWindowProcW(window, message, wparam, lparam)

    proc = WNDPROC(handle)
    instance = kernel.GetModuleHandleW(None)
    # The note showing now, if any, makes way. Looked up before this one exists.
    older, found = [], user.FindWindowExW(None, None, WINDOW_CLASS, None)
    while found:
        older.append(found)
        found = user.FindWindowExW(None, found, WINDOW_CLASS, None)
    window_class = WNDCLASS(0, proc, 0, 0, instance, None, user.LoadCursorW(None, 32649), None, None, WINDOW_CLASS)
    if not user.RegisterClassW(ctypes.byref(window_class)):
        raise OSError("the window class could not be registered")
    # Layered (per-pixel alpha), topmost, never activated, and no taskbar button.
    hwnd = user.CreateWindowExW(0x00080000 | 0x00000008 | 0x08000000 | 0x00000080, WINDOW_CLASS, "Nova note",
                                0x80000000, left, top, width, height, None, None, instance, None)
    if not hwnd:
        raise OSError("the window could not be made")

    screen = user.GetDC(None)
    memory = gdi.CreateCompatibleDC(screen)
    header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    bitmap = gdi.CreateDIBSection(screen, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    if not bitmap or not bits:
        raise OSError("the picture could not be handed to Windows")
    pixels = premultiplied(picture)
    ctypes.memmove(bits, pixels, len(pixels))
    gdi.SelectObject(memory, bitmap)

    for window in older:
        user.PostMessageW(window, 0x0010, 0, 0)
    paint(0, slide)
    user.ShowWindow(hwnd, 4)                       # SW_SHOWNOACTIVATE
    user.SetTimer(hwnd, 1, 15, None)
    print("shown", flush=True)

    message = wintypes.MSG()
    while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        user.TranslateMessage(ctypes.byref(message))
        user.DispatchMessageW(ctypes.byref(message))
    user.ReleaseDC(None, screen)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:   # the parent reads this line as the reason
        print(f"{type(error).__name__}: {error}", flush=True)
        sys.exit(1)
