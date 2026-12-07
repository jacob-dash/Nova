"""Windows plumbing shared by the plugins that look at or act on the desktop
(computer.py, windows.py, messenger_dock.py). Not a plugin itself: files whose
name starts with an underscore are not loaded as tools."""
import ctypes
import re
from ctypes import wintypes

try:  # work in real pixels on every monitor, as the screenshots do
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except (AttributeError, OSError):
    pass

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAncestor.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
for _name in ("IsWindowVisible", "IsIconic", "IsZoomed", "SetForegroundWindow", "BringWindowToTop"):
    getattr(user32, _name).argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


def scale(width, height, cfg) -> float:
    """How much a screenshot of this size is shrunk before the model sees it
    (app/vision.py): multiply a position in the picture by this for real pixels."""
    edge = int(cfg.get("image_max_edge") or 1568)
    return max(1.0, max(width, height) / edge)


def monitors() -> list:
    """Every monitor, leftmost first: the order look_at_screen numbers them in."""
    import mss

    with mss.MSS() as screen:
        return sorted(screen.monitors[1:], key=lambda m: (m["left"], m["top"]))


def grab(left, top, width, height):
    """A picture of one rectangle of the desktop, as it looks right now."""
    import mss
    from PIL import Image

    with mss.MSS() as screen:
        shot = screen.grab({"left": left, "top": top, "width": width, "height": height})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _exe(hwnd) -> str:
    import psutil

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        return psutil.Process(pid.value).name()
    except Exception:
        return ""


def describe(hwnd) -> dict:
    title = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, title, 512)
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    frame = wintypes.RECT()  # without the invisible resize border, when Windows will say
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) == 0:
        rect = frame
    return {
        "hwnd": hwnd, "title": title.value, "exe": _exe(hwnd),
        "left": rect.left, "top": rect.top, "width": rect.right - rect.left, "height": rect.bottom - rect.top,
        "minimized": bool(user32.IsIconic(hwnd)), "maximized": bool(user32.IsZoomed(hwnd)),
    }


def windows() -> list:
    """The ordinary windows that are open, front to back."""
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowLongW(hwnd, -20) & 0x80:  # tool windows
            return True
        cloaked = wintypes.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:
            return True
        info = describe(hwnd)
        if info["title"] and info["title"] != "Program Manager" and (info["minimized"] or info["width"] > 1):
            found.append(info)
        return True

    user32.EnumWindows(each, 0)
    return found


def find(name: str):
    """The open window that best matches a title or program name, or None."""
    want = name.strip().lower()
    if not want:
        return None
    hits = [w for w in windows() if want in w["title"].lower() or want == w["exe"].lower().removesuffix(".exe")]
    exact = [w for w in hits if w["title"].lower() == want]
    return (exact or sorted(hits, key=lambda w: len(w["title"])) or [None])[0]


def foreground() -> dict:
    hwnd = user32.GetForegroundWindow()
    return describe(hwnd) if hwnd else {"hwnd": None, "title": "", "exe": ""}


def window_at(x: int, y: int) -> dict:
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    hwnd = user32.GetAncestor(hwnd, 2) if hwnd else None  # the top-level window it belongs to
    return describe(hwnd) if hwnd else {"hwnd": None, "title": "", "exe": ""}


def focus(hwnd) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # restore
    # Windows only lets a background program take focus right after input, so
    # tap Alt first, which is the usual way around it and types nothing.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    return user32.GetForegroundWindow() == hwnd


# Where a stray click or Enter can send, buy, or change something.
SENSITIVE = (
    ("send a message", r"discord|telegram|messenger|whatsapp|signal|slack|teams|mailspring|outlook|thunderbird|"
                       r"gmail|inbox|compose|\bmail\b|\bchat\b|\bdm\b"),
    ("spend money", r"checkout|\bcart\b|basket|payment|\bpay\b|paypal|purchase|\bbuy\b|\border\b|billing|subscri|"
                    r"amazon|ebay|\bbank|wallet|coinbase|robinhood|brokerage|\btrade\b|steam"),
    ("change system settings", r"^settings$|settings|control panel|registry editor|task manager|device manager|"
                               r"powershell|command prompt|terminal|cmd\.exe|services|group policy|windows security|"
                               r"disk management|user account control|installer|\bsetup\b|uninstall|keepass|"
                               r"password|vault"),
)


# Programs where typed text is run as a command, whatever their title says: the
# shells and terminals, and the Start menu and search box, which launch what
# is typed into them. The Run box is Explorer's own window titled "Run".
RUNS_COMMANDS = {
    "cmd", "powershell", "pwsh", "conhost", "openconsole", "windowsterminal", "wt", "mintty", "bash", "sh",
    "wsl", "wslhost", "wezterm-gui", "wezterm", "alacritty", "kitty", "tabby",
    "searchhost", "searchapp", "startmenuexperiencehost", "powertoys.powerlauncher",
}


def sensitive(window: dict):
    """What could go wrong acting in this window, or None for an ordinary one."""
    exe = str(window.get("exe", "")).lower().removesuffix(".exe")
    if exe in RUNS_COMMANDS or (exe == "explorer" and str(window.get("title", "")).strip().lower() == "run"):
        return "run a command"
    text = f"{window.get('title', '')} {window.get('exe', '')}".lower()
    for danger, pattern in SENSITIVE:
        if re.search(pattern, text):
            return danger
    return None
