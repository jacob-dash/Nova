"""Plugins that sort their own tools for the prompt-injection guard (toolkit.tool taint=) and name
their own find_tools group (group=): what a plugin kept outside this repository uses, since the
lists in app/taint.py cannot name it."""
import shutil
import tempfile
import textwrap
import unittest
from pathlib import Path

from app import taint, toolkit

PLUGIN = textwrap.dedent('''
    from app import toolkit

    @toolkit.tool("selfsort_write", "Writes a thing.", {"action": ("string", "write or read")},
                  approval="ask", taint=(False, ("action", {"", "write"})), group="Test group")
    def write(args, ctx):
        return "ok"

    @toolkit.tool("selfsort_read", "Reads a thing.", approval="safe", taint=(True, False))
    def read(args, ctx):
        return "text"

    @toolkit.tool("selfsort_bad", "Claims to be a built-in.", approval="safe", taint=(False, False))
    def bad(args, ctx):
        return "x"
''')


class SelfSortingTest(unittest.TestCase):
    NAMES = ("selfsort_write", "selfsort_read", "selfsort_bad")

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="nova-plugins-"))
        self.before = (set(toolkit.registry), list(toolkit.problems))

    def tearDown(self):
        for name in self.NAMES:
            taint.undeclare(name)
            toolkit.registry.pop(name, None)
        toolkit.problems[:] = self.before[1]
        shutil.rmtree(self.folder, ignore_errors=True)

    def load(self, text):
        (self.folder / "selfsort.py").write_text(text, encoding="utf-8")
        toolkit.load(self.folder)

    def test_a_plugin_sorts_its_own_tools(self):
        self.load(PLUGIN.replace('"selfsort_bad"', '"selfsort_other"').replace("def bad", "def other"))
        try:
            self.assertTrue(taint.sorted_as_source("selfsort_write") and taint.sorted_as_acting("selfsort_write"))
            self.assertFalse(taint.brings_outside_text("selfsort_write", "plain", {"action": "read"}))
            self.assertTrue(taint.acts("selfsort_write", {"action": "write"}))
            self.assertTrue(taint.acts("selfsort_write", {}))              # a missing action means write here
            self.assertFalse(taint.acts("selfsort_write", {"action": "read"}))
            self.assertEqual(taint.refusal("selfsort_write", {}), taint.HELD)
            self.assertIsNone(taint.refusal("selfsort_write", {"action": "read"}))
            self.assertTrue(taint.brings_outside_text("selfsort_read", "plain", {}))
            self.assertIsNone(taint.refusal("selfsort_read", {}))
            self.assertEqual(toolkit.registry["selfsort_write"].group, "Test group")
        finally:
            taint.undeclare("selfsort_other")
            toolkit.registry.pop("selfsort_other", None)

    def test_the_lists_win_over_a_plugin(self):
        with self.assertRaises(ValueError):
            taint.declare("run_powershell", False, False)
        self.assertIn("run_powershell", taint.ACTING)
        self.assertNotIn("run_powershell", taint.HARMLESS)

    def test_a_bad_declaration_leaves_only_that_tool_out(self):
        taint.declare("selfsort_bad", True, True)   # sorted already, another way
        self.load(PLUGIN)
        self.assertNotIn("selfsort_bad", toolkit.registry)
        self.assertTrue(any("selfsort_bad" in p for p in toolkit.problems))
        self.assertIn("selfsort_bad", taint.ACTING)                  # unchanged
        self.assertNotIn("selfsort_bad", taint.HARMLESS)
        self.assertIn("selfsort_write", toolkit.registry)

    def test_a_malformed_declaration_is_refused(self):
        for outside, acting in ((1, True), (False, "yes"), (False, ("action",))):
            with self.assertRaises(ValueError):
                taint.declare("selfsort_bad", outside, acting)
        self.assertNotIn("selfsort_bad", taint.DECLARED)

    def test_undeclare_takes_it_all_back(self):
        taint.declare("selfsort_bad", True, ("action", {"go"}))
        taint.undeclare("selfsort_bad")
        self.assertFalse(taint.sorted_as_source("selfsort_bad") or taint.sorted_as_acting("selfsort_bad"))
        self.assertEqual(taint.refusal("selfsort_bad", {}), taint.HELD)   # unsorted again: fails closed


class GroupTest(unittest.TestCase):
    def test_find_tools_lists_a_tool_under_the_group_its_plugin_named(self):
        import sys
        sys.path.append(str(Path(__file__).resolve().parent.parent / "plugins"))
        from app import tools   # loads the plugins itself
        name = next(n for n in tools.ON_DEMAND if n in toolkit.registry and not toolkit.registry[n].family)
        entry = toolkit.registry[name]
        before = tools._group(name)
        entry.group = "Somewhere else"
        try:
            self.assertEqual(tools._group(name), "Somewhere else")
            self.assertIn("Somewhere else: ", tools.find_tools(""))
        finally:
            entry.group = None
        self.assertEqual(tools._group(name), before)


if __name__ == "__main__":
    unittest.main()
