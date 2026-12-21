"""Casual chat goes to a fast model, real work to the big one, by a rule set in config.json
("fast_chat"). With one local thinking model for both, casual turns skip the thinking instead."""
import asyncio
import json
import unittest
from unittest import mock

import httpx

import tests  # noqa: F401  (throwaway schema)
from app import fast_route, llm, local_llama, models

QWEN4 = {"provider": "qwen4", "model": "qwen4-35b-a3b", "base_url": "http://127.0.0.1/v1", "vision": True}
BIG = {"provider": "custom", "model": "big", "base_url": "http://127.0.0.1:9/v1", "vision": False}
SYSTEM = ("stable", "## Environment\nNow")


def sse(*pieces):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}" for p in pieces]
    lines.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}))
    return ("\n\n".join(lines + ["data: [DONE]"]) + "\n\n").encode()


def rows(text):
    return [(1, {"role": "user", "content": text})]


class Rule(unittest.TestCase):
    def cfg(self, **opts):
        return {"fast_chat": {"enabled": True, **opts}}

    def test_off_unless_enabled(self):
        self.assertFalse(fast_route.casual({}, "hey there"))
        self.assertFalse(fast_route.casual({"fast_chat": {"enabled": False}}, "hey there"))

    def test_greetings_and_jokes_are_casual(self):
        for text in ("hey nova", "good morning!", "tell me a joke", "lol that's great", "how are you doing"):
            self.assertTrue(fast_route.casual(self.cfg(), text), text)

    def test_work_is_not(self):
        for text in ("open spotify", "search the web for flights to tokyo", "what's the weather",
                     "restart the vpn panel", "check https://example.com", "read C:\\notes.txt",
                     "hey can you play some music"):
            self.assertFalse(fast_route.casual(self.cfg(), text), text)

    def test_long_messages_and_pictures_go_to_the_big_model(self):
        self.assertFalse(fast_route.casual(self.cfg(max_words=5), "I had such a long and odd day today honestly"))
        self.assertFalse(fast_route.casual(self.cfg(), "hey", images=True))

    def test_owner_patterns_win(self):
        cfg = self.cfg(work=[r"\bspreadsheet\b"], casual=[r"^roast me\b"])
        self.assertFalse(fast_route.casual(cfg, "hi, spreadsheet time"))
        self.assertTrue(fast_route.casual(cfg, "roast me about my search history"))


class Routing(unittest.TestCase):
    def setUp(self):
        for target, value in ((local_llama.Server, "ensure"), (models, "key")):
            p = mock.patch.object(target, value, return_value="http://127.0.0.1:8111" if value == "ensure" else "")
            p.start()
            self.addCleanup(p.stop)
        self.seen = []

        def answer(request):
            self.seen.append((request.url.port, json.loads(request.content)))
            return httpx.Response(200, content=sse("[happy] hi"), headers={"content-type": "text/event-stream"})

        p = mock.patch.object(llm, "_http", httpx.AsyncClient(transport=httpx.MockTransport(answer)))
        p.start()
        self.addCleanup(p.stop)

    def run_turn(self, turn):
        async def on_delta(_):
            pass
        return asyncio.run(turn.step(on_delta, True))

    def test_same_local_model_skips_thinking_on_casual_turns_only(self):
        cfg = {"models": {"chat": dict(QWEN4), "tools": dict(QWEN4)}, "fast_chat": {"enabled": True}}
        self.run_turn(llm.make_turn(cfg, SYSTEM, rows("hey nova")))
        self.run_turn(llm.make_turn(cfg, SYSTEM, rows("open my downloads folder")))
        first, second = (body for _, body in self.seen)
        self.assertEqual(first.get("chat_template_kwargs"), {"enable_thinking": False})
        self.assertNotIn("chat_template_kwargs", second)

    def test_fast_model_takes_casual_turns_and_the_big_one_the_rest(self):
        cfg = {"models": {"chat": dict(BIG), "tools": dict(BIG)},
               "fast_chat": {"enabled": True, "model": "qwen"}}
        self.run_turn(llm.make_turn(cfg, SYSTEM, rows("hey nova")))
        self.run_turn(llm.make_turn(cfg, SYSTEM, rows("search the web for cheap gpus")))
        self.assertEqual([port for port, _ in self.seen], [8111, 9])
        self.assertNotIn("tools", self.seen[0][1])   # the 4B only talks
        self.assertIn("tools", self.seen[1][1])

    def test_fast_model_is_skipped_when_it_would_unload_the_big_local_one(self):
        cfg = {"models": {"chat": dict(QWEN4), "tools": dict(QWEN4)},
               "fast_chat": {"enabled": True, "model": "qwen"}}
        turn = llm.make_turn(cfg, SYSTEM, rows("hey nova"))
        self.assertEqual(turn.spec["provider"], "qwen4")
        self.run_turn(turn)
        self.assertEqual(self.seen[0][1].get("chat_template_kwargs"), {"enable_thinking": False})

    def test_claude_keeps_casual_turns_when_the_fast_model_is_local(self):
        # Switching to Claude under the gear must not leave small talk on the local 4B, whose
        # 8K context cannot hold her prompt (it answered 400 exceed_context_size_error).
        claude = {"provider": "claude", "model": "claude-haiku-5-5"}
        cfg = {"models": {"chat": dict(claude), "tools": dict(claude)}, "claude_model": "claude-haiku-5-5", "provider": "claude",
               "fast_chat": {"enabled": True, "model": "qwen"}}
        self.assertIsNone(fast_route.fast_spec(cfg))
        turn = llm.make_turn(cfg, SYSTEM, rows("hey nova"))
        self.assertNotIsInstance(turn, llm.RoutedTurn)
        self.assertNotEqual(getattr(turn, "spec", {}).get("provider"), "qwen")

    def test_routed_turn_sends_work_straight_to_the_tool_model_when_enabled(self):
        cfg = {"models": {"chat": {"provider": "qwen", "model": "qwen3-vl-4b",
                                    "base_url": "http://127.0.0.1/v1", "vision": False},
                          "tools": dict(BIG)},
               "fast_chat": {"enabled": True, "max_words": 4}}
        turn = llm.make_turn(cfg, SYSTEM, rows("so tell me what you think about my day today"))
        self.assertEqual(turn.role, "tools")   # too long to count as casual
        turn = llm.make_turn(cfg, SYSTEM, rows("hey nova"))
        self.assertEqual(turn.role, "chat")


if __name__ == "__main__":
    unittest.main()
