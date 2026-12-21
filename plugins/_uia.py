"""UI Automation for desktop_live and computer_click: read a window's controls in one call, look up
the control under a pixel, and press, focus or fill one by its runtime id. Not a plugin itself
(the underscore keeps it out of the tool list).

Everything runs on one COM worker thread, at most one call at a time, with a time limit: a
provider can hang in native code, and a late answer is dropped, not queued behind the next one
(the same rule as app/uia_target.py). The checks that decide what to do with the records are in
app/screen_controls.py; password fields are never read for their value here.
"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from app import screen_controls

READ_SECONDS = 1.5
POINT_SECONDS = 0.5
ACT_SECONDS = 3.0
DESCENDANTS = 4      # TreeScope_Descendants
_worker = None
_busy = threading.Lock()
_state = threading.local()

# UIA property and pattern ids (UIAutomationClient.h)
P_RUNTIME, P_BOUNDS, P_TYPE, P_NAME, P_ENABLED, P_CLASS = 30000, 30001, 30003, 30005, 30010, 30012
P_PASSWORD, P_OFFSCREEN, P_VALUE, P_DIALOG = 30019, 30022, 30045, 30174
INVOKE, SELECTION_ITEM, VALUE, TEXT, TOGGLE, EXPAND, LEGACY = 10000, 10010, 10002, 10014, 10015, 10005, 10018
WINDOW_TYPE = 50032


class Busy(RuntimeError):
    pass


def _start():
    import pythoncom

    pythoncom.CoInitializeEx(0)   # a multithreaded apartment, as UI Automation clients should use


def _call(fn, seconds, *args):
    global _worker
    if os.environ.get("NOVA_UIA_OFF"):   # the test suites (tests/__init__.py): never the real desktop
        raise Busy("UI Automation is off")
    if not _busy.acquire(blocking=False):
        raise Busy("UI Automation is still busy with the last request")
    try:
        if _worker is None:
            _worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-uia-live", initializer=_start)
        future = _worker.submit(fn, *args)
    except BaseException:
        _busy.release()
        raise
    future.add_done_callback(lambda _: _busy.release())
    return future.result(timeout=seconds)


def _uia():
    """The IUIAutomation object and its type module, made once on the worker thread."""
    if getattr(_state, "uia", None) is None:
        import comtypes.client

        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA

        _state.mod = UIA
        _state.uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
        _state.types = {getattr(UIA, n): n[4:-len("ControlTypeId")] for n in dir(UIA)
                        if n.startswith("UIA_") and n.endswith("ControlTypeId")}
    return _state.uia, _state.mod


def _cache(uia):
    request = uia.CreateCacheRequest()
    for prop in (P_RUNTIME, P_BOUNDS, P_TYPE, P_NAME, P_ENABLED, P_CLASS, P_PASSWORD, P_OFFSCREEN, P_VALUE, P_DIALOG):
        try:
            request.AddProperty(prop)
        except Exception:   # IsDialog is Windows 10 1809 and later
            pass
    return request


def _cached(element, prop, default=None):
    try:
        value = element.GetCachedPropertyValue(prop)
    except Exception:
        return default
    return default if value is None else value


def _rect(value):
    """A UIA bounding rectangle -> (left, top, width, height) in real screen pixels."""
    if hasattr(value, "left"):
        return int(value.left), int(value.top), int(value.right - value.left), int(value.bottom - value.top)
    left, top, width, height = (int(v) for v in value)   # the VARIANT form is already (l, t, w, h)
    return left, top, width, height


def _record(element, types, cached=True):
    get = (lambda p, d=None: _cached(element, p, d)) if cached else (
        lambda p, d=None: _current(element, p, d))
    password = bool(get(P_PASSWORD, False))
    return {
        "role": types.get(get(P_TYPE, 0), "Custom"),
        "name": str(get(P_NAME, "") or ""),
        "value": "" if password else str(get(P_VALUE, "") or ""),
        "enabled": bool(get(P_ENABLED, False)),
        "bounds": _rect(get(P_BOUNDS, (0, 0, 0, 0))),
        "runtime_id": tuple(get(P_RUNTIME, ()) or ()),
        "password": password,
        "offscreen": bool(get(P_OFFSCREEN, False)),
        "dialog": "",
        "_dialog": bool(get(P_DIALOG, False)) or get(P_CLASS, "") == "#32770",
    }


def _current(element, prop, default=None):
    try:
        value = element.GetCurrentPropertyValue(prop)
    except Exception:
        return default
    return default if value is None else value


def _all(hwnd):
    """Every control under the window, as records, in one cross-process call."""
    uia, _ = _uia()
    root = uia.ElementFromHandle(hwnd)
    found = root.FindAllBuildCache(DESCENDANTS, uia.CreateTrueCondition(), _cache(uia))
    root_record = _record(root, _state.types, cached=False)
    records = [_record(found.GetElement(i), _state.types) for i in range(found.Length)]
    # A dialog around a control: the smallest dialog-type window that holds it (the window itself if it is one).
    dialogs = [r for r in records if r["role"] == "Window" and r["_dialog"] and r["name"]]
    if root_record["_dialog"] and root_record["name"]:
        dialogs.append(root_record)
    for r in records:
        x, y, w, h = r["bounds"]
        around = [d for d in dialogs if d is not r and d["bounds"][0] <= x and d["bounds"][1] <= y
                  and x + w <= d["bounds"][0] + d["bounds"][2] and y + h <= d["bounds"][1] + d["bounds"][3]]
        if around:
            r["dialog"] = min(around, key=lambda d: d["bounds"][2] * d["bounds"][3])["name"]
    for r in records:
        r.pop("_dialog", None)
    return records, found


def read(hwnd, timeout=None) -> list:
    """The window's controls as records (app/screen_controls.py). Raises on a hang or failure."""
    return _call(lambda: _all(hwnd)[0], timeout or READ_SECONDS)


def _find(hwnd, runtime_id):
    records, found = _all(hwnd)
    hits = [i for i, r in enumerate(records) if r["runtime_id"] == tuple(runtime_id)]
    if len(hits) != 1:
        return None, None
    return records[hits[0]], found.GetElement(hits[0])


def reread(hwnd, control):
    """The control read again by its runtime id, or None when it is gone or the read failed."""
    try:
        return _call(lambda: _find(hwnd, control["runtime_id"])[0], READ_SECONDS)
    except Exception:
        return None


def _at(x, y):
    from ctypes import wintypes

    uia, _ = _uia()
    element = uia.ElementFromPoint(wintypes.POINT(int(x), int(y)))
    if not element:
        return None
    record = _record(element, _state.types, cached=False)
    walker = uia.ControlViewWalker
    parent, depth = element, 0
    while depth < 30:
        try:
            parent = walker.GetParentElement(parent)
        except Exception:
            break
        if not parent:
            break
        depth += 1
        if _current(parent, P_TYPE) == WINDOW_TYPE and (
                _current(parent, P_DIALOG, False) or _current(parent, P_CLASS, "") == "#32770"):
            record["dialog"] = str(_current(parent, P_NAME, "") or "")
            break
    record.pop("_dialog", None)
    return record


def at_point(x, y):
    """The control under a real screen pixel, with the dialog around it, or None when there is
    nothing readable there (or UI Automation did not answer in time)."""
    try:
        return _call(_at, POINT_SECONDS, x, y)
    except Exception:
        return None


def _pattern(element, pattern_id, iface):
    try:
        found = element.GetCurrentPattern(pattern_id)
    except Exception:
        return None
    return found.QueryInterface(iface) if found else None


def _act(hwnd, control, how, text, background, press_keys):
    _, UIA = _uia()
    record, element = _find(hwnd, control["runtime_id"])
    why = screen_controls.changed(control, record)
    if why:
        raise ValueError(f"the control changed just before acting ({why})")
    if how == "focus":
        element.SetFocus()
        return "focused"
    if how == "press":
        for pid, iface, call in ((INVOKE, UIA.IUIAutomationInvokePattern, "Invoke"),
                                 (TOGGLE, UIA.IUIAutomationTogglePattern, "Toggle"),
                                 (SELECTION_ITEM, UIA.IUIAutomationSelectionItemPattern, "Select"),
                                 (EXPAND, UIA.IUIAutomationExpandCollapsePattern, "Expand"),
                                 (LEGACY, UIA.IUIAutomationLegacyIAccessiblePattern, "DoDefaultAction")):
            pattern = _pattern(element, pid, iface)
            if pattern is not None:
                getattr(pattern, call)()
                return f"pressed ({call})"
        raise ValueError("that control cannot be pressed through UI Automation; click it instead")
    # type into it: set its value where it has one, else select all, check, and type
    value = _pattern(element, VALUE, UIA.IUIAutomationValuePattern)
    if value is not None and not value.CurrentIsReadOnly:
        value.SetValue(text)
        now = str(value.CurrentValue or "")
        return "filled" if now == text else "filled (the field now reads differently: it may format what is typed)"
    if background:
        raise ValueError("that field cannot be filled without the keyboard, and this session works in the background")
    element.SetFocus()
    press_keys("ctrl+a")
    texts = _pattern(element, TEXT, UIA.IUIAutomationTextPattern)
    if texts is None:
        raise ValueError("that field cannot be checked after select-all, so it is not typed into; click it and "
                         "type instead")
    whole = texts.DocumentRange.GetText(-1)
    picked = texts.GetSelection()
    chosen = picked.GetElement(0).GetText(-1) if picked and picked.Length == 1 else None
    if not screen_controls.covered(whole, chosen):
        raise ValueError("select-all did not take the whole field, so typing would leave part of it; not typed")
    return "selected"


def act(hwnd, control, how, text=None, background=False, press_keys=None):
    """Press, focus or fill a control by its runtime id, after checking it is still the one the
    model saw. Returns a word on what was done; "selected" means the whole field is selected and
    the caller types the text with the keyboard. Raises ValueError with the reason when not done."""
    try:
        return _call(_act, ACT_SECONDS, hwnd, control, how, text, background, press_keys)
    except ValueError:
        raise
    except Busy as e:
        raise ValueError(str(e)) from None
    except Exception as e:
        raise ValueError(f"UI Automation could not do it ({type(e).__name__})") from None
