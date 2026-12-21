"""Real HTTPS vision test on a synthetic window. Never dispatch desktop input.

Run from the interactive desktop: python -m verify.sphere_vision_dry
Uses the normal screen_vision plugin, with all input primitives blocked.
"""
import asyncio
import ctypes
from ctypes import wintypes
from contextlib import ExitStack
import json
import os
from pathlib import Path
import threading
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import patch

import tests  # noqa: F401  isolate any transitive database imports
from app import llm, toolkit, vision_targets  # noqa: F401


def main():
    cfg = json.loads(Path("config.json").read_text(encoding="utf-8-sig"))
    handler = toolkit.registry["screen_vision"].handler
    win = handler.__globals__["_win"]
    import _input

    outcome = {"ok": False, "desktop_input_calls": 0}

    def refuse_input(*args, **kwargs):
        outcome["desktop_input_calls"] += 1
        raise AssertionError("Desktop input is disabled during this dry test.")

    with ExitStack() as guards:
        for name in ("_send", "click_at", "scroll_at", "type_text", "press"):
            guards.enter_context(patch.object(_input, name, side_effect=refuse_input))
        for name in ("SendInput", "SetCursorPos", "mouse_event", "keybd_event"):
            guards.enter_context(patch.object(win.user32, name, side_effect=refuse_input))
        root = tk.Tk()
        root.title("Nova vision dry test")
        root.geometry("800x600+80+80")
        root.resizable(False, False)
        root.attributes("-topmost", True)
        root.configure(bg="#eeeeee")
        button = tk.Button(root, text="Save", font=("Arial", 24), bg="#2266cc", fg="white",
                           activebackground="#2266cc", activeforeground="white", command=refuse_input)
        button.place(x=500, y=400, width=200, height=100)
        closed = threading.Event()

        def work():
            try:
                raw = asyncio.run(handler({"action": "locate", "target": "Save button",
                                          "window": "Nova vision dry test"}, SimpleNamespace(cfg=cfg)))
                if raw.startswith("Error:"):
                    raise RuntimeError(raw)
                result = json.loads(raw)
                x, y = result["desktop_pixels"]
                left, top, width, height = outcome["save_button_bounds"]
                inside = left <= x < left + width and top <= y < top + height
                outcome.update(model=result["model"], response_time_seconds=result["seconds"],
                               normalized_pair=result["normalized"], capture_bounds=result["capture_bounds"],
                               mapped_desktop_pixels=[x, y], inside_save_button=inside,
                               ok=inside and outcome["desktop_input_calls"] == 0)
            except Exception as error:
                outcome["error"] = f"{type(error).__name__}: {error}"
            finally:
                # Dry test must leave no actionable target behind, even on error.
                vision_targets.cancel_pending()
                if not closed.is_set():
                    root.after(0, root.destroy)

        def start():
            window = win.find("Nova vision dry test")
            dpi_fn = win.user32.GetDpiForWindow
            dpi_fn.argtypes = [wintypes.HWND]
            dpi_fn.restype = wintypes.UINT
            dpi = dpi_fn(window["hwnd"])
            session = wintypes.DWORD()
            ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
            cx = window["left"] + window["width"] // 2
            cy = window["top"] + window["height"] // 2
            monitor = next(m for m in win.monitors() if m["left"] <= cx < m["left"] + m["width"]
                           and m["top"] <= cy < m["top"] + m["height"])
            outcome.update(save_button_bounds=[button.winfo_rootx(), button.winfo_rooty(),
                                               button.winfo_width(), button.winfo_height()],
                           windows_session_id=session.value, dpi=dpi, display_scale=dpi / 96,
                           monitor_origin=[monitor["left"], monitor["top"]],
                           coordinate_space="DPI-aware physical desktop pixels",
                           endpoint=cfg["screen_vision"]["base_url"].rstrip("/") + "/chat/completions")
            threading.Thread(target=work, daemon=True).start()

        root.after(1000, start)
        root.after(110_000, root.destroy)
        try:
            root.mainloop()
        finally:
            closed.set()
            vision_targets.cancel_pending()
    output = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu" / "verification" / "sphere-vision-dry.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(outcome, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(outcome))
    if not outcome.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
