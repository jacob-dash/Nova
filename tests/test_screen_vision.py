"""Vision routing and desktop targeting, using fake servers and synthetic pixels only."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

import tests  # noqa: F401
from app import screen_vision, vision_targets


class RemoteVision(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = {"screen_vision": {"enabled": True, "base_url": "https://models.example/v1",
                    "bearer_env": "NOVA_TEST_VISION_KEY", "model": "sphere-vision",
                    "fallback_model": screen_vision.DEFAULT_MODEL}}
        self.env = patch.dict(os.environ, {"NOVA_TEST_VISION_KEY": "test-only"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.image = Image.new("RGB", (800, 600), "white")

    def client(self, models, answer="[750,733]", status=200):
        self.posts = []

        def handle(request):
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"id": mid} for mid in models]})
            self.posts.append(json.loads(request.content))
            return httpx.Response(status, json={"choices": [{"message": {"content": answer}}]})

        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    async def test_fallback_then_new_worker_without_changing_chat_models(self):
        async with self.client([screen_vision.DEFAULT_MODEL]) as http:
            result = await screen_vision.request(self.cfg, "locate", self.image, "Save button", http)
        self.assertEqual(result["model"], screen_vision.DEFAULT_MODEL)
        self.assertTrue(500 <= result["x"] <= 700)
        self.assertTrue(400 <= result["y"] <= 500)
        body = self.posts[0]
        self.assertEqual(body["max_tokens"], 80)
        self.assertFalse(body["stream"])
        self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])
        self.assertIn("data:image/jpeg;base64,", body["messages"][1]["content"][0]["image_url"]["url"])
        async with self.client([screen_vision.DEFAULT_MODEL, "new-worker/sphere-vision"]) as http:
            result = await screen_vision.request(self.cfg, "status", http=http)
        self.assertEqual(result["model"], "new-worker/sphere-vision")
        self.assertFalse(result["using_fallback"])
        self.assertFalse(self.posts)

    async def test_never_selects_text_model_or_fuzzy_id(self):
        async with self.client(["court-worker/text", "wrong/qwen3-vl-4b-extra"]) as http:
            with self.assertRaisesRegex(ValueError, "offline"):
                await screen_vision.request(self.cfg, "locate", self.image, "Save", http)
        self.assertFalse(self.posts)

    async def test_ambiguous_alias_requires_exact_configuration(self):
        async with self.client(["one/sphere-vision", "two/sphere-vision"]) as http:
            with self.assertRaisesRegex(ValueError, "Multiple"):
                await screen_vision.request(self.cfg, "status", http=http)

    async def test_ollama_latest_alias_is_recognized(self):
        async with self.client(["new-worker/sphere-vision:latest"]) as http:
            result = await screen_vision.request(self.cfg, "status", http=http)
        self.assertEqual(result["model"], "new-worker/sphere-vision:latest")

    async def test_describe_uses_question_and_returns_text_without_actions(self):
        async with self.client([screen_vision.DEFAULT_MODEL], "A Save button is visible.") as http:
            result = await screen_vision.request(self.cfg, "describe", self.image, "What is visible?", http)
        self.assertEqual(result["answer"], "A Save button is visible.")
        self.assertEqual(self.posts[0]["messages"][1]["content"][1]["text"], "What is visible?")
        self.assertNotIn("tools", self.posts[0])

    async def test_invalid_output_and_missing_targets_do_not_make_points(self):
        for value in ("null", "[1001,3]", "[-1,2]", "[true,2]", "[1.0,2]", "[1,2,3]",
                      "click(2,3)", "```json\n[1,2]\n```", "{}", ""):
            with self.subTest(value=value):
                async with self.client([screen_vision.DEFAULT_MODEL], value) as http:
                    with self.assertRaises(ValueError):
                        await screen_vision.request(self.cfg, "locate", self.image, "Save", http)

    async def test_cancelled_response_never_returns_a_target(self):
        entered = asyncio.Event()

        async def handle(request):
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"id": screen_vision.DEFAULT_MODEL}]})
            entered.set()
            await asyncio.Event().wait()

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            task = asyncio.create_task(screen_vision.request(self.cfg, "locate", self.image, "Save", http))
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_safe_errors_do_not_echo_upstream_credentials_or_payload(self):
        async with self.client([screen_vision.DEFAULT_MODEL], status=503) as http:
            with self.assertRaises(httpx.HTTPStatusError) as caught:
                await screen_vision.request(self.cfg, "locate", self.image, "Save", http)
        message = screen_vision.failure(caught.exception)
        self.assertIn("503", message)
        self.assertNotIn("models.example", message)
        self.assertNotIn("test-only", message)

    def test_local_key_never_sent_to_remote_endpoint(self):
        self.cfg["screen_vision"].pop("bearer_env")
        with self.assertRaisesRegex(ValueError, "bearer_env"):
            screen_vision.settings(self.cfg)
        self.cfg["screen_vision"]["base_url"] = "http://models.example/v1"
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            screen_vision.settings(self.cfg)

    def test_existing_bearer_file_accepts_header_prefix_without_duplicating_it(self):
        self.cfg["screen_vision"].pop("bearer_env")
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "test.key"
            key.write_text("Bearer existing-test-credential\n", encoding="utf-8-sig")
            self.cfg["screen_vision"]["bearer_file"] = str(key)
            _, headers, _ = screen_vision.settings(self.cfg)
        self.assertEqual(headers, {"Authorization": "Bearer existing-test-credential"})

    async def test_locate_returns_normalized_pair_and_exact_test_prompt(self):
        async with self.client([screen_vision.DEFAULT_MODEL]) as http:
            result = await screen_vision.request(self.cfg, "locate", self.image, "Save button", http)
        self.assertEqual(result["normalized"], [750, 733])
        self.assertEqual(self.posts[0]["messages"][1]["content"][1]["text"],
                         "Point to the center of the Save button in this screenshot.\n"
                         "Return only one [x,y] pair, normalized from 0 to 1000,\n"
                         "with origin at the top left. No explanation or markdown.")

    async def test_resized_model_image_maps_back_to_physical_capture_pixels(self):
        image = Image.new("RGB", (3840, 2160), "white")
        async with self.client([screen_vision.DEFAULT_MODEL], "[500,500]") as http:
            result = await screen_vision.request(self.cfg, "locate", image, "Save button", http)
        self.assertEqual((result["x"], result["y"]), (1920, 1080))

    async def test_only_one_inference_is_in_flight(self):
        in_flight = 0
        peak = 0

        async def handle(request):
            nonlocal in_flight, peak
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"id": screen_vision.DEFAULT_MODEL}]})
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return httpx.Response(200, json={"choices": [{"message": {"content": "[500,500]"}}]})

        with patch.object(screen_vision, "_gate", asyncio.Semaphore(1)):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                await asyncio.gather(*(screen_vision.request(self.cfg, "locate", self.image, "Save", http)
                                       for _ in range(3)))
        self.assertEqual(peak, 1)


class TargetReceipts(unittest.TestCase):
    def setUp(self):
        vision_targets._targets.clear()
        self.image = Image.new("RGB", (800, 600), "white")
        self.region = (-1920, 100, 800, 600)

    def test_negative_monitor_origin_and_single_use(self):
        token = vision_targets.remember(self.image, self.region, 600, 440)
        self.assertEqual(vision_targets.verify(token, self.image, self.region), (-1320, 540))
        vision_targets.consume(token)
        with self.assertRaises(ValueError):
            vision_targets.get(token)

    def test_changed_pixels_geometry_window_or_age_are_rejected(self):
        token = vision_targets.remember(self.image, self.region, 600, 440, window=42)
        changed = self.image.copy()
        changed.putpixel((600, 440), (0, 0, 0))
        for image, region, hwnd in ((changed, self.region, 42),
                                     (self.image, (0, 100, 800, 600), 42),
                                     (self.image, self.region, 43)):
            with self.assertRaises(ValueError):
                vision_targets.verify(token, image, region, hwnd)
        with patch.object(vision_targets.time, "monotonic", return_value=vision_targets.get(token)["at"] + 121):
            with self.assertRaisesRegex(ValueError, "expired"):
                vision_targets.get(token)

    def test_unrelated_clock_or_focus_border_does_not_invalidate_a_target(self):
        token = vision_targets.remember(self.image, self.region, 600, 440)
        changed = self.image.copy()
        changed.putpixel((5, 5), (0, 0, 0))
        self.assertEqual(vision_targets.verify(token, changed, self.region), (-1320, 540))

    def test_coordinate_corners_stay_inside_image(self):
        self.assertEqual(screen_vision.point("[0,0]", 800, 600), (0, 0))
        self.assertEqual(screen_vision.point("[1000,1000]", 800, 600), (799, 599))

    def test_cancel_discards_existing_and_late_targets(self):
        generation = vision_targets.generation()
        token = vision_targets.remember(self.image, self.region, 600, 440)
        vision_targets.cancel_pending()
        with self.assertRaises(ValueError):
            vision_targets.get(token)
        with self.assertRaisesRegex(ValueError, "cancelled"):
            vision_targets.remember(self.image, self.region, 600, 440, generation=generation)

    def test_age_is_measured_from_capture_not_response(self):
        with self.assertRaisesRegex(ValueError, "expired"):
            vision_targets.remember(self.image, self.region, 600, 440,
                                    captured_at=vision_targets.time.monotonic() - 121)


class DesktopIntegration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Normal plugin loading: no calls to real capture/input or live data.
        from app import llm, toolkit  # noqa: F401
        self.plugin = toolkit.registry["screen_vision"].handler
        self.computer = toolkit.registry["computer_click"].handler
        self.ctx = SimpleNamespace(cfg={})
        self.image = Image.new("RGB", (800, 600), "white")
        uia = patch("app.uia_target.resolve", AsyncMock(return_value=None))
        uia.start()
        self.addCleanup(uia.stop)

    def test_tool_is_discoverable_and_guided_from_existing_click_tool(self):
        from app import tools, toolkit
        self.assertIn("screen_vision", tools.find_tools("Sphere vision locate button"))
        self.assertTrue(any("screen_vision" in guide for guide in toolkit.guidance))

    async def test_locate_receipt_drives_existing_click_and_checks_screen(self):
        bounds = (-800, 0, 800, 600)
        self.ctx.cfg["image_max_edge"] = 400  # receipt coordinates are already physical; do not scale twice
        globs = self.plugin.__globals__
        with patch.dict(globs, region=lambda args: (bounds, None)), \
                patch.object(globs["_win"], "grab", return_value=self.image), \
                patch.object(screen_vision, "request", AsyncMock(return_value={"x": 600, "y": 440, "model": "m"})):
            result = json.loads(await self.plugin({"action": "locate", "target": "Save"}, self.ctx))
        click = result["computer_click"]
        cglobs = self.computer.__globals__
        with patch.object(cglobs["_win"], "monitors", return_value=[dict(zip(("left", "top", "width", "height"), bounds))]), \
                patch.object(cglobs["_win"], "grab", return_value=self.image), \
                patch.object(cglobs["_win"], "window_at", return_value={}), \
                patch.object(cglobs["_input"], "click_at") as send, \
                patch.dict(cglobs, _where=lambda window: "test window"):
            self.computer(click, self.ctx)
            send.assert_called_once_with(-200, 440, "left")
            with self.assertRaises(ValueError):
                self.computer(click, self.ctx)

    async def test_screen_change_during_inference_returns_no_click_receipt(self):
        bounds = (0, 0, 800, 600)
        globs = self.plugin.__globals__
        with patch.dict(globs, region=lambda args: (bounds, None)), \
                patch.object(globs["_win"], "grab", side_effect=[self.image, Image.new("RGB", (800, 600), "black")]), \
                patch.object(screen_vision, "request", AsyncMock(return_value={"x": 600, "y": 440})):
            result = await self.plugin({"action": "locate", "target": "Save"}, self.ctx)
        self.assertIn("changed", result)
        self.assertNotIn("target_id", result)

    async def test_cancel_while_model_is_pending_discards_all_targets(self):
        entered = asyncio.Event()
        token = vision_targets.remember(self.image, (0, 0, 800, 600), 600, 440)

        async def pending(*args):
            entered.set()
            await asyncio.Event().wait()

        globs = self.plugin.__globals__
        with patch.dict(globs, region=lambda args: ((0, 0, 800, 600), None)), \
                patch.object(globs["_win"], "grab", return_value=self.image), \
                patch.object(screen_vision, "request", pending):
            task = asyncio.create_task(self.plugin({"action": "locate", "target": "Save"}, self.ctx))
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        with self.assertRaises(ValueError):
            vision_targets.get(token)

    async def test_nova_session_cancel_invalidates_a_completed_target(self):
        from app import server
        token = vision_targets.remember(self.image, (0, 0, 800, 600), 600, 440)
        session = server.Session.__new__(server.Session)
        session.task = None
        await session.cancel()
        with self.assertRaises(ValueError):
            vision_targets.get(token)


if __name__ == "__main__":
    unittest.main()
