"""How long her replies take, measured the way the page experiences them.

It talks to a copy of Nova, never the real one, so nothing lands in your
conversation and her background jobs do not run twice:

    set PY=%LOCALAPPDATA%\\waifu\\venv\\Scripts\\python.exe
    %PY% tests\\reply_timing.py setup C:\\Temp\\nova-copy
        (prints the two commands that start the copy)
    %PY% tests\\reply_timing.py run 18791 "Hey, how are you?" "What's the news today?"

For each message, in milliseconds from sending it:

    first word   her first word arrives
    sentence     her first sentence is complete (this is what is sent to be spoken)
    heard        the first sound of that sentence comes back from /api/tts
    tools        each tool as it starts and finishes
    answer       her first word after the tools have run
    done         the reply is over

A copy made by `setup` has the real prompt and conversation (a snapshot of
data\\memory.db), "cli_debug" on, the hotkeys and the internet pages off, and no
background jobs. Start it with LOCALAPPDATA pointing somewhere else, as `setup`
prints, so that keys and pictures do not land in the real folder. Messages sent
to it are real requests to the models: they cost what any message costs.
`run` refuses the port in this folder's config.json unless --live is given.
"""
import asyncio
import json
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SENTENCE = re.compile(r"[.!?]+[\"')\]]*(?=\s)")
TAG = re.compile(r"\[\w+\]")
JOBS_LINE = b"    _plugin_jobs.extend(asyncio.create_task(keep(*job)) for job in toolkit.jobs)"


def setup(target: Path, port: int):
    if target.exists() and any(target.iterdir()):
        sys.exit(f"{target} is not empty.")
    (target / "data").mkdir(parents=True)
    for folder in ("app", "web", "plugins"):
        shutil.copytree(ROOT / folder, target / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (target / "discord").mkdir()
    shutil.copy2(ROOT / "discord" / "stt.py", target / "discord" / "stt.py")
    if (ROOT / "data" / "models.json").is_file():
        shutil.copy2(ROOT / "data" / "models.json", target / "data" / "models.json")
    if (ROOT / "data" / "memory.db").is_file():     # a consistent snapshot; the source is opened read-only
        source = sqlite3.connect(f"file:{(ROOT / 'data' / 'memory.db').as_posix()}?mode=ro", uri=True)
        copy = sqlite3.connect(target / "data" / "memory.db")
        source.backup(copy)
        copy.close()
        source.close()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    cfg.update(port=port, cli_debug=True, listen_hotkey="", stop_hotkey="", web_hostname="",
               status_hostname="", anthropic_key_file="", service_repair={"enabled": False})
    (target / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    server = target / "app" / "server.py"
    code = server.read_bytes()
    if JOBS_LINE not in code:
        sys.exit("app/server.py no longer starts the plugins' jobs the way this script expects; update JOBS_LINE.")
    server.write_bytes(code.replace(JOBS_LINE, b"    pass  # reply_timing.py: no background jobs in a copy"))
    print(f"A copy of Nova is in {target}, on port {port}. Start it from PowerShell with:\n\n"
          f"  $env:LOCALAPPDATA = '{target / 'localappdata'}'; $env:ANTHROPIC_API_KEY = ''\n"
          f"  cd '{target}'; & '{sys.executable}' -m app.server --no-browser\n\n"
          "Speech recognition on the graphics card needs a link to the real libraries first (optional):\n"
          f"  cmd /c mklink /J \"{target / 'localappdata' / 'waifu' / 'discord-bridge' / 'cuda'}\" "
          "\"%LOCALAPPDATA%\\waifu\\discord-bridge\\cuda\"\n"
          "(make its parent folder first, and remove the link with `cmd /c rmdir` before deleting the copy.)")


async def first_sound(http, base, text):
    started = time.perf_counter()
    async with http.stream("POST", base + "/api/tts", json={"text": text, "emotion": "neutral"}) as response:
        async for chunk in response.aiter_bytes():
            if chunk:
                return (time.perf_counter() - started) * 1000
    return None


async def run(port: int, messages):
    import httpx
    import websockets

    base = f"http://127.0.0.1:{port}"
    show = lambda value: "    -" if value is None else f"{value:5.0f}"  # noqa: E731
    async with httpx.AsyncClient(timeout=60, headers={"Origin": base}) as http, websockets.connect(
        f"ws://127.0.0.1:{port}/ws", origin=base, max_size=None
    ) as ws:
        for message in messages:
            started = time.perf_counter()
            await ws.send(json.dumps({"type": "user", "text": message}))
            text, first, sentence, answer, ran, tools, speaking, now = "", None, None, None, False, [], None, 0.0
            while True:
                event = json.loads(await ws.recv())
                now = (time.perf_counter() - started) * 1000
                kind = event.get("type")
                if kind == "delta":
                    text += event["text"]
                    words = TAG.sub("", text)
                    if first is None and words.strip():
                        first = now
                    if ran and answer is None and TAG.sub("", event["text"]).strip():
                        answer = now
                    end = SENTENCE.search(text)
                    if sentence is None and end:
                        sentence = now
                        speaking = asyncio.create_task(first_sound(http, base, TAG.sub("", text[:end.end()]).strip()))
                elif kind == "tool_start":
                    tools.append(f"{event['name']} {now:.0f}")
                elif kind == "tool_result":
                    tools.append(f"-{now:.0f}")
                    ran, answer = True, None
                elif kind == "error":
                    text += f" <error: {event.get('message')}>"
                elif kind == "done":
                    break
            sound = await speaking if speaking else None
            heard = sentence + sound if sentence is not None and sound is not None else None
            print(f"first word {show(first)}  sentence {show(sentence)}  heard {show(heard)}"
                  + (f"  tools {' '.join(tools)}  answer {show(answer)}" if tools else "")
                  + f"  done {show(now)}\n    you: {message}\n    her: {text.strip()[:240]}", flush=True)
            await asyncio.sleep(2.5)    # she puts the process back on the chat model between turns


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) >= 2 and args[0] == "setup":
        return setup(Path(args[1]).resolve(), int(args[2]) if len(args) > 2 else 18791)
    if len(args) >= 3 and args[0] == "run":
        port = int(args[1])
        try:
            live = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig")).get("port")
        except (OSError, ValueError):
            live = None
        if port == live and "--live" not in sys.argv:
            sys.exit(f"Port {port} is the real Nova: these messages would join your conversation. "
                     "Use a copy (setup), or add --live if that is what you want.")
        return asyncio.run(run(port, args[2:]))
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
