"""A running view of the desktop that costs nothing while nothing happens.

The live desktop loop (app/live_control.py, plugins/desktop_live.py) watches one
monitor or one window while Nova works in it. Three parts, none of which knows
about Windows or the model, so all of it is tested with made-up pictures:

    Frame     one capture: the full-size picture, where it sits on the desktop,
              and a small grey copy that captures are compared by. The picture
              the model gets (shrunk to "max_edge") is only made when a frame
              is actually sent.
    Watcher   captures at a set rate and notes when the picture last changed.
              A capture that matches the one before it is counted and dropped:
              it never reaches the model, so it costs no tokens. Areas that
              keep moving by themselves (a video, a ticker, a wall of prices)
              are learned from the captures taken while she is not acting,
              and left out of the comparison until they have held still for a
              few seconds, so a desktop with live content on it still settles
              and still dedupes. What she changes herself is never learned.
    Budget    what the frames sent to the model cost, counted over the last
              minute and over the whole task, against the caps in config.json.
              A frame that would pass a cap is not sent.

Tokens are an estimate: a picture costs about width x height / 750 tokens
("pixels_per_token"), which is Anthropic's published rule of thumb. The price is
the input price of the model that does her tool turns (plugins/desktop_live.py
looks it up). A frame stays in the conversation for the rest of the turn, where
later rounds read it again from the prompt cache at a fraction of that price;
that part is not counted here.
"""
import math
import threading
import time
from collections import deque

from PIL import Image, ImageChops

COMPARE_EDGE = 640        # longest side of the grey copy frames are compared by
PIXEL_STEP = 12           # a grey level has to move this far (of 255) to count as changed
MIN_PIXELS = 3            # and this many pixels of the grey copy have to
PIXELS_PER_TOKEN = 750
# Restless areas, in blocks of BLOCK x BLOCK pixels of the grey copy (live content changes in the same
# places, not the same pixels). A block's heat rises by HEAT_STEP with every capture it changed in
# and falls by a sixteenth with every capture it did not; at HEAT_RESTLESS (two changes within about
# five seconds) it stops counting, and it counts again after five to ten still seconds.
BLOCK = 16
HEAT_STEP, HEAT_RESTLESS = 64, 100
_HEAT_UP = [min(255, p + HEAT_STEP) for p in range(256)]
_HEAT_DOWN = [p * 15 // 16 for p in range(256)]
_ANY = [255 if p else 0 for p in range(256)]
_IS_RESTLESS = [255 if p >= HEAT_RESTLESS else 0 for p in range(256)]
_MOVED = [255 if p >= PIXEL_STEP else 0 for p in range(256)]

DEFAULTS = {
    "fps": 2.0,                  # captures a second while a session is on
    "max_edge": 1280,            # longest side of a frame sent to the model
    "tokens_per_minute": 30000,  # frame tokens in any 60 s (about 24 frames at 1280: more than work needs)
    "usd_per_minute": 0.10,      # the same in money, at the tool model's input price
    "usd_per_task": 1.00,        # frame cost of one session, start to stop
    "max_minutes": 15,           # a session ends by itself after this long
    "max_steps": 12,             # steps in one batch
    "max_rounds": 40,            # model rounds in one turn while a session is on
    "settle_quiet": 0.35,        # the screen counts as settled after this long without a change
    "settle_max": 2.5,           # and is not waited on for longer than this after a step
    "idle_seconds": 90,          # the watcher sleeps when no call came for this long
    "short_status": True,        # she speaks at the start, on a blocker and at the end only
    "stop_hotkey": "ctrl+alt+esc",
    "yield_to_user": True,       # a batch stops when the user moves the mouse
    "read_controls": True,       # a watched window's UI Automation controls go beside each frame, numbered
    "controls_limit": 80,        # at most this many of them
    "controls_seconds": 1.5,     # reading them gives up after this long (the frame goes without the list)
    "private": False,            # paint over every text field in frames (password fields always are)
    "raw_clicks": "anywhere",    # or "near_controls": a click by position must land on a listed control
}


def settings(cfg) -> dict:
    """The live desktop settings: DEFAULTS with "live_desktop" from config.json over them."""
    chosen = (cfg or {}).get("live_desktop")
    out = dict(DEFAULTS)
    if isinstance(chosen, dict):
        out.update({k: v for k, v in chosen.items() if k in DEFAULTS and v is not None})
    return out


def tokens_for(width, height, pixels_per_token=PIXELS_PER_TOKEN) -> int:
    return max(1, math.ceil(width * height / pixels_per_token))


class Frame:
    """One capture of a rectangle of the desktop. left/top are where it sits in
    real screen pixels; image is the capture at full size."""

    def __init__(self, image, left=0, top=0, at=0.0):
        self.image, self.left, self.top, self.at = image, int(left), int(top), at
        self.width, self.height = image.size
        scale = max(1.0, max(image.size) / COMPARE_EDGE)
        size = (max(1, round(self.width / scale)), max(1, round(self.height / scale)))
        self.grey = image.convert("L").resize(size, Image.BOX)
        self._picture = None

    def factor(self, max_edge) -> float:
        """Real pixels per pixel of the picture the model gets."""
        return max(1.0, max(self.width, self.height) / max(64, int(max_edge)))

    def picture(self, max_edge):
        """The picture for the model: the capture shrunk to fit max_edge (never enlarged)."""
        if self._picture is None or self._picture[0] != max_edge:
            factor = self.factor(max_edge)
            size = (max(1, round(self.width / factor)), max(1, round(self.height / factor)))
            self._picture = (max_edge, self.image if factor == 1.0 else self.image.resize(size, Image.LANCZOS))
        return self._picture[1]

    def tokens(self, max_edge) -> int:
        factor = self.factor(max_edge)
        return tokens_for(max(1, round(self.width / factor)), max(1, round(self.height / factor)))

    def to_screen(self, x, y, max_edge):
        """A position read off the model's picture -> the real screen pixel."""
        factor = self.factor(max_edge)
        return round(self.left + float(x) * factor), round(self.top + float(y) * factor)

    def drop_image(self):
        """Keep only what comparing and aiming need (a 4K capture is 25 MB): for
        a frame that is held on to after its picture was sent."""
        self.image = self._picture = None


class Change:
    """How two frames differ. box is the changed area in real pixels of the
    newer frame, (left, top, right, bottom), or None when nothing changed."""

    def __init__(self, changed, share=0.0, box=None):
        self.changed, self.share, self.box = changed, share, box

    def __bool__(self):
        return self.changed


def moved(old, new):
    """The pixels of the grey copies that differ, as a 0/255 picture, or None
    when the two frames cannot be laid over each other."""
    if old is None or new is None or old.grey.size != new.grey.size or (old.width, old.height) != (new.width, new.height):
        return None
    return ImageChops.difference(old.grey, new.grey).point(_MOVED)


def compare(old, new, calm=None) -> Change:
    """What changed from old to new. Frames of another size or place always
    differ. calm (Watcher.calm) leaves out the areas that keep moving by themselves."""
    mask = moved(old, new)
    if mask is None:
        return Change(True, 1.0, None if new is None else (0, 0, new.width, new.height))
    if calm is not None and calm.size == mask.size:
        mask = ImageChops.multiply(mask, calm)
    count = mask.histogram()[255]
    if count < MIN_PIXELS:
        return Change(False)
    left, top, right, bottom = mask.getbbox()
    sx, sy = new.width / new.grey.size[0], new.height / new.grey.size[1]
    box = (math.floor(left * sx), math.floor(top * sy), math.ceil(right * sx), math.ceil(bottom * sy))
    return Change(True, count / (new.grey.size[0] * new.grey.size[1]), box)


class Watcher:
    """Captures with grab() (which returns a Frame) and remembers when the
    picture last changed. tick() takes one capture; start() takes them at fps
    from a thread until stop(). Unchanged captures are counted and dropped."""

    def __init__(self, grab, fps=2.0, clock=time.monotonic, sleep=time.sleep):
        self.grab, self.clock, self.sleep = grab, clock, sleep
        self.interval = 1.0 / max(0.2, min(float(fps), 15.0))
        self.latest = None
        self.changed_at = clock()
        self.captures = self.changes = 0
        self.capture_seconds = 0.0
        self.heat = None             # per block of the grey copy: how steadily it has been changing
        self.calm = None             # 255 where a change counts, 0 over the restless areas
        self.restless = 0.0          # the share of the picture that is restless now
        self.acting = False          # she is in the middle of a step: what changes now is her doing
        self.error = None
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()

    def tick(self):
        """One capture. Returns the newest frame."""
        with self._lock:
            began = time.perf_counter()
            frame = self.grab()
            frame.at = self.clock()
            self.capture_seconds += time.perf_counter() - began
            self.captures += 1
            self._warm(moved(self.latest, frame))
            if compare(self.latest, frame, self.calm):
                self.changes += 1
                self.changed_at = frame.at
            self.latest = frame   # the one before is freed unless somebody still holds it
            return frame

    def _warm(self, mask):
        """Keep the heat and the calm mask up to date with one more capture's changes."""
        if mask is None:                 # the first capture, or the window changed size: start over
            self.heat = self.calm = None
            self.restless = 0.0
            return
        if self.acting:                  # her own changes teach nothing, and the mask stays as it is
            return
        size = (max(1, mask.size[0] // BLOCK), max(1, mask.size[1] // BLOCK))
        blocks = mask.resize(size, Image.BOX).point(_ANY)
        if self.heat is None or self.heat.size != size:
            self.heat = Image.new("L", size, 0)
        self.heat = Image.composite(self.heat.point(_HEAT_UP), self.heat.point(_HEAT_DOWN), blocks)
        restless = self.heat.point(_IS_RESTLESS)
        count = restless.histogram()[255]
        self.restless = count / (size[0] * size[1])
        self.calm = ImageChops.invert(restless).resize(mask.size, Image.NEAREST) if count else None

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self):
        if self.running():
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                try:
                    self.tick()
                    self.error = None
                except Exception as e:   # a closed window, a locked desktop: said at the next call
                    self.error = f"{type(e).__name__}: {e}"
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=loop, name="live-desktop-watch", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread and thread is not threading.current_thread():
            thread.join(2)

    def settle(self, quiet, limit, halt=None):
        """Wait until the picture has not changed for quiet seconds, at most
        limit seconds. Returns (newest frame, settled)."""
        began = self.clock()
        step = max(0.02, min(self.interval, quiet / 2))
        while True:
            frame = self.tick()
            now = self.clock()
            if now - self.changed_at >= quiet:
                return frame, True
            if now - began >= limit or (halt is not None and halt.is_set()):
                return frame, False
            self.sleep(step)

    def wait_change(self, since, limit, halt=None):
        """Wait until the picture differs from the frame since, at most limit
        seconds. Returns (newest frame, the Change)."""
        began = self.clock()
        while True:
            frame = self.tick()
            change = compare(since, frame, self.calm)
            if change or self.clock() - began >= limit or (halt is not None and halt.is_set()):
                return frame, change
            self.sleep(self.interval)


class Budget:
    """Frame tokens sent to the model, against the caps. fits() says why a frame
    may not be sent (None when it may); charge() records one that was."""

    def __init__(self, tokens_per_minute, usd_per_minute, usd_per_task, usd_per_mtok, clock=time.monotonic):
        self.tokens_per_minute = float(tokens_per_minute or 0)
        self.usd_per_minute = float(usd_per_minute or 0)
        self.usd_per_task = float(usd_per_task or 0)
        self.usd_per_mtok = float(usd_per_mtok or 0)
        self.clock = clock
        self.sent = deque()          # (when, tokens) of the last minute
        self.total_tokens = self.frames = 0
        self.peak_minute_tokens = 0
        self.began = clock()

    def usd(self, tokens) -> float:
        return tokens * self.usd_per_mtok / 1_000_000

    def minute_tokens(self) -> int:
        cutoff = self.clock() - 60
        while self.sent and self.sent[0][0] <= cutoff:
            self.sent.popleft()
        return sum(t for _, t in self.sent)

    def fits(self, tokens):
        minute = self.minute_tokens() + tokens
        if self.tokens_per_minute and minute > self.tokens_per_minute:
            return f"the cap of {int(self.tokens_per_minute)} frame tokens a minute"
        if self.usd_per_minute and self.usd(minute) > self.usd_per_minute:
            return f"the cap of ${self.usd_per_minute:.2f} a minute"
        if self.usd_per_task and self.usd(self.total_tokens + tokens) > self.usd_per_task:
            return f"the cap of ${self.usd_per_task:.2f} for one task"
        return None

    def charge(self, tokens):
        self.sent.append((self.clock(), tokens))
        self.total_tokens += tokens
        self.frames += 1
        self.peak_minute_tokens = max(self.peak_minute_tokens, self.minute_tokens())

    def report(self) -> dict:
        minutes = max((self.clock() - self.began) / 60, 1 / 60)
        return {
            "frames": self.frames, "tokens": self.total_tokens, "usd": round(self.usd(self.total_tokens), 4),
            "minutes": round(minutes, 2),
            "tokens_per_minute": round(self.total_tokens / minutes),
            "usd_per_minute": round(self.usd(self.total_tokens) / minutes, 4),
            "peak_minute_tokens": self.peak_minute_tokens,
        }


def grab_region(left, top, width, height) -> Frame:
    """A capture of one rectangle of the real desktop. Blocking."""
    import mss

    with mss.MSS() as screen:
        shot = screen.grab({"left": int(left), "top": int(top), "width": int(width), "height": int(height)})
        return Frame(Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX"), left, top)
