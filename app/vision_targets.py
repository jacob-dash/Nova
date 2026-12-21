"""Short-lived, single-use screen targets. Only the desktop plugin captures pixels."""
import hashlib
import secrets
import threading
import time
from collections import OrderedDict

TTL = 120
_targets = OrderedDict()
_lock = threading.Lock()
_generation = 0


def generation():
    with _lock:
        return _generation


def cancel_pending():
    global _generation
    with _lock:
        _generation += 1
        _targets.clear()


def fingerprint(image, x, y):
    # Bind input to the target's surroundings. A clock or a focus border on
    # the other side of the window must not invalidate a static button.
    patch = image.crop((max(0, x - 64), max(0, y - 64),
                        min(image.width, x + 65), min(image.height, y + 65)))
    return hashlib.sha256(patch.convert("RGB").tobytes()).digest()


def remember(image, region, x, y, window=None, *, captured_at=None, generation=None, uia=None):
    token = secrets.token_urlsafe(18)
    with _lock:
        if generation is not None and generation != _generation:
            raise ValueError("Vision request was cancelled; discard its target.")
        at = time.monotonic() if captured_at is None else captured_at
        if time.monotonic() - at > TTL:
            raise ValueError("Vision capture expired; locate the control again.")
        if image.size != (region[2], region[3]) or not (0 <= x < image.width and 0 <= y < image.height):
            raise ValueError("Capture bounds or target coordinates are invalid.")
        _targets[token] = {"at": at, "region": tuple(region), "window": window,
                           "digest": fingerprint(image, x, y), "x": x, "y": y, "uia": uia}
        while len(_targets) > 16:
            _targets.popitem(last=False)
    return token


def get(token):
    with _lock:
        target = _targets.get(token)
        if not target or time.monotonic() - target["at"] > TTL:
            _targets.pop(token, None)
            raise ValueError("Vision target expired; locate the control again.")
        return dict(target)


def verify(token, image, region, window=None):
    target = get(token)
    if (tuple(region) != target["region"] or window != target["window"]
            or image.size != (region[2], region[3])
            or fingerprint(image, target["x"], target["y"]) != target["digest"]):
        raise ValueError("The screen or target window changed; locate the control again.")
    return region[0] + target["x"], region[1] + target["y"]


def consume(token):
    with _lock:
        if _targets.pop(token, None) is None:
            raise ValueError("Vision target was already used; locate the control again.")
