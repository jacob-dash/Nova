"""20 input-free, end-to-end named-control trials plus one natural vision miss.

Uses the same Tk Save fixture. Sets its Win32 window text so its existing
Button provider exposes the visible Save label. Clears it for the fallback.
"""
import asyncio
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
import statistics
import threading
import time
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import patch

import tests  # noqa: F401
from app import llm, toolkit, vision_targets  # noqa: F401


def main():
    cfg = json.loads(Path("config.json").read_text(encoding="utf-8-sig"))
    cfg["screen_vision"]["uia_fast_path"] = True
    handler = toolkit.registry["screen_vision"].handler
    win = handler.__globals__["_win"]
    import _input

    report = {"runs": [], "target_ms": 430, "desktop_input_calls": 0,
              "fixture_note": "Same Tk Save widget and bounds; Win32 text set to Save for its UIA accessible name. "
                              "Name cleared for the separate fallback trial. No control invocation.",
              "p95_method": "nearest rank: ceil(0.95 * n), including cold first run; no discarded runs"}

    def block(*args, **kwargs):
        report["desktop_input_calls"] += 1
        raise AssertionError("Desktop input is disabled.")

    with ExitStack() as guards:
        for name in ("_send", "click_at", "scroll_at", "type_text", "press"):
            guards.enter_context(patch.object(_input, name, side_effect=block))
        for name in ("SendInput", "SetCursorPos", "mouse_event", "keybd_event"):
            guards.enter_context(patch.object(win.user32, name, side_effect=block))
        root = tk.Tk()
        root.title("Nova vision dry test")
        root.geometry("800x600+80+80")
        root.resizable(False, False)
        root.attributes("-topmost", True)
        root.configure(bg="#eeeeee")
        button = tk.Button(root, text="Save", font=("Arial", 24), bg="#2266cc", fg="white",
                           activebackground="#2266cc", activeforeground="white", command=block)
        button.place(x=500, y=400, width=200, height=100)
        closed = threading.Event()
        win.user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]

        async def trial():
            start = time.perf_counter()
            raw = await handler({"action": "locate", "target": "Save button",
                                 "window": "Nova vision dry test"}, SimpleNamespace(cfg=cfg))
            result = json.loads(raw) if not raw.startswith("Error:") else {"error": raw}
            elapsed = (time.perf_counter() - start) * 1000
            center = result.get("desktop_pixels")
            x, y, width, height = report["save_button_bounds"]
            hit = bool(center and x <= center[0] < x + width and y <= center[1] < y + height)
            row = {key: value for key, value in result.items() if key in
                   {"source", "model", "uia_lookup_ms", "seconds", "desktop_pixels", "control_bounds", "error"}}
            row.update(end_to_end_ms=round(elapsed, 3), inside_button=hit,
                       hit_under_430_ms=hit and elapsed <= 430)
            vision_targets.cancel_pending()
            return row

        async def run():
            for i in range(20):
                report["runs"].append(dict(await trial(), run=i + 1))
            # Remove only the accessible name, leaving the exact visible Save
            # fixture in place. This is a genuine unresolved UIA lookup.
            changed = threading.Event()

            def clear_name():
                win.user32.SetWindowTextW(button.winfo_id(), "")
                changed.set()

            root.after(0, clear_name)
            if not changed.wait(3):
                raise RuntimeError("Could not prepare the fallback fixture.")
            report["fallback"] = await trial()

        def work():
            try:
                asyncio.run(run())
                times = sorted(row["end_to_end_ms"] for row in report["runs"])
                count = len(times)
                report.update(median_ms=round(statistics.median(times), 3),
                              p95_ms=times[math.ceil(0.95 * count) - 1],
                              uia_resolved=sum(row.get("source") == "uia" for row in report["runs"]),
                              hits=sum(row["inside_button"] for row in report["runs"]),
                              hits_under_430_ms=sum(row["hit_under_430_ms"] for row in report["runs"]))
                # Every named-control trial must come from UIA, or a broken fast
                # path would pass quietly on vision hits.
                report["ok"] = (count == 20 and report["desktop_input_calls"] == 0
                                and report["uia_resolved"] == count
                                and report["fallback"].get("source") == "vision"
                                and report["fallback"]["inside_button"])
            except Exception as error:
                report.update(ok=False, error=f"{type(error).__name__}: {error}")
            finally:
                vision_targets.cancel_pending()
                if not closed.is_set():
                    root.after(0, root.destroy)

        def start():
            hwnd = win.find("Nova vision dry test")["hwnd"]
            # Window activation, without the Alt injection in _win.focus.
            front_thread = win.user32.GetWindowThreadProcessId(win.user32.GetForegroundWindow(), None)
            this_thread = ctypes.windll.kernel32.GetCurrentThreadId()
            win.user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
            attached = bool(win.user32.AttachThreadInput(this_thread, front_thread, True))
            try:
                win.user32.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    win.user32.AttachThreadInput(this_thread, front_thread, False)
            if win.user32.GetForegroundWindow() != hwnd:
                report.update(ok=False, error="Fixture is not the foreground window; no trials executed.")
                root.destroy()
                return
            win.user32.SetWindowTextW(button.winfo_id(), "Save")
            dpi_fn = win.user32.GetDpiForWindow
            dpi_fn.argtypes = [wintypes.HWND]
            dpi_fn.restype = wintypes.UINT
            report.update(save_button_bounds=[button.winfo_rootx(), button.winfo_rooty(),
                                              button.winfo_width(), button.winfo_height()],
                          dpi=dpi_fn(hwnd), foreground_verified=True)
            threading.Thread(target=work, daemon=True).start()

        root.after(1000, start)
        root.after(180_000, root.destroy)
        try:
            root.mainloop()
        finally:
            closed.set()
            vision_targets.cancel_pending()
    output = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu" / "verification" / "sphere-uia-benchmark.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "runs"}))
    if not report.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
