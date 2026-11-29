"""A short-lived, click-through Windows outline; never injects mouse input."""
import json
import math
import subprocess
import sys


def rectangle(args, monitors):
    index = int(args['monitor']) - 1
    if index < 0 or index >= len(monitors):
        raise ValueError('Monitor number is out of range')
    values = [float(args[k]) for k in ('x', 'y', 'width', 'height')]
    x, y, width, height = values
    if not all(math.isfinite(v) for v in values) or min(values) < 0 or width <= 0 or height <= 0 or x + width > 1.000000001 or y + height > 1.000000001:
        raise ValueError('Rectangle must fit inside the monitor using fractions from 0 to 1')
    seconds = float(args.get('seconds', 5))
    if not math.isfinite(seconds) or not 1 <= seconds <= 15:
        raise ValueError('Display time must be 1–15 seconds')
    mon = sorted(monitors, key=lambda m: (m['left'], m['top']))[index]
    return dict(left=mon['left'] + round(x * mon['width']), top=mon['top'] + round(y * mon['height']),
                width=max(1, round(width * mon['width'])), height=max(1, round(height * mon['height'])),
                seconds=seconds, label=str(args.get('label', ''))[:80])


def show(args):
    import mss
    with mss.MSS() as screen:
        box = rectangle(args, screen.monitors[1:])
    done = subprocess.run([sys.executable, '-m', 'app.screen_pointer'], input=json.dumps(box),
                          text=True, capture_output=True, timeout=box['seconds'] + 10,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if done.returncode:
        raise RuntimeError('Could not display the screen outline: ' + done.stderr[-300:])
    return 'Highlighted that region. The outline has now cleared.'


def main():
    import ctypes
    from ctypes import wintypes
    import tkinter as tk
    box = json.loads(sys.stdin.read())
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass
    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes('-topmost', True)
    root.configure(bg='#010101')
    root.attributes('-transparentcolor', '#010101')
    root.geometry(f"{box['width']}x{box['height']}+0+0")
    canvas = tk.Canvas(root, bg='#010101', highlightthickness=0)
    canvas.pack(fill='both', expand=True)
    canvas.create_rectangle(3, 3, box['width'] - 3, box['height'] - 3, outline='#ff6ab6', width=5)
    if box['label']:
        canvas.create_text(10, 12, text=box['label'], anchor='nw', fill='#ff6ab6', font=('Segoe UI', 13, 'bold'))
    root.update_idletasks()
    user = ctypes.windll.user32
    user.GetParent.argtypes = [wintypes.HWND]
    user.GetParent.restype = wintypes.HWND
    user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    hwnd = user.GetParent(root.winfo_id())
    style = user.GetWindowLongW(hwnd, -20)
    user.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20 | 0x8000000 | 0x80)
    root.deiconify()
    root.update_idletasks()
    # Show without activating, preserve the user's focused app, and support negative monitor coordinates.
    user.SetWindowPos(hwnd, -1, box['left'], box['top'], box['width'], box['height'], 0x10 | 0x40)
    root.after(round(box['seconds'] * 1000), root.destroy)
    root.mainloop()


if __name__ == '__main__':
    main()
