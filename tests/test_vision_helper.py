"""A small vision model beside the big local one: it stays on the GPU next to it, describes the
pictures in a turn, and the big model reads the descriptions instead of encoding the pictures
itself (measured: 19.5 s for one picture on the 35B)."""
import asyncio
import json
import time
import unittest
from unittest import mock

import httpx

import tests  # noqa: F401  (throwaway schema)
from app import eyes, llm, local_llama, models

PORTS = {"qwen4": 8111, "qwen": 8222}
REAL_ENSURE = local_llama.Server.ensure
PICTURE = {"media_type": "image/png", "data": "aGVsbG8=", "label": "", "thumb": ""}
OTHER = {"media_type": "image/png", "data": "b3RoZXI=", "label": "", "thumb": ""}


def sse(*pieces):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}" for p in pieces]
    lines.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}))
    return ("\n\n".join(lines + ["data: [DONE]"]) + "\n\n").encode()


class Fake:
    """The big model streams "ok"; the small one describes (or fails, when told to)."""

    def __init__(self, broken=False):
        self.big, self.small, self.broken = [], [], broken

    def __call__(self, request):
        body = json.loads(request.content)
        if request.url.port == PORTS["qwen"]:
            self.small.append(body)
            if self.broken:
                return httpx.Response(500, json={"error": "boom"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "A red ball on grass."}}]})
        self.big.append(body)
        return httpx.Response(200, content=sse("ok"), headers={"content-type": "text/event-stream"})


def parts(body):
    """Every content part of every message the big model was sent."""
    for m in body["messages"]:
        if isinstance(m.get("content"), list):
            yield from m["content"]


class VisionHelper(unittest.TestCase):
    def setUp(self):
        big = models._clean("chat", {"provider": "qwen4"})
        self.cfg = {"models": {"chat": big, "tools": dict(big)}, "vision_model": "qwen"}
        p = mock.patch.object(local_llama.Server, "ensure",
                              lambda s, cfg: f"http://127.0.0.1:{PORTS[s.prefix]}")
        p.start()
        self.addCleanup(p.stop)
        k = mock.patch.object(models, "key", return_value="")
        k.start()
        self.addCleanup(k.stop)
        eyes.CACHE.clear()

    def serve(self, fake):
        client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
        p = mock.patch.object(llm, "_http", client)
        p.start()
        self.addCleanup(p.stop)

    def turn(self, images=None):
        rows = [(1, {"role": "user", "content": "what is this?"})]
        return llm.make_turn(self.cfg, ("You are Nova.", ""), rows, images={1: [PICTURE]} if images is None else images)

    def step(self, turn):
        async def on_delta(_):
            pass
        return asyncio.run(turn.step(on_delta))

    def test_the_big_model_reads_a_description_instead_of_the_picture(self):
        fake = Fake()
        self.serve(fake)
        self.step(self.turn())
        sent = list(parts(fake.big[0]))
        self.assertFalse([p for p in sent if p["type"] == "image_url"])
        self.assertTrue(any("A red ball on grass." in p.get("text", "") for p in sent))
        asked = fake.small[0]["messages"][0]["content"]
        self.assertEqual(asked[0]["image_url"]["url"], "data:image/png;base64,aGVsbG8=")
        self.assertFalse(fake.small[0].get("stream"))

    def test_a_picture_is_described_once_across_turns(self):
        # The same words each turn keep the big model's cached prompt valid.
        fake = Fake()
        self.serve(fake)
        self.step(self.turn())
        self.step(self.turn())
        self.assertEqual(len(fake.small), 1)
        self.assertEqual(fake.big[0]["messages"], fake.big[1]["messages"])

    def test_a_tools_screenshot_is_described_too(self):
        fake = Fake()
        self.serve(fake)
        turn = self.turn(images={})
        self.step(turn)
        call = {"id": "c1", "name": "look_at_screen", "args": {}}
        turn.add_results([(call, "Here is the screen.", None)], images={"c1": [OTHER]})
        self.step(turn)
        self.assertEqual(len(fake.small), 1)
        sent = list(parts(fake.big[1]))
        self.assertFalse([p for p in sent if p["type"] == "image_url"])
        self.assertTrue(any("A red ball on grass." in p.get("text", "") for p in sent))

    def test_if_the_small_model_fails_the_big_one_sees_the_picture_itself(self):
        fake = Fake(broken=True)
        self.serve(fake)
        self.step(self.turn())
        self.assertTrue([p for p in parts(fake.big[0]) if p["type"] == "image_url"])

    def test_without_a_vision_model_nothing_changes(self):
        self.cfg.pop("vision_model")
        fake = Fake()
        self.serve(fake)
        self.step(self.turn())
        self.assertFalse(fake.small)
        self.assertTrue([p for p in parts(fake.big[0]) if p["type"] == "image_url"])

    def test_only_a_local_model_gets_help(self):
        cloud = {"provider": "custom", "model": "m", "base_url": "http://127.0.0.1:9/v1", "vision": True,
                 "role": "tools"}
        self.assertEqual(eyes.helper(self.cfg, cloud), "")
        self.assertEqual(eyes.helper(self.cfg, {**self.cfg["models"]["tools"], "role": "tools"}), "qwen")
        self.assertEqual(eyes.helper({**self.cfg, "vision_model": "qwen4"},
                                     {**self.cfg["models"]["tools"], "role": "tools"}), "")
        self.assertEqual(eyes.helper({**self.cfg, "vision_model": "nope"},
                                     {**self.cfg["models"]["tools"], "role": "tools"}), "")


class LentReads(unittest.TestCase):
    """The vault asks for qwen4; its page reads (a picture each) go to the small model, its
    translations (text only) still to the big one."""

    def lend(self, cfg, body):
        seen = []

        def answer(request):
            seen.append(request.url.port)
            return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})

        http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        with mock.patch.object(local_llama.Server, "ensure", lambda s, c: f"http://127.0.0.1:{PORTS[s.prefix]}"):
            status, _ = asyncio.run(local_llama.lend(cfg, "qwen4", body, http))
        self.assertEqual(status, 200)
        return seen[0]

    def test_a_read_goes_to_the_vision_model_and_a_translation_to_the_big_one(self):
        cfg = {"vision_model": "qwen", "qwen_beside": True}
        read = {"messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGVsbG8="}},
            {"type": "text", "text": "Read the text"}]}]}
        translate = {"messages": [{"role": "user", "content": "1. hola"}]}
        self.assertEqual(self.lend(cfg, read), PORTS["qwen"])
        self.assertEqual(self.lend(cfg, translate), PORTS["qwen4"])
        self.assertEqual(self.lend({}, read), PORTS["qwen4"])
        self.assertEqual(self.lend({"vision_model": "qwen"}, read), PORTS["qwen4"])   # not beside: no swap

    def test_a_read_for_the_vision_model_does_not_wait_for_her_reply(self):
        cfg = {"vision_model": "qwen", "qwen_beside": True}
        read = {"messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGVsbG8="}}]}]}
        with local_llama.chatting(), mock.patch.object(local_llama, "LEND_WAIT_SECONDS", 3):
            began = time.monotonic()
            self.assertEqual(self.lend(cfg, read), PORTS["qwen"])
            self.assertLess(time.monotonic() - began, 1)


class BesideTheBigModel(unittest.TestCase):
    def test_a_fixed_layer_count_replaces_the_fitting(self):
        cmd = local_llama.command({"qwen_model": "q.gguf", "qwen_gpu_layers": 99, "qwen_fit_target": 999}, 5000)
        self.assertEqual(cmd[cmd.index("-ngl") + 1], "99")
        self.assertNotIn("--fit", cmd)
        self.assertNotIn("--fit-target", cmd)
        self.assertIn("--fit", local_llama.command({"qwen4_model": "b.gguf"}, 5000, "qwen4"))

    def test_a_server_beside_the_other_is_never_stopped_for_it(self):
        cfg = {"qwen_beside": True}
        small, big = local_llama.Server("qwen"), local_llama.Server("qwen4")
        small.proc = mock.Mock(poll=mock.Mock(return_value=None))
        big.proc = mock.Mock(poll=mock.Mock(return_value=None))
        stopped = []
        with mock.patch.dict(local_llama.SERVERS, {"qwen": small, "qwen4": big}, clear=True), \
                mock.patch.object(local_llama.Server, "stop", lambda s: stopped.append(s.prefix)):
            big.proc = None
            with self.assertRaises(local_llama.NotReady):   # no files: it gets no further
                REAL_ENSURE(big, cfg)
            big.proc = mock.Mock(poll=mock.Mock(return_value=None))
            small.proc = None
            with self.assertRaises(local_llama.NotReady):
                REAL_ENSURE(small, cfg)
        self.assertEqual(stopped, [])

    def test_the_big_model_waits_for_a_kept_small_one_to_load_first(self):
        # Its fitting fills whatever GPU memory is free when it starts: the small model must
        # already hold its share, or it would spill into shared memory and crawl.
        cfg = {"qwen_beside": True, "qwen_idle_seconds": 0, "qwen_model": "q.gguf"}
        order = []
        small, big = local_llama.Server("qwen"), local_llama.Server("qwen4")

        def fake_ensure(s, c):
            order.append(s.prefix)
            if s is big:
                return REAL_ENSURE(s, c)
            return "http://127.0.0.1:1"

        with mock.patch.dict(local_llama.SERVERS, {"qwen": small, "qwen4": big}, clear=True), \
                mock.patch.object(local_llama.Server, "ensure", fake_ensure):
            with self.assertRaises(local_llama.NotReady):
                big.ensure(cfg)
        self.assertEqual(order, ["qwen4", "qwen"])

    def test_kept_servers_load_small_ones_first(self):
        big = models._clean("chat", {"provider": "qwen4"})
        cfg = {"models": {"chat": big, "tools": dict(big)}, "qwen4_idle_seconds": 0,
               "vision_model": "qwen", "qwen_beside": True, "qwen_idle_seconds": 0, "qwen_model": "q.gguf"}
        self.assertEqual(local_llama.kept(cfg), ["qwen", "qwen4"])
        self.assertEqual(local_llama.kept({**cfg, "qwen_idle_seconds": 600}), ["qwen4"])


if __name__ == "__main__":
    unittest.main()
