"""Read-only foreground UIA lookup on one COM worker; never invoke controls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import re
import threading

_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-uia")
_busy = threading.Lock()
TIMEOUT = 0.35


def control_name(target):
    name = re.sub(r"^the\s+", "", target.strip(), flags=re.I)
    return re.sub(r"\s+button$", "", name, flags=re.I).strip()


def select(records, target, bounds):
    """Exactly one visible, enabled, non-password Button fully inside capture."""
    name = control_name(target).casefold()
    left, top, width, height = bounds
    matches = []
    for record in records:
        if (record["name"].strip().casefold() != name or record["type"] != "Button"
                or not record["visible"] or not record["enabled"] or record.get("password")):
            continue
        x, y, w, h = record["bounds"]
        if (not all(type(v) is int for v in (x, y, w, h)) or w <= 0 or h <= 0
                or x < left or y < top or x + w > left + width or y + h > top + height
                or not record["runtime_id"]):
            continue
        matches.append(record)
    return dict(matches[0]) if len(matches) == 1 else None


def _query(target, bounds, hwnd):
    import _win
    import pythoncom

    foreground = _win.user32.GetForegroundWindow()
    if not foreground or (hwnd is not None and foreground != hwnd):
        return None
    pythoncom.CoInitialize()
    try:
        from pywinauto import Desktop
        root = Desktop(backend="uia").window(handle=foreground).wrapper_object()
        # descendants() takes UIA conditions only (no title_re): fetch the
        # window's buttons and let select() do the exact, case-blind match.
        wanted = control_name(target).casefold()
        records = []
        for control in root.descendants(control_type="Button"):
            info = control.element_info
            if (info.name or "").strip().casefold() != wanted:
                continue
            rect = control.rectangle()
            records.append({"name": info.name, "type": info.control_type,
                            "runtime_id": list(info.runtime_id), "visible": control.is_visible(),
                            "enabled": control.is_enabled(), "password": bool(info.element.CurrentIsPassword),
                            "bounds": [rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top]})
        result = select(records, target, bounds)
        if _win.user32.GetForegroundWindow() != foreground:
            return None
        if result:
            result.update(window=foreground, query=target)
        return result
    finally:
        pythoncom.CoUninitialize()


def _submit(target, bounds, hwnd):
    # A provider can hang in native COM. Keep at most one outstanding query;
    # timeouts use vision while late UIA results are discarded, not queued.
    if not _busy.acquire(blocking=False):
        return None
    try:
        future = _worker.submit(_query, target, bounds, hwnd)
    except BaseException:
        _busy.release()
        raise
    future.add_done_callback(lambda _: _busy.release())
    return future


async def resolve(target, bounds, hwnd):
    future = _submit(target, bounds, hwnd)
    if future is None:
        return None
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), TIMEOUT)
    except Exception:
        return None


def revalidate(record, bounds):
    future = _submit(record["query"], bounds, record["window"])
    if future is None:
        raise ValueError("UI Automation is busy; locate the control again.")
    try:
        current = future.result(timeout=TIMEOUT)
    except Exception:
        current = None
    if current != record:
        raise ValueError("UI Automation target changed; locate the control again.")
