"""The app/lookups registry against the places that repeat it: the Rust and
Node bridge tables, lookup.py, the plugin's tools and the MCP server."""
import asyncio
import importlib
import importlib.util
import inspect
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import lookups, mcp_lookups

ROOT = Path(__file__).resolve().parents[1]
RUST = (ROOT / "discord" / "src" / "text.rs").read_text(encoding="utf-8")
NODE = (ROOT / "discord" / "bridge.mjs").read_text(encoding="utf-8")


def quoted_list(source, start):
    block = source[source.index(start):]
    block = block[block.index("= ") + 2:]
    block = block[:block.index("];") + 1]
    return re.findall(r"['\"]([a-z0-9]+)['\"]", block)


class RegistryTest(unittest.TestCase):
    def test_every_module_has_report(self):
        for item in lookups.LOOKUPS:
            module = importlib.import_module(f"app.lookups.{item.module}")
            self.assertTrue(inspect.iscoroutinefunction(module.report), item.name)

    def test_aliases_are_unique(self):
        seen = [a for item in lookups.LOOKUPS for a in (item.name, *item.aliases)]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(len({i.tool for i in lookups.LOOKUPS}), len(lookups.LOOKUPS))

    def test_bridges_list_every_command(self):
        for item in lookups.LOOKUPS:
            for alias in (item.name, *item.aliases):
                self.assertIn(f'("{alias}", "{item.name}")', RUST, f"text.rs COMMANDS lacks {alias}")
                self.assertRegex(NODE, rf"[ {{]{alias}: '{item.name}'", f"bridge.mjs COMMANDS lacks {alias}")
            self.assertIn(f'("{item.name}", "{item.usage.replace(chr(34), chr(92) + chr(34))}")', RUST)
            self.assertIn(item.usage.replace("'", "\\'"), NODE)
        names = [i.name for i in lookups.LOOKUPS]
        private = [i.name for i in lookups.LOOKUPS if i.private]
        self.assertEqual(quoted_list(RUST, "pub const REGISTRY_LOOKUPS"), names)
        self.assertEqual(quoted_list(NODE, "const REGISTRY_LOOKUPS"), names)
        self.assertEqual(quoted_list(RUST, "const REGISTRY_PRIVATE"), private)
        self.assertEqual(quoted_list(NODE, "const REGISTRY_PRIVATE"), private)

    def test_lookup_py_runs_registry(self):
        spec = importlib.util.spec_from_file_location("nova_lookup_registry_test", ROOT / "discord" / "lookup.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for item in lookups.LOOKUPS:
            self.assertIn(item.name, module.LOOKUPS)
        with patch.object(lookups, "run", AsyncMock(return_value="ok")) as run:
            self.assertEqual(asyncio.run(module.LOOKUPS["vin"](["1HGCM82633A004352"])), "ok")
        self.assertEqual(run.call_args.args[:2], ("vin", "1HGCM82633A004352"))

    def test_unknown_and_broken(self):
        self.assertEqual(asyncio.run(lookups.run("nope", "", None)), "Unknown lookup 'nope'.")
        with patch("app.lookups.vin.report", AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertEqual(asyncio.run(lookups.run("vin", "x", None)), "The vin lookup failed: boom. Try again in a moment.")


class McpTest(unittest.TestCase):
    def test_off_and_token(self):
        with patch.object(mcp_lookups, "token", return_value="secret-token"):
            self.assertFalse(mcp_lookups.authorized({}, "Bearer secret-token"))
            self.assertFalse(mcp_lookups.authorized({"mcp_lookups": True}, "Bearer wrong"))
            self.assertFalse(mcp_lookups.authorized({"mcp_lookups": True}, None))
            self.assertTrue(mcp_lookups.authorized({"mcp_lookups": True}, "Bearer secret-token"))
        with patch.object(mcp_lookups, "token", return_value=""):
            self.assertFalse(mcp_lookups.authorized({"mcp_lookups": True}, "Bearer "))

    def test_tools_leave_out_report(self):
        names = [t["name"] for t in mcp_lookups.tool_list()]
        self.assertIn("vin_lookup", names)
        self.assertNotIn("case_report", names)

    def test_call_streams_result(self):
        async def go():
            with patch.object(lookups, "run", AsyncMock(return_value="decoded")):
                response = await mcp_lookups.respond(
                    {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                     "params": {"name": "vin_lookup", "arguments": {"query": "1HGCM82633A004352"}}}, SimpleNamespace())
                return "".join([chunk async for chunk in response.body_iterator])
        text = asyncio.run(go())
        self.assertIn('"id": 7', text)
        self.assertIn("decoded", text)


if __name__ == "__main__":
    unittest.main()
