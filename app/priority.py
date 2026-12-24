"""Nova's own CPU priority: one step above normal.

NewsMap's scheduled task starts below normal and Windows hands that on to its children, so she ran below every
compiler on the PC. On 2026-12-23 a few Rust builds at once left her event loop without CPU for 211 s: the status
page was gone, healthy services showed as down, and her watchdog ended her. She watches and reports on everything
else and uses well under 1 % of the CPU, so she goes first. Only she does: Windows does not hand a raised priority
on, so what she starts (claude, wsl, helpers) runs at normal.

Only the standard library is used here: server.py calls it before its other imports."""
import sys

ABOVE_NORMAL = 0x8000


def raise_own():
    """True when this process now runs above normal. A failure costs nothing but the priority."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        return bool(kernel.SetPriorityClass(kernel.GetCurrentProcess(), ABOVE_NORMAL))
    except (OSError, AttributeError):
        return False
