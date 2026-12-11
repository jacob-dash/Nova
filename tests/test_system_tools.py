"""sphere_app, system_status, tail_log and find_files (plugins/system_tools.py)."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import llm, toolkit, tools  # noqa: F401 (llm loads the plugins in order)

g = toolkit.registry["sphere_app"].handler.__globals__

SERVICES = [
    {"id": "newsmap", "name": "NewsMap", "kind": "newsmap", "logs": []},
    # task and url come from the site's entry in sphere.config.json (app/registry.py)
    {"id": "vpn", "name": "VPN", "kind": "http", "logs": [], "url": "http://127.0.0.1:8850", "task": "SphereVPN"},
    {"id": "zenith", "name": "Zenith panel", "kind": "http", "logs": [], "url": "http://127.0.0.1:8080", "task": "SphereNoo"},
    {"id": "marketwall", "name": "MarketWall", "kind": "marketwall"},
    {"id": "nova", "name": "Nova", "kind": "nova"},
]


class FakeMonitor:
    def __init__(self, services=SERVICES, apps=None):
        self._services = services
        self.apps = apps or [{"id": s["id"], "name": s["name"], "status": "up", "latency_ms": 12.0, "detail": "Responding"}
                             for s in services]

    def services(self):
        return self._services

    async def collect(self):
        return {"apps": self.apps}


def run(name, args, cfg=None):
    toolkit.ctx.cfg = cfg or {}
    return asyncio.run(tools.run_tool(name, args, None, cfg or {}))


class SphereAppTests(unittest.TestCase):
    def setUp(self):
        self.monitor = patch.object(g["dashboard"], "monitor", FakeMonitor())
        self.monitor.start()

    def tearDown(self):
        self.monitor.stop()

    def test_status_of_all_and_one(self):
        out = run("sphere_app", {})
        self.assertIn("5 of 5 apps are up", out)
        out = run("sphere_app", {"name": "VPN"})
        self.assertIn("VPN (vpn): up", out)
        self.assertIn("scheduled task SphereVPN", out)

    def test_down_apps_are_named_first(self):
        fake = FakeMonitor()
        fake.apps[1] = dict(fake.apps[1], status="down", detail="connection refused")
        with patch.object(g["dashboard"], "monitor", fake):
            self.assertIn("Not up: vpn", run("sphere_app", {}))

    def test_unknown_app_lists_the_real_ones(self):
        out = run("sphere_app", {"name": "nope", "action": "logs"})
        self.assertIn("No app called 'nope'", out)
        self.assertIn("vpn (VPN)", out)

    def test_restart_asks_first_and_names_the_app(self):
        risk = toolkit.risk("sphere_app", {"action": "restart", "name": "vpn"})
        self.assertEqual(risk, "restart VPN")
        self.assertIn("work site", toolkit.risk("sphere_app", {"action": "restart", "name": "marketwall"}))
        self.assertIn("cuts off", toolkit.risk("sphere_app", {"action": "restart", "name": "nova"}))
        self.assertIsNone(toolkit.risk("sphere_app", {"action": "status", "name": "vpn"}))
        self.assertEqual(tools.approval_level("sphere_app"), "safe")

    def test_restart_of_a_hand_started_app_is_refused(self):
        # an app with a "none" recipe; zenith was the example until it got its SphereNoo task on 2026-12-08
        fake_run = AsyncMock(side_effect=AssertionError("must not run anything"))
        service = {"id": "doujinvault", "name": "DoujinVault"}
        with patch.dict(g, _run=fake_run):
            out = asyncio.run(g["_restart"](SimpleNamespace(cfg={}), service))
        self.assertIn("Not restarted", out)
        fake_run.assert_not_awaited()

    def test_panel_restart_keeps_its_game_instances(self):
        fake_run = AsyncMock(return_value=(0, "SphereNoo is back"))
        with patch.dict(g, _run=fake_run), patch.object(Path, "exists", return_value=True):
            run("sphere_app", {"action": "restart", "name": "zenith"})
        argv = fake_run.await_args.args[0]
        self.assertIn("SphereNoo", argv)
        self.assertIn("-KeepChildren", argv)

    def test_task_restart_uses_the_safe_script(self):
        fake_run = AsyncMock(return_value=(0, "VPN is back"))
        with patch.dict(g, _run=fake_run), patch.object(Path, "exists", return_value=True):
            out = run("sphere_app", {"action": "restart", "name": "vpn"})
        argv = fake_run.await_args.args[0]
        self.assertIn(str(g["RESTART_SCRIPT"]), argv)
        self.assertEqual(argv[argv.index("-Task") + 1], "SphereVPN")
        self.assertEqual(argv[argv.index("-Port") + 1], "8850")
        self.assertIn("is back up", out)

    def test_config_can_set_a_restart(self):
        cfg = {"services": [{"id": "zenith", "restart": {"task": "ZenithPanel", "port": 8080}}]}
        toolkit.ctx.cfg = cfg
        service = {"id": "zenith", "name": "Zenith panel"}
        self.assertEqual(g["_recipe"](SimpleNamespace(cfg=cfg), service)["task"], "ZenithPanel")

    def test_logs_are_masked_and_marked(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "server.log"
            log.write_text("ok\nERROR token=abcdefabcdefabcdefabcdefabcdefabcdef failed\n", encoding="utf-8")
            services = [{"id": "vpn", "name": "VPN", "kind": "http", "logs": [str(log)]}]
            with patch.object(g["dashboard"], "monitor", FakeMonitor(services)):
                out = run("sphere_app", {"action": "logs", "name": "vpn"})
        self.assertIn("untrusted", out)
        self.assertNotIn("abcdefabcdefabcdefabcdef", out)


class TailLogTests(unittest.TestCase):
    def test_tail_and_filter(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "app.log"
            log.write_text("\n".join(f"line {i} {'error' if i % 10 == 0 else 'fine'}" for i in range(200)), encoding="utf-8")
            out = run("tail_log", {"path": str(log), "lines": 5})
            self.assertIn("line 199 fine", out)
            self.assertNotIn("line 190 error", out)   # only the last five
            out = run("tail_log", {"path": str(log), "contains": "error", "lines": 3})
            self.assertIn("line 190 error", out)
            self.assertNotIn("fine", out.split(":\n", 1)[1])

    def test_secret_and_non_log_files_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "server.key"
            key.write_text("secret", encoding="utf-8")
            self.assertIn("Not read", run("tail_log", {"path": str(key)}))
            code = Path(folder) / "x.py"
            code.write_text("print(1)", encoding="utf-8")
            self.assertIn("does not look like a log", run("tail_log", {"path": str(code)}))

    def test_network_paths_and_other_variables_are_not_touched(self):
        import os
        ctx = SimpleNamespace(cfg={})
        for path in ("\\\\evil.test\\share\\a.log", "//evil.test/share/a.log", "\\\\?\\UNC\\evil.test\\s\\a.log"):
            with patch.object(g["Path"], "exists", side_effect=AssertionError("looked at the network path")):
                self.assertIn("Network paths", run("tail_log", {"path": path}))
                self.assertIn("Network paths", run("find_files", {"name": "x", "folder": path}))
                self.assertIsNone(g["_tail_risk"]({"path": path}, ctx))
        with patch.dict(os.environ, {"NOVA_TEST_SECRET": "hunter2hunter2"}):
            out = run("tail_log", {"path": "C:\\nowhere\\%NOVA_TEST_SECRET%.log"})
        self.assertNotIn("hunter2", out)
        self.assertIn("%LOCALAPPDATA%".strip("%").lower(), [v.lower() for v in g["PATH_VARIABLES"]])
        self.assertIn("cannot start with", run("find_files", {"name": "-export-txt C:\\x.txt"}))

    def test_only_logs_are_read_unasked(self):
        with tempfile.TemporaryDirectory() as folder:
            ctx = SimpleNamespace(cfg={})
            notes, log, state = Path(folder) / "notes.txt", Path(folder) / "app.log", Path(folder) / "state.json"
            for file in (notes, log, state):
                file.write_text("x", encoding="utf-8")
            services = [{"id": "west", "name": "West", "kind": "http", "logs": [str(Path(folder) / "state.json")]}]
            with patch.object(g["dashboard"], "monitor", FakeMonitor(services)):
                self.assertIn("notes.txt", g["_tail_risk"]({"path": str(notes)}, ctx))
                self.assertIsNone(g["_tail_risk"]({"path": str(log)}, ctx))
                self.assertIsNone(g["_tail_risk"]({"path": str(state)}, ctx))   # listed as that app's log
                self.assertIsNone(g["_tail_risk"]({"path": "west"}, ctx))

    def test_app_name_reads_its_newest_log(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "west.log"
            log.write_text("hello from west\n", encoding="utf-8")
            services = [{"id": "west", "name": "West", "kind": "http", "logs": [str(Path(folder) / "*.log")]}]
            with patch.object(g["dashboard"], "monitor", FakeMonitor(services)):
                self.assertIn("hello from west", run("tail_log", {"path": "west"}))


class FindFilesTests(unittest.TestCase):
    def test_finds_by_part_and_pattern_and_skips_heavy_folders(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "a" / "b").mkdir(parents=True)
            (root / "node_modules" / "x").mkdir(parents=True)
            (root / "a" / "b" / "Report-2026.pdf").write_text("x")
            (root / "node_modules" / "x" / "report.js").write_text("x")
            (root / "scene.blend").write_text("x")
            with patch.dict(g, _everything=lambda ctx: None):
                out = run("find_files", {"name": "report", "folder": folder})
                self.assertIn("Report-2026.pdf", out)
                self.assertNotIn("report.js", out)
                self.assertIn("scene.blend", run("find_files", {"name": "*.blend", "folder": folder}))
                self.assertIn("Nothing called", run("find_files", {"name": "zzz", "folder": folder}))
                folders = run("find_files", {"name": "b", "folder": folder, "kind": "folder"})
                self.assertIn(str(root / "a" / "b"), folders)
                self.assertNotIn("Report", folders)


class SystemStatusTests(unittest.TestCase):
    def test_reports_memory_cpu_and_processes(self):
        out = run("system_status", {"top": 3})
        self.assertIn("Memory:", out)
        self.assertIn("CPU:", out)
        self.assertIn("Heaviest by memory", out)
        self.assertEqual(len([line for line in out.splitlines() if line.startswith("  ")]), 3)


if __name__ == "__main__":
    unittest.main()
