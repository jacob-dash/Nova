"""The Hytale plugin against a stand-in for the Meridian proxy's command channel."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from plugins import hytale_nova as hy

MODULES = [
    {"name": "Fly", "word": "fly", "category": "Movement", "enabled": True, "about": "Flies.",
     "settings": [{"name": "Speed", "type": "number", "value": "2x", "set": "fly speed <number>"}]},
    {"name": "ESP", "word": "esp", "category": "Render", "enabled": False, "about": "Boxes.", "settings": []},
    {"name": "Greeter", "word": "greeter", "category": "Hot", "enabled": False, "about": "Greets.", "hot": True, "error": "on_tick: boom",
     "settings": [{"name": "loud", "label": "Loud", "type": "bool", "value": True}, {"name": "delay", "type": "number", "value": 2.0, "min": 0, "max": 30}]},
]
GOOD = 'describe("Chat", "Greets.");\nfn on_tick() { }\n'


class Proxy:
    """Speaks the proxy's protocol: HELLO <token>, then a JSON line with end:true per command."""

    def __init__(self, folder, token="t" * 48, old=False):
        self.folder, self.token, self.old, self.seen = Path(folder), token, old, []

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        (self.folder / f"{port}.json").write_text(json.dumps({"port": port, "token": self.token, "started": 1, "mode": "multiplex", "version": "1.62.0"}))
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    def answer(self, line):
        hot = self.folder.parent / "hot"
        about = {"dir": str(hot), "files": sorted(f.stem for f in hot.glob("*.rhai")), "loaded": []}
        if self.old:
            return {"error": "no module 'json'"} if line == "modules json" else {"error": f"unknown command '{line.split()[0]}' (try help)"}
        if line == "modules json":
            return {"modules": MODULES}
        if line == "status":
            return {"status": {"game": "hytale", "attached": True, "account": "Jacob", "inWorld": True, "x": 10, "y": 64, "z": -3, "health": 80.0, "healthMax": 100.0, "players": 12, "inView": 2}}
        if line == "guide":
            return {"guide": "# Writing a hot module (from the proxy)"}
        if line == "guide example":
            return {"guide": "// Watcher (from the proxy)"}
        if line == "hot list":
            return {"lines": ["No hot modules are loaded."], "ok": True, "hot": about}
        if line.startswith("hot load "):
            name = line.split()[2]
            source = (hot / f"{name}.rhai").read_text(encoding="utf-8")
            if "broken" in source:
                return {"lines": [f"{name}.rhai does not compile: Unexpected ';' (line 2, position 9)"], "ok": False, "hot": about}
            return {"lines": [f"{name} loaded (Chat; hooks: on_tick). It is off: $toggle {name.lower()} on switches it on."], "ok": True, "hot": about}
        return {"lines": [f"ran {line}"]}

    async def serve(self, reader, writer):
        hello = (await reader.readline()).decode().strip()
        if hello != f"HELLO {self.token}":
            writer.write(b'{"error":"who are you"}\n')
            writer.close()
            return
        writer.write(b'{"hello":"ok","proxy":"rust"}\n')
        n = 0
        while line := (await reader.readline()).decode().strip():
            self.seen.append(line)
            n += 1
            writer.write((json.dumps({**self.answer(line), "cmd": n, "end": True}) + "\n").encode())
            await writer.drain()
        writer.close()


class HytaleNova(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.control = Path(self.tmp.name) / "Hytale" / "control"
        self.control.mkdir(parents=True)
        self.hot = self.control.parent / "hot"
        self.ctx = SimpleNamespace(cfg={"hytale_control": str(self.control), "hytale_source": str(Path(self.tmp.name) / "src")})

    async def test_no_proxy(self):
        self.assertIn("not running", await hy.hytale_modules({}, self.ctx))
        self.assertIn("not running", await hy.hytale_command({"command": "toggle fly"}, self.ctx))
        self.assertIn("not running", await hy.hytale_hotwire({"name": "Zap", "source": GOOD}, self.ctx))
        self.assertFalse(self.hot.exists(), "nothing is written with no proxy to load it")

    def test_the_control_folder_is_found_as_the_dashboard_finds_it(self):
        ctx = SimpleNamespace(cfg={"game_link": r"D:\Games\Hytale\control"})
        self.assertEqual(hy._control_dir(ctx), Path(r"D:\Games\Hytale\control"))
        env = Path(self.tmp.name) / "discord.env"
        env.write_text('OTHER=1\nDISCORD_GAME_LINK="E:\\Hytale\\control"\n', encoding="utf-8")
        self.assertEqual(hy._control_dir(SimpleNamespace(cfg={"discord_env": str(env)})), Path(r"E:\Hytale\control"))
        missing = SimpleNamespace(cfg={"discord_env": str(Path(self.tmp.name) / "none.env")})
        self.assertEqual(hy._control_dir(missing), Path.home() / "Desktop" / "Hytale" / "control")

    async def test_overview_and_category(self):
        async with Proxy(self.control) as proxy:
            overview = await hy.hytale_modules({}, self.ctx)
            self.assertIn("Account Jacob: at 10, 64, -3, health 80 of 100, 12 players listed, 2 in view", overview)
            self.assertIn("Movement: Fly*", overview)
            self.assertIn("Render: ESP", overview)
            self.assertIn("Hot: Greeter(hot)", overview)
            one = await hy.hytale_modules({"category": "movement"}, self.ctx)
            self.assertIn("Fly (fly) [on] Flies. | Speed=2x [fly speed <number>]", one)
            self.assertNotIn("ESP", one)
            hot = await hy.hytale_modules({"category": "Hot"}, self.ctx)
            self.assertIn("Greeter (greeter, hot) [off, failed: on_tick: boom] Greets. | loud=on, delay=2", hot)
            self.assertIn("No category 'nowhere'", await hy.hytale_modules({"category": "nowhere"}, self.ctx))
            self.assertEqual(proxy.seen[:2], ["status", "modules json"])
            self.assertNotIn(proxy.token, overview + one + hot)

    async def test_an_older_proxy_is_named_as_such(self):
        async with Proxy(self.control, old=True):
            self.assertIn("older than 1.62", await hy.hytale_modules({}, self.ctx))
            self.assertIn("older than 1.62", await hy.hytale_hotwire({"name": "Zap", "source": GOOD}, self.ctx))
            self.assertFalse(self.hot.exists())

    async def test_command_goes_through_as_one_nova_line(self):
        async with Proxy(self.control) as proxy:
            self.assertEqual(await hy.hytale_command({"command": "$toggle fly on\nfriends"}, self.ctx), "ran nova toggle fly on friends")
            self.assertEqual(proxy.seen, ["nova toggle fly on friends"])
            self.assertIn("hytale_modules", await hy.hytale_command({"command": "modules"}, self.ctx))
            self.assertIn("1 to", await hy.hytale_command({"command": "x" * 500}, self.ctx))

    async def test_secrets_are_not_mine_to_send(self):
        async with Proxy(self.control) as proxy:
            for command in ("crypt key hunter2", "$CRYPT", "pc secret abc", "e hello there", "party join x y"):
                self.assertIn("theirs to type", await hy.hytale_command({"command": command}, self.ctx))
            self.assertEqual(proxy.seen, [])

    async def test_wrong_token_is_not_a_proxy(self):
        async with Proxy(self.control) as proxy:
            for file in self.control.glob("*.json"):
                data = json.loads(file.read_text())
                data["token"] = "wrong"
                file.write_text(json.dumps(data))
            self.assertIn("did not answer", await hy.hytale_command({"command": "friends"}, self.ctx))
            self.assertEqual(proxy.seen, [])

    def test_risky_commands_are_named(self):
        self.assertIsNone(hy._command_risk({"command": "toggle fly"}, self.ctx))
        self.assertIsNone(hy._command_risk({"command": "esp storage off"}, self.ctx))
        self.assertIn("public chat", hy._command_risk({"command": "toggle statbot on"}, self.ctx))
        self.assertIn("public chat", hy._command_risk({"command": "$statbot votereminder on"}, self.ctx))
        self.assertIn("leaves or rejoins", hy._command_risk({"command": "autolog disconnect"}, self.ctx))
        self.assertIn("leaves or rejoins", hy._command_risk({"command": "t relog"}, self.ctx))
        self.assertIn("Discord", hy._command_risk({"command": "toggle relay off"}, self.ctx))
        self.assertIn("script", hy._hotwire_risk({}, self.ctx))

    async def test_hotwire_checks_the_source_before_anything_is_written(self):
        async with Proxy(self.control) as proxy:
            self.assertIn("letters and digits", await hy.hytale_hotwire({"name": "../x", "source": GOOD}, self.ctx))
            self.assertIn("letters and digits", await hy.hytale_hotwire({"name": "Auto_Greet", "source": GOOD}, self.ctx))
            self.assertIn("no function", await hy.hytale_hotwire({"name": "Zap", "source": 'describe("Chat", "x");'}, self.ctx))
            self.assertIn("too long", await hy.hytale_hotwire({"name": "Zap", "source": GOOD + "//" + "x" * hy.MAX_SOURCE}, self.ctx))
            self.assertEqual(proxy.seen, [])
            self.assertFalse(self.hot.exists())

    async def test_hotwire_writes_the_file_and_has_the_proxy_load_it(self):
        async with Proxy(self.control) as proxy:
            said = await hy.hytale_hotwire({"name": "Zap", "source": GOOD}, self.ctx)
            self.assertIn("Zap loaded (Chat; hooks: on_tick). It is off", said)
            self.assertIn(str(self.hot / "Zap.rhai"), said)
            self.assertEqual((self.hot / "Zap.rhai").read_text(encoding="utf-8"), GOOD)
            self.assertEqual(proxy.seen, ["hot list", "hot load Zap"])
            # a second version under another case replaces the first: one file, one module
            await hy.hytale_hotwire({"name": "ZAP", "source": GOOD + "// two\n"}, self.ctx)
            self.assertEqual([f.name for f in self.hot.glob("*.rhai")], ["ZAP.rhai"])

    async def test_a_source_that_does_not_load_gives_the_reason_and_leaves_what_was_there(self):
        async with Proxy(self.control):
            said = await hy.hytale_hotwire({"name": "Zap", "source": "fn on_tick() {\n broken ; }"}, self.ctx)
            self.assertIn("It did not load:\nZap.rhai does not compile: Unexpected ';' (line 2, position 9)", said)
            self.assertEqual(list(self.hot.glob("*.rhai")), [], "a file that never loaded is not left to fail at the next start")
            await hy.hytale_hotwire({"name": "Zap", "source": GOOD}, self.ctx)
            said = await hy.hytale_hotwire({"name": "Zap", "source": "fn on_tick() {\n broken ; }"}, self.ctx)
            self.assertIn("still running", said)
            self.assertEqual((self.hot / "Zap.rhai").read_text(encoding="utf-8"), GOOD)

    async def test_the_guide_comes_from_the_running_proxy_else_from_the_source(self):
        self.assertIn("hytale_source", await hy.hytale_module_guide({}, self.ctx))
        src = Path(self.ctx.cfg["hytale_source"])
        src.mkdir()
        (src / "HOT.md").write_text("# Writing a hot module (from the source)", encoding="utf-8")
        (src / "HotExample.rhai").write_text("// Watcher (from the source)", encoding="utf-8")
        self.assertIn("from the source", await hy.hytale_module_guide({}, self.ctx))
        self.assertIn("Watcher (from the source)", await hy.hytale_module_guide({"part": "example"}, self.ctx))
        async with Proxy(self.control):
            self.assertIn("from the proxy", await hy.hytale_module_guide({"part": "api"}, self.ctx))
            self.assertIn("Watcher (from the proxy)", await hy.hytale_module_guide({"part": "Example"}, self.ctx))
        async with Proxy(self.control, old=True):
            self.assertIn("from the source", await hy.hytale_module_guide({}, self.ctx))


if __name__ == "__main__":
    unittest.main()
