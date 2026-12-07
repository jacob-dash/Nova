"""The Minecraft plugin against stand-ins for the mod's and ZenithProxy's command channels."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from plugins import minecraft_nova as mc

MODULES = [
    {"name": "Fly", "category": "Movement", "enabled": True, "about": "Flies.", "key": "g", "settings": [{"name": "speed", "value": 2.0}, {"name": "glide", "value": False}]},
    {"name": "ESP", "category": "Render", "enabled": False, "about": "Boxes.", "key": "none", "settings": []},
    {"name": "Zap", "category": "Hot", "enabled": False, "about": "Hot one.", "hot": True, "settings": []},
]


class Game:
    """Speaks the mod's protocol: HELLO <token>, then a JSON line with end:true per command."""

    def __init__(self, folder, token="t" * 48, answers=None, name=None):
        self.folder, self.token, self.seen = Path(folder), token, []
        self.answers = answers or {}
        self.name = name

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{self.name or port}.json").write_text(json.dumps({"port": port, "token": self.token, "started": 1, "dev": False}))
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    async def serve(self, reader, writer):
        hello = (await reader.readline()).decode().strip()
        if hello != f"HELLO {self.token}":
            writer.write(b'{"error":"who are you"}\n')
            writer.close()
            return
        writer.write(b'{"hello":"ok"}\n')
        n = 0
        while line := (await reader.readline()).decode().strip():
            self.seen.append(line)
            n += 1
            if line in self.answers:
                answer = self.answers[line]
            elif line == "modules":
                answer = {"modules": MODULES}
            elif line == "status":
                answer = {"status": {"account": "Steve", "inWorld": True, "x": 10.0, "y": 64.0, "z": -3.0, "dimension": "minecraft:overworld", "health": 20, "players": 3}}
            elif line.startswith("zenith "):
                answer = {"lines": []}
            else:
                answer = {"lines": [f"ran {line}"]}
            writer.write((json.dumps({**answer, "cmd": n, "end": True}) + "\n").encode())
            await writer.drain()
        writer.close()


class MinecraftNova(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.control = root / "nova" / "control"
        self.control.mkdir(parents=True)
        self.kit = root / "kit"
        self.panel = root / "panel" / "control"
        self.ctx = SimpleNamespace(cfg={"minecraft_control": str(self.control), "minecraft_hotkit": str(self.kit),
                                        "zenith_control": str(self.panel)})

    def make_kit(self):
        (self.kit / "hotkit" / "src" / "main" / "java" / "nova" / "hot").mkdir(parents=True)
        (self.kit / "gradlew.bat").write_text("")

    async def test_no_game(self):
        self.assertIn("not running", await mc.minecraft_modules({}, self.ctx))
        self.assertIn("not running", await mc.minecraft_command({"command": "toggle fly"}, self.ctx))

    async def test_overview_and_category(self):
        async with Game(self.control):
            overview = await mc.minecraft_modules({}, self.ctx)
            self.assertIn("Account Steve: at 10, 64, -3 in minecraft:overworld", overview)
            self.assertIn("Movement: Fly*", overview)
            self.assertIn("Render: ESP", overview)
            self.assertIn("Hot: Zap(hot)", overview)
            one = await mc.minecraft_modules({"category": "movement"}, self.ctx)
            self.assertIn("Fly [on, key g] Flies. | speed=2, glide=off", one)
            self.assertNotIn("ESP", one)
            self.assertIn("There are: Movement, Render, Hot", await mc.minecraft_modules({"category": "nope"}, self.ctx))

    async def test_command_goes_through_as_one_line(self):
        async with Game(self.control) as game:
            self.assertEqual(await mc.minecraft_command({"command": "#toggle fly on\nsay hi"}, self.ctx), "ran toggle fly on say hi")
            self.assertEqual(game.seen, ["toggle fly on say hi"])

    async def test_zenith_commands(self):
        async with Game(self.control) as game:
            self.assertIn("game's chat", await mc.minecraft_command({"command": "zenith antiAFK on"}, self.ctx))
            self.assertIn("theirs to type", await mc.minecraft_command({"command": "z pc key"}, self.ctx))
            self.assertEqual(game.seen, ["zenith antiAFK on"])

    async def test_wrong_token_is_not_a_game(self):
        async with Game(self.control) as game:
            for file in self.control.glob("*.json"):
                data = json.loads(file.read_text())
                data["token"] = "wrong"
                file.write_text(json.dumps(data))
            self.assertIn("did not answer", await mc.minecraft_command({"command": "modules x"}, self.ctx))
            self.assertEqual(game.seen, [])

    def test_risky_commands_are_named(self):
        self.assertIsNone(mc._command_risk({"command": "toggle fly"}, self.ctx))
        self.assertIn("chat", mc._command_risk({"command": "say hello"}, self.ctx))
        self.assertIn("ZenithProxy", mc._command_risk({"command": "zenith antiAFK on"}, self.ctx))
        self.assertIn("stasis", mc._command_risk({"command": "pull mybase"}, self.ctx))

    async def test_hotwire_checks_the_source_before_anything_runs(self):
        good = "package nova.hot;\npublic class Zap extends Module {}"
        self.assertIn("letters", await mc.minecraft_hotwire({"name": "../x", "java_source": good}, self.ctx))
        self.assertIn("package nova.hot", await mc.minecraft_hotwire({"name": "Zap", "java_source": "public class Zap extends Module {}"}, self.ctx))
        self.assertIn("class Zap extends Module", await mc.minecraft_hotwire({"name": "Zap", "java_source": "package nova.hot;\nclass Other {}"}, self.ctx))
        self.assertIn("too long", await mc.minecraft_hotwire({"name": "Zap", "java_source": good + " " * mc.MAX_SOURCE}, self.ctx))
        self.assertIn("minecraft_hotkit", await mc.minecraft_hotwire({"name": "Zap", "java_source": good}, self.ctx))

    async def fake_build(self, ok=True):
        async def build(kit, name):
            if ok:
                out = Path(kit) / "hotkit" / "build" / "libs"
                out.mkdir(parents=True, exist_ok=True)
                (out / f"{name}.jar").write_bytes(b"new jar")
            return ok, "" if ok else "Zap.java:3: error: ';' expected"
        return build

    async def test_hotwire_builds_copies_and_loads(self):
        self.make_kit()
        good = "package nova.hot;\npublic class Zap extends Module {}"
        async with Game(self.control, answers={"hot load Zap": {"lines": ["Loaded Zap (Hot)."]}}) as game:
            with mock.patch.object(mc, "_build", await self.fake_build()):
                answer = await mc.minecraft_hotwire({"name": "Zap", "java_source": good}, self.ctx)
            self.assertIn("Loaded Zap (Hot).", answer)
            self.assertEqual((self.control.parent / "hot" / "Zap.jar").read_bytes(), b"new jar")
            self.assertEqual(game.seen, ["hot list", "hot load Zap"])

    async def test_hotwire_compile_error_keeps_what_was_there(self):
        self.make_kit()
        file = self.kit / "hotkit" / "src" / "main" / "java" / "nova" / "hot" / "Zap.java"
        file.write_text("old source")
        async with Game(self.control):
            with mock.patch.object(mc, "_build", await self.fake_build(ok=False)):
                answer = await mc.minecraft_hotwire({"name": "Zap", "java_source": "package nova.hot;\npublic class Zap extends Module { x }"}, self.ctx)
        self.assertIn("did not compile", answer)
        self.assertIn("';' expected", answer)
        self.assertEqual(file.read_text(), "old source")

    async def test_hotwire_load_failure_puts_the_old_jar_back(self):
        self.make_kit()
        hot = self.control.parent / "hot"
        hot.mkdir()
        (hot / "Zap.jar").write_bytes(b"old jar")
        async with Game(self.control, answers={"hot load Zap": {"lines": ["Zap did not load: java.lang.NoSuchMethodError"]}}):
            with mock.patch.object(mc, "_build", await self.fake_build()):
                answer = await mc.minecraft_hotwire({"name": "Zap", "java_source": "package nova.hot;\npublic class Zap extends Module {}"}, self.ctx)
        self.assertIn("did not load", answer)
        self.assertIn("still running", answer)
        self.assertEqual((hot / "Zap.jar").read_bytes(), b"old jar")
        self.assertFalse((self.kit / "hotkit" / "src" / "main" / "java" / "nova" / "hot" / "Zap.java").exists())

    def test_guide_says_where_it_looked(self):
        self.assertIn("minecraft_hotkit", mc.minecraft_module_guide({}, self.ctx))

    async def test_zenith_questions_go_to_the_panels_bots(self):
        self.panel.mkdir(parents=True)
        (self.panel.parent / "instances.json").write_text(json.dumps([{"id": "c72b", "name": "niceposter", "token": "secret"}]))
        answers = {"bridge online": {"lines": ["2 online: Alex, Steve"]}, "bridge seen Alex": {"lines": ["Alex is online now."]}}
        async with Game(self.panel, answers=answers, name="c72b") as bot:
            self.assertEqual(await mc.minecraft_zenith({"question": "online"}, self.ctx), "2 online: Alex, Steve")
            self.assertEqual(await mc.minecraft_zenith({"question": "seen", "player": "Alex", "bot": "NicePoster"}, self.ctx), "Alex is online now.")
            self.assertIn("No ZenithProxy bot called other", await mc.minecraft_zenith({"question": "online", "bot": "other"}, self.ctx))
            self.assertIn("needs a Minecraft name", await mc.minecraft_zenith({"question": "seen", "player": "bad name!"}, self.ctx))
            self.assertIn("one of", await mc.minecraft_zenith({"question": "dance"}, self.ctx))
            self.assertEqual(bot.seen, ["bridge online", "bridge seen Alex"])

    async def test_zenith_with_no_panel(self):
        self.assertIn("No ZenithProxy bot is running", await mc.minecraft_zenith({"question": "online"}, self.ctx))


if __name__ == "__main__":
    unittest.main()
