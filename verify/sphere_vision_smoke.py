"""Opt-in real gateway/capture/click test, confined to its own synthetic window.

Run from the repo root: python -m verify.sphere_vision_smoke
No user windows are targeted; no application state is changed.
"""
import asyncio
import json
import threading
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import tests  # noqa: F401  isolate any transitive DB imports
from app import llm, toolkit  # noqa: F401  load plugins in the normal order


def main():
    cfg = json.loads(Path("config.json").read_text(encoding="utf-8-sig"))
    root = tk.Tk()
    root.title("Nova vision smoke test")
    root.geometry("800x600+80+80")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    root.configure(bg="#eeeeee")
    clicked = threading.Event()
    button = tk.Button(root, text="Save", font=("Arial", 24), bg="#2266cc", fg="white",
                       activebackground="#2266cc", activeforeground="white", command=clicked.set)
    button.place(x=500, y=400, width=200, height=100)
    outcome = {}

    def work():
        try:
            handler = toolkit.registry["screen_vision"].handler
            ctx = SimpleNamespace(cfg=cfg)
            raw = asyncio.run(handler({"action": "locate", "target": "Save button",
                                      "window": "Nova vision smoke test"}, ctx))
            if raw.startswith("Error:"):
                raise RuntimeError(raw)
            result = json.loads(raw)
            click = result["computer_click"]
            computer = toolkit.registry["computer_click"].handler
            plumbing = computer.__globals__
            x, y, _ = plumbing["_point"](click, ctx)
            # Independent geometry from Tk, collected on its UI thread before
            # inference. Refuse actual input unless the prediction is inside.
            left, top, width, height = outcome["button"]
            if not left <= x < left + width or not top <= y < top + height:
                raise RuntimeError("Model point missed the synthetic button; no input sent.")
            if plumbing["_win"].window_at(x, y).get("title") != "Nova vision smoke test":
                raise RuntimeError("Synthetic window lost the target; no input sent.")
            if plumbing["_click_risk"](click, ctx):
                raise RuntimeError("Unexpected risk in synthetic window; no input sent.")
            computer(click, ctx)
            if not clicked.wait(3):
                raise RuntimeError("Synthetic button did not receive the click.")
            outcome.update(ok=True, model=result["model"], seconds=result["seconds"])
        except Exception as error:
            outcome.update(ok=False, error=f"{type(error).__name__}: {error}")
        finally:
            root.after(0, root.destroy)

    def start():
        outcome["button"] = (button.winfo_rootx(), button.winfo_rooty(), button.winfo_width(), button.winfo_height())
        threading.Thread(target=work, daemon=True).start()

    root.after(800, start)
    root.after(110_000, root.destroy)
    root.mainloop()
    outcome.pop("button", None)
    print(json.dumps(outcome))
    if not outcome.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
