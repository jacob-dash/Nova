"""Named-control fast path: fake UIA records, screenshots and input only."""
import asyncio
from concurrent.futures import Future
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

import tests  # noqa: F401
from app import uia_target, vision_targets

BOUNDS = (-800, 0, 800, 600)
SAVE = {"name": "Save", "type": "Button", "runtime_id": [1, 2], "visible": True,
        "enabled": True, "password": False, "bounds": [-300, 400, 200, 100]}
FOUND = dict(SAVE, window=42, query="Save button")


class Selection(unittest.TestCase):
    def test_unique_visible_enabled_exact_named_button(self):
        self.assertEqual(uia_target.select([SAVE], "the Save button", BOUNDS), SAVE)

    def test_missing_ambiguous_hidden_disabled_password_wrong_role_and_invalid_bounds(self):
        variants = ([], [SAVE, dict(SAVE, runtime_id=[1, 3])],
                    [dict(SAVE, name="Save as")], [dict(SAVE, visible=False)],
                    [dict(SAVE, enabled=False)], [dict(SAVE, password=True)],
                    [dict(SAVE, type="Edit")], [dict(SAVE, bounds=[0, 0, 0, 10])],
                    [dict(SAVE, bounds=[-900, 400, 200, 100])], [dict(SAVE, runtime_id=[])])
        for records in variants:
            with self.subTest(records=records):
                self.assertIsNone(uia_target.select(records, "Save", BOUNDS))


class Resolution(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_discards_late_result(self):
        future = Future()
        future.set_running_or_notify_cancel()
        with patch.object(uia_target, "_submit", return_value=future), patch.object(uia_target, "TIMEOUT", 0.001):
            self.assertIsNone(await uia_target.resolve("Save", BOUNDS, 42))
        future.set_result(FOUND)  # no consumer or target can be created from this late result

    async def test_busy_provider_does_not_queue_more_work(self):
        with patch.object(uia_target, "_submit", return_value=None):
            self.assertIsNone(await uia_target.resolve("Save", BOUNDS, 42))

    async def test_cancel_propagates_instead_of_falling_back(self):
        future = Future()
        future.set_running_or_notify_cancel()
        with patch.object(uia_target, "_submit", return_value=future):
            task = asyncio.create_task(uia_target.resolve("Save", BOUNDS, 42))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        future.set_result(FOUND)


class Workflow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app import llm, toolkit  # noqa: F401
        self.handler = toolkit.registry["screen_vision"].handler
        self.globs = self.handler.__globals__
        self.image = Image.new("RGB", (800, 600), "white")
        self.ctx = SimpleNamespace(cfg={"screen_vision": {"enabled": True, "model": "sphere-worker/sphere-vision"}})
        self.stack = []
        for p in (patch.dict(self.globs, region=lambda args: (BOUNDS, 42)),
                  patch.object(self.globs["_win"], "grab", return_value=self.image)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(vision_targets.cancel_pending)

    async def test_unique_uia_target_skips_gateway_and_preserves_physical_origin(self):
        with patch.object(uia_target, "resolve", AsyncMock(return_value=FOUND)), \
                patch.object(self.globs["backend"], "request", AsyncMock()) as remote:
            result = json.loads(await self.handler({"action": "locate", "target": "Save button"}, self.ctx))
        remote.assert_not_awaited()
        self.assertEqual(result["source"], "uia")
        self.assertEqual(result["desktop_pixels"], [-200, 450])
        self.assertEqual(result["control_bounds"], SAVE["bounds"])
        saved = vision_targets.get(result["computer_click"]["target_id"])
        self.assertEqual(saved["uia"], FOUND)

    async def test_uia_miss_uses_configured_vision_and_times_it_separately(self):
        with patch.object(uia_target, "resolve", AsyncMock(return_value=None)), \
                patch.object(self.globs["backend"], "request", AsyncMock(return_value={
                    "x": 600, "y": 450, "model": "sphere-worker/sphere-vision", "seconds": 3.5})) as remote:
            result = json.loads(await self.handler({"action": "locate", "target": "Save button"}, self.ctx))
        remote.assert_awaited_once()
        self.assertEqual(result["source"], "vision")
        self.assertEqual(result["seconds"], 3.5)
        self.assertIn("uia_lookup_ms", result)
        self.assertIn("end_to_end_ms", result)

    async def test_changed_control_identity_is_rejected_without_gateway_or_input(self):
        with patch.object(uia_target, "resolve", AsyncMock(side_effect=[FOUND, dict(FOUND, enabled=False)])), \
                patch.object(self.globs["backend"], "request", AsyncMock()) as remote:
            result = await self.handler({"action": "locate", "target": "Save button"}, self.ctx)
        self.assertIn("target changed", result)
        remote.assert_not_awaited()
        self.assertNotIn("target_id", result)

    async def test_foreground_mismatch_is_rejected_before_enumeration(self):
        with patch.object(self.globs["_win"].user32, "GetForegroundWindow", return_value=99):
            self.assertIsNone(uia_target._query("Save", BOUNDS, 42))

    async def test_query_uses_search_arguments_the_real_uia_backend_accepts(self):
        # Regression: title_re is a window-spec keyword, not a descendants()
        # condition, so every live lookup raised and fell back to vision.
        import pythoncom
        from pywinauto.uia_defines import IUIA
        rect = SimpleNamespace(left=-300, top=400, right=-100, bottom=500)
        info = SimpleNamespace(name="Save", control_type="Button", runtime_id=(1, 2),
                               element=SimpleNamespace(CurrentIsPassword=0))
        control = SimpleNamespace(element_info=info, rectangle=lambda: rect,
                                  is_visible=lambda: True, is_enabled=lambda: True)
        other = SimpleNamespace(element_info=SimpleNamespace(name="Close", control_type="Button", runtime_id=(3,),
                                                             element=SimpleNamespace(CurrentIsPassword=0)),
                                rectangle=lambda: rect, is_visible=lambda: True, is_enabled=lambda: True)

        def descendants(**kwargs):
            IUIA().build_condition(**kwargs)  # raises on unsupported keywords
            return [control, other]

        root = SimpleNamespace(descendants=descendants)
        desktop = SimpleNamespace(window=lambda handle: SimpleNamespace(wrapper_object=lambda: root))
        pythoncom.CoInitialize()
        try:
            with patch.object(self.globs["_win"].user32, "GetForegroundWindow", return_value=42), \
                    patch("pywinauto.Desktop", return_value=desktop):
                self.assertEqual(uia_target._query("Save button", BOUNDS, 42), FOUND)
        finally:
            pythoncom.CoUninitialize()

    async def test_ui_target_revalidated_before_existing_click_dispatch(self):
        from app import toolkit
        computer = toolkit.registry["computer_click"].handler
        globs = computer.__globals__
        token = vision_targets.remember(self.image, BOUNDS, 600, 450, window=42, uia=FOUND)
        with patch.object(globs["_win"], "describe", return_value={"left": -800, "top": 0,
                          "width": 800, "height": 600, "minimized": False}), \
                patch.object(globs["_win"], "grab", return_value=self.image), \
                patch.object(uia_target, "revalidate", side_effect=ValueError("UI target changed")), \
                patch.object(globs["_input"], "click_at") as send:
            with self.assertRaisesRegex(ValueError, "UI target changed"):
                computer({"target_id": token, "x": 600, "y": 450}, self.ctx)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
