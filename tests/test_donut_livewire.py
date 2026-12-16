"""EVE livewire through donut (plugins/donut_livewire.py).

Nothing here reaches a game client. The checks run donut's real `reader.livewire check`
(offline: a Python 2.7 compile and the deny list) when a donut checkout with it is found
(DONUT_REPO, else the default place); loads that pass the checks are answered by a fake
runner. The log goes to a scratch folder (HX_LIVEWIRE_DIR), never the real one.
"""
import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import llm, taint, toolkit, tools  # noqa: F401 (llm loads the plugins in order)

GOOD = '''"""Counts while it runs."""
EXPORTS = ["hx_greeter_status"]

def hx_greeter_status():
    return {"ticks": lw.state.get("ticks", 0)}

def start():
    while lw.alive:
        lw.state["ticks"] = lw.state.get("ticks", 0) + 1
        lw.sleep(5)
'''


def handler(name):
    return toolkit.registry[name].handler


def run(coro):
    return asyncio.run(coro)


def donut_repo():
    folder = os.environ.get("DONUT_REPO")
    repo = Path(folder) if folder else Path.home() / "Desktop" / "Infrastructure" / "donut.spherein.space"
    return repo if (repo / "reader" / "livewire.py").is_file() else None


class Registered(unittest.TestCase):
    def test_tools_and_approval(self):
        self.assertEqual(tools.approval_level("donut_livewire"), "always")
        self.assertEqual(tools.approval_level("donut_livewire_check"), "safe")
        self.assertEqual(tools.approval_level("donut_livewire_guide"), "safe")

    def test_risk_names_the_client(self):
        self.assertIn("inside the user's EVE client", toolkit.risk("donut_livewire", {"action": "load", "name": "A"}))
        self.assertIn("stops a module", toolkit.risk("donut_livewire", {"action": "unload", "name": "A"}))

    def test_family_members(self):
        self.assertEqual(tools.resolve_call("game_bot", {"game": "eve", "action": "hotwire", "name": "A", "source": "x"}),
                         ("donut_livewire", {"action": "load", "name": "A", "source": "x"}))
        self.assertEqual(tools.resolve_call("game_bot", {"game": "eve", "action": "modules"}),
                         ("donut_livewire_check", {"action": "list"}))
        self.assertEqual(tools.resolve_call("game_bot", {"game": "eve", "action": "unload", "name": "A"}),
                         ("donut_livewire", {"action": "unload", "name": "A"}))

    def test_taint(self):
        self.assertIn("donut_livewire", taint.ACTING)
        self.assertIn("donut_livewire_check", taint.HARMLESS)
        self.assertEqual(taint.SOURCE_WHEN["donut_livewire"], ("action", {"call"}))


class ChecksBeforeAnythingRuns(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(cfg={"donut_repo": str(Path(tempfile.gettempdir()) / "no-donut-here")})

    def test_bad_names_and_sizes_never_start_donut(self):
        calls = []

        async def fake(*a, **k):
            calls.append(a)
            return {"ok": True}, None
        with patch.dict(handler("donut_livewire").__globals__, {"_run": fake}):
            self.assertIn("letters", run(handler("donut_livewire")({"name": "../x", "source": GOOD}, self.ctx)))
            self.assertIn("empty", run(handler("donut_livewire")({"name": "A", "source": "  "}, self.ctx)))
            self.assertIn("too long", run(handler("donut_livewire")({"name": "A", "source": "#" * 200_000}, self.ctx)))
            self.assertIn("JSON list", run(handler("donut_livewire")({"action": "call", "name": "A", "func": "f",
                                                                      "args": "{"}, self.ctx)))
        self.assertEqual(calls, [])

    def test_missing_checkout_is_said(self):
        said = run(handler("donut_livewire")({"name": "A", "source": GOOD}, self.ctx))
        self.assertIn("donut_repo", said)

    def test_a_load_passes_its_answer_back(self):
        async def fake(ctx, args, source=None):
            self.assertEqual(args[:3], ["load", "--name", "Greeter"])
            self.assertEqual(source, GOOD)
            return {"ok": True, "name": "Greeter", "replaced": False, "started": True}, None
        with patch.dict(handler("donut_livewire").__globals__, {"_run": fake}):
            said = run(handler("donut_livewire")({"name": "Greeter", "source": GOOD}, self.ctx))
        self.assertTrue(said.startswith("ok"), said)
        self.assertIn('"started": true', said)


class RealChecks(unittest.TestCase):
    """donut's own checks, offline (needs a checkout with reader/livewire.py and C:\\Python27)."""

    def setUp(self):
        repo = donut_repo()
        if repo is None:
            self.skipTest("no donut checkout with reader/livewire.py (set DONUT_REPO)")
        self.scratch = tempfile.mkdtemp(prefix="nova_livewire_")
        self.env = patch.dict(os.environ, {"HX_LIVEWIRE_DIR": self.scratch})
        self.env.start()
        self.ctx = SimpleNamespace(cfg={"donut_repo": str(repo)})

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.scratch, ignore_errors=True)

    def test_a_good_module_passes(self):
        said = run(handler("donut_livewire_check")({"action": "check", "name": "Greeter", "source": GOOD}, self.ctx))
        self.assertIn("Passed every check", said)
        self.assertIn("hx_greeter_status", said)

    def test_a_socket_module_is_refused_with_the_line(self):
        said = run(handler("donut_livewire_check")({"action": "check", "name": "Bad",
                                                    "source": "import socket\n"}, self.ctx))
        self.assertIn("Refused", said)
        self.assertIn("line 1", said)

    def test_a_refused_load_never_reaches_a_client(self):
        said = run(handler("donut_livewire")({"name": "Bad", "source": "import os\nx = os.environ\n"}, self.ctx))
        self.assertIn("Refused before anything was sent", said)
        self.assertTrue((Path(self.scratch) / "log.jsonl").is_file())

    def test_the_guide(self):
        said = run(handler("donut_livewire_guide")({}, self.ctx))
        self.assertIn("EXPORTS", said)


if __name__ == "__main__":
    unittest.main()
