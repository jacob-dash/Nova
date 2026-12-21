"""The local Qwen option: a talk-only chat model that Nova serves herself and
that passes jobs to the tool model with a held-back mark."""
import asyncio
import json
import unittest
from unittest import mock

import httpx

import tests  # noqa: F401  (throwaway schema)
from app import llm, local_llama, models

QWEN = {"provider": "qwen", "model": "qwen3-vl-4b", "base_url": "http://127.0.0.1/v1", "vision": False}
REAL_ENSURE = local_llama.Server.ensure
HELPER = {"provider": "custom", "model": "helper", "base_url": "http://127.0.0.1:9/v1", "vision": False}


def sse(*pieces):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}" for p in pieces]
    lines.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}))
    return ("\n\n".join(lines + ["data: [DONE]"]) + "\n\n").encode()


class Fake:
    """Answers each chat-completions request by the port it went to."""

    def __init__(self, qwen, helper=("done",)):
        self.answers = {8111: qwen, 9: helper}
        self.seen = []

    def __call__(self, request):
        body = json.loads(request.content)
        self.seen.append((request.url.port, body))
        return httpx.Response(200, content=sse(*self.answers[request.url.port]),
                              headers={"content-type": "text/event-stream"})


def run(turn, allow_tools=True):
    heard = []

    async def on_delta(text):
        heard.append(text)

    text, calls = asyncio.run(turn.step(on_delta, allow_tools))
    return text, calls, "".join(heard)


class LocalQwen(unittest.TestCase):
    def setUp(self):
        self.cfg = {"models": {"chat": dict(QWEN), "tools": dict(HELPER)}}
        p = mock.patch.object(local_llama.Server, "ensure", return_value="http://127.0.0.1:8111")
        p.start()
        self.addCleanup(p.stop)
        k = mock.patch.object(models, "key", return_value="")
        k.start()
        self.addCleanup(k.stop)

    def serve(self, fake):
        p = mock.patch.object(llm, "_http", httpx.AsyncClient(transport=httpx.MockTransport(fake)))
        p.start()
        self.addCleanup(p.stop)

    def chat_turn(self):
        rows = [(1, {"role": "user", "content": "hello"})]
        return llm.OpenAITurn(self.cfg, ("You are Nova.", ""), rows, None, None, models.spec(self.cfg, "chat"))

    def test_changing_context_rides_on_the_newest_user_message(self):
        # Live: the clock line right after her instructions made the hybrid Qwen4 re-read ~18,000
        # tokens (~45 s) every turn; with it on the newest message, ~1,400 (~4 s), measured.
        rows = [(1, {"role": "user", "content": "earlier"}), (2, {"role": "assistant", "content": "yes"}),
                (3, {"role": "user", "content": "hello"})]
        big = models._clean("chat", {"provider": "qwen4"})
        cfg = {"models": {"chat": big, "tools": dict(big)}}
        changing = "## Environment\nNow: 4:01 AM\n\n## Things you remember\n#1: likes cats"
        turn = llm.OpenAITurn(cfg, ("You are Nova.", changing), rows, None, None, models.spec(cfg, "chat"))
        self.assertNotIn("4:01", turn.messages[0]["content"])
        self.assertIn("You are Nova.", turn.messages[0]["content"])
        # Memories change rarely: they stay with the instructions, so a turn re-reads only the clock.
        self.assertIn("#1: likes cats", turn.messages[0]["content"])
        self.assertEqual(turn.messages[1]["content"], "earlier")
        self.assertEqual(turn.messages[-1]["content"], "## Environment\nNow: 4:01 AM\n\nhello")
        # A cloud model keeps the usual layout.
        cloud = llm.OpenAITurn(self.cfg, ("You are Nova.", "Now: 4:01 AM"), rows, None, None, models.spec(self.cfg, "tools"))
        self.assertIn("4:01", cloud.messages[0]["content"])

    def test_changing_context_goes_before_a_picture_and_stays_put_with_no_user_message(self):
        big = models._clean("chat", {"provider": "qwen4"})
        cfg = {"models": {"chat": big, "tools": dict(big)}}
        img = {1: [{"media_type": "image/png", "data": "AAAA"}]}
        turn = llm.OpenAITurn(cfg, ("S", "Now"), [(1, {"role": "user", "content": "look"})], None, img,
                              models.spec(cfg, "chat"))
        self.assertEqual(turn.messages[-1]["content"][0], {"type": "text", "text": "Now"})
        alone = llm.OpenAITurn(cfg, ("S", "Now"), [], "a scheduled nudge", None, models.spec(cfg, "chat"))
        self.assertIn("Now", alone.messages[0]["content"])

    def test_a_second_slot_keeps_the_conversation_cached(self):
        # The vault's page reads and her summaries took the one slot, and her next message then
        # re-read her whole prompt (~45 s). Two slots share one pool so each may use the full context.
        cmd = local_llama.command({"qwen4_model": "big.gguf", "qwen4_parallel": 2}, 5000, "qwen4")
        self.assertEqual(cmd[cmd.index("-np") + 1], "2")
        self.assertIn("-kvu", cmd)
        one = local_llama.command({"qwen_model": "q.gguf"}, 5000, "qwen")
        self.assertEqual(one[one.index("-np") + 1], "1")
        self.assertNotIn("-kvu", one)

    def test_mtp_and_thinking_budget_flags(self):
        # The model file carries its own draft head (nextn_predict_layers = 1); thinking ran past
        # 3,000 tokens on a background job, so it gets a cap.
        cmd = local_llama.command({"qwen4_model": "big.gguf", "qwen4_mtp": True,
                                   "qwen4_reasoning_budget": 512}, 5000, "qwen4")
        self.assertEqual(cmd[cmd.index("--spec-type") + 1], "draft-mtp")
        self.assertNotIn("-md", cmd)
        self.assertEqual(cmd[cmd.index("--reasoning-budget") + 1], "512")
        plain = local_llama.command({"qwen4_model": "big.gguf"}, 5000, "qwen4")
        self.assertNotIn("--spec-type", plain)
        self.assertNotIn("--reasoning-budget", plain)

    def test_lent_requests_wait_while_she_is_answering(self):
        order = []

        def answer(request):
            order.append("lent")
            return httpx.Response(200, json={"choices": []})

        http = httpx.AsyncClient(transport=httpx.MockTransport(answer))

        async def scenario():
            with mock.patch.object(local_llama.Server, "ensure", lambda s, c: "http://127.0.0.1:5555"):
                with local_llama.chatting():
                    lent = asyncio.create_task(local_llama.lend({}, "qwen4", {"messages": []}, http))
                    await asyncio.sleep(0.5)
                    order.append("chat done")
                await lent

        asyncio.run(scenario())
        self.assertEqual(order, ["chat done", "lent"])

    def test_idle_zero_keeps_the_model_loaded(self):
        s = local_llama.Server("qwen4")
        s.proc = mock.Mock(poll=mock.Mock(return_value=None))
        s.last_used = 0.0
        with mock.patch.object(local_llama.time, "sleep", side_effect=[None, StopIteration]):
            with self.assertRaises(StopIteration):
                s._watch(0)
        self.assertIsNotNone(s.proc)   # never stopped

    def test_settings_cannot_point_it_elsewhere(self):
        spec = models._clean("chat", {"provider": "qwen", "base_url": "http://example.com/v1", "vision": True})
        self.assertEqual(spec["base_url"], "http://127.0.0.1/v1")
        self.assertFalse(spec["vision"])
        self.assertEqual(spec["model"], "qwen3-vl-4b")
        self.assertTrue(models.managed(spec))
        self.assertFalse(models.takes_tools(spec))

    def test_requests_go_to_the_started_server_without_tools(self):
        fake = Fake(("Hi there!",))
        self.serve(fake)
        text, calls, heard = run(self.chat_turn())
        self.assertEqual((text, calls, heard), ("Hi there!", [], "Hi there!"))
        port, body = fake.seen[0]
        self.assertEqual(port, 8111)
        self.assertNotIn("tools", body)
        self.assertIn(llm.HAND_OVER, body["messages"][0]["content"])

    def test_emojis_are_taken_out(self):
        # Seen in a live run: Qwen added emojis although told not to.
        self.serve(Fake(("Ah, hi there! \U0001F319 Nice", " to see you \U0001F431\U0001F4BB",)))
        text, _, heard = run(self.chat_turn())
        self.assertEqual(heard, "Ah, hi there!  Nice to see you ")
        self.assertEqual(text, heard)

    def test_the_mark_hands_over_and_is_never_shown(self):
        self.serve(Fake(("[[to", "ols]]",)))
        turn = self.chat_turn()
        with self.assertRaises(llm.HandOver):
            run(turn)

    def test_a_reply_that_only_starts_like_the_mark_is_shown_whole(self):
        self.serve(Fake(("[", "sighs]",)))
        self.assertEqual(run(self.chat_turn())[2], "[sighs]")
        self.serve(Fake(("[[",)))
        self.assertEqual(run(self.chat_turn())[2], "[[")

    def test_routed_turn_redoes_the_step_on_the_tool_model(self):
        fake = Fake(("[[tools]]",), helper=("Opened it.",))
        self.serve(fake)
        rows = [(1, {"role": "user", "content": "how was your day"})]
        turn = llm.make_turn(self.cfg, ("You are Nova.", ""), rows)
        self.assertIsInstance(turn, llm.RoutedTurn)
        text, calls, heard = run(turn)
        self.assertEqual((text, heard), ("Opened it.", "Opened it."))
        self.assertEqual([port for port, _ in fake.seen], [8111, 9])
        self.assertIn("tools", fake.seen[1][1])

    def test_alone_it_says_it_cannot_act(self):
        self.cfg["models"]["tools"] = dict(QWEN)
        fake = Fake(("ok",))
        self.serve(fake)
        run(llm.make_turn(self.cfg, ("You are Nova.", ""), [(1, {"role": "user", "content": "hi"})]))
        system = fake.seen[0][1]["messages"][0]["content"]
        self.assertIn(llm.TALK_ONLY, system)
        self.assertNotIn(llm.HAND_OVER_MARK, system)

    def test_server_command_is_text_only_with_the_set_context(self):
        cmd = local_llama.command({"qwen_server": "llama-server.exe", "qwen_model": "q.gguf", "qwen_ctx": 16384}, 5000)
        self.assertNotIn("--mmproj", cmd)
        self.assertEqual(cmd[cmd.index("-c") + 1], "16384")
        self.assertEqual(cmd[cmd.index("--port") + 1], "5000")

    def test_the_small_model_cannot_be_the_tool_model(self):
        with self.assertRaises(models.Invalid):
            models._clean("tools", {"provider": "qwen"})
        self.assertEqual(models._clean("tools", {"provider": "qwen4"})["model"], "qwen4-35b-a3b")

    def test_two_local_models_are_not_mixed(self):
        self.cfg["models"]["tools"] = models._clean("tools", {"provider": "qwen4"})
        with mock.patch.object(models, "write_json") as wrote, self.assertRaises(models.Invalid):
            models.save(self.cfg, {"chat": {"provider": "qwen"}, "tools": {"provider": "qwen4"}})
        wrote.assert_not_called()

    def test_big_model_command_has_vision_drafter_and_mmap(self):
        cfg = {"qwen_server": "llama-server.exe", "qwen4_model": "big.gguf", "qwen4_mmproj": "mm.gguf",
               "qwen4_draft": "mtp.gguf"}
        cmd = local_llama.command(cfg, 5000, "qwen4")
        self.assertEqual(cmd[0], "llama-server.exe")   # borrowed from qwen_server
        self.assertEqual(cmd[cmd.index("--mmproj") + 1], "mm.gguf")
        self.assertEqual(cmd[cmd.index("-md") + 1], "mtp.gguf")
        self.assertNotIn("-lm", cmd)
        self.assertIn("-lm", local_llama.command({"qwen_model": "q.gguf"}, 5000, "qwen"))

    def test_fit_target_leaves_gpu_room_for_the_vaults_model(self):
        # Live stall: the vault's own 4B loaded onto the GPU after qwen4 had taken all of it, and
        # her prompt then sat at one batch for minutes. A margin keeps room for the vault's model.
        cfg = {"qwen4_model": "big.gguf", "qwen4_fit_target": 4608}
        cmd = local_llama.command(cfg, 5000, "qwen4")
        self.assertEqual(cmd[cmd.index("--fit-target") + 1], "4608")
        self.assertNotIn("--fit-target", local_llama.command({"qwen_model": "q.gguf"}, 5000, "qwen"))

    def test_lend_forwards_to_her_model_without_thinking(self):
        # The vault reads pages with her Qwen4 instead of loading its own model on the same GPU.
        seen = []

        def answer(request):
            seen.append((str(request.url), json.loads(request.content)))
            return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

        http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        cfg = {"qwen4_model": "big.gguf"}
        with mock.patch.object(local_llama.Server, "ensure", lambda s, c: "http://127.0.0.1:5555"):
            status, body = asyncio.run(local_llama.lend(cfg, "qwen4", {"messages": [], "stream": True}, http))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["choices"][0]["message"]["content"], "hello")
        url, sent = seen[0]
        self.assertEqual(url, "http://127.0.0.1:5555/v1/chat/completions")
        self.assertEqual(sent["chat_template_kwargs"], {"enable_thinking": False})
        self.assertFalse(sent["stream"])

    def test_lend_refuses_an_unknown_model_and_reports_a_missing_one(self):
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
        status, _ = asyncio.run(local_llama.lend({}, "nope", {"messages": []}, http))
        self.assertEqual(status, 404)
        with mock.patch.object(local_llama.Server, "ensure", REAL_ENSURE), \
                mock.patch.dict(local_llama.SERVERS, {}, clear=True):
            status, body = asyncio.run(local_llama.lend({}, "qwen4", {"messages": []}, http))
        self.assertEqual(status, 503)
        self.assertIn("not set up", json.loads(body)["error"])

    def test_starting_one_model_stops_the_other(self):
        small, big = local_llama.Server("qwen"), local_llama.Server("qwen4")
        small.proc = mock.Mock(poll=mock.Mock(return_value=None))
        stopped = []
        with mock.patch.dict(local_llama.SERVERS, {"qwen": small, "qwen4": big}, clear=True), \
                mock.patch.object(local_llama.Server, "stop", lambda s: stopped.append(s.prefix)):
            with self.assertRaises(local_llama.NotReady):   # no files: it gets no further
                REAL_ENSURE(big, {})
        self.assertEqual(stopped, ["qwen"])

    def test_qwen4_gets_the_candour_note_and_its_thinking_switch(self):
        # Measured: without the note it told Xinjiang in Beijing's terms and dodged a joke.
        big = models._clean("chat", {"provider": "qwen4"})
        self.cfg["models"] = {"chat": big, "tools": dict(big)}
        rows = [(1, {"role": "user", "content": "hi"})]
        for setting, sent in ((None, None), (True, None), (False, {"enable_thinking": False})):
            if setting is None:
                self.cfg.pop("qwen4_thinking", None)
            else:
                self.cfg["qwen4_thinking"] = setting
            fake = Fake(("ok",))
            self.serve(fake)
            run(llm.make_turn(self.cfg, ("You are Nova.", ""), rows))
            body = fake.seen[0][1]
            self.assertIn(llm.CANDOUR, body["messages"][0]["content"])
            self.assertIn("tools", body)
            self.assertEqual(body.get("chat_template_kwargs"), sent)

    def test_the_small_model_gets_no_candour_note(self):
        fake = Fake(("ok",))
        self.serve(fake)
        run(self.chat_turn())
        self.assertNotIn(llm.CANDOUR, fake.seen[0][1]["messages"][0]["content"])

    def test_missing_files_give_a_plain_error(self):
        with self.assertRaises(local_llama.NotReady) as e:
            REAL_ENSURE(local_llama.Server(), {"qwen_server": "", "qwen_model": ""})
        self.assertNotIn("\\", str(e.exception))


if __name__ == "__main__":
    unittest.main()
