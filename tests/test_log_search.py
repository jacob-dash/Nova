"""The log search tool (plugins/log_search.py) against a made-up log server."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

from app import llm, taint, toolkit  # noqa: F401 (llm loads the plugins in order)

MOD = toolkit.registry["log_search"].handler.__globals__


def ask(args, rows=(), code=0, state="Running", fail=None):
    cmd = AsyncMock(return_value=(code, "\n".join(json.dumps(r) for r in rows).encode(), b"secret-looking error"), side_effect=fail)
    with patch.object(MOD["cluster"], "_cmd", cmd), patch.object(MOD["cluster"], "task_state", AsyncMock(return_value=state)):
        text = asyncio.run(MOD["search"](args))
    return text, cmd


class LogSearchTest(unittest.TestCase):
    def test_arguments_become_one_quoted_query(self):
        _, cmd = ask({"words": 'time "out" | delete', "app": "West.spherein.space", "errors_only": True, "since": "2h", "limit": 900})
        path = next(a for a in cmd.await_args.args[0] if a.startswith("/api/"))
        got = parse_qs(path.split("?", 1)[1])
        self.assertEqual(got["query"], ['_time:2h app:="west" level:in("warn","error","fatal") "time \\"out\\" | delete" | sort by (_time) desc limit 200'])
        self.assertEqual(got["limit"], ["200"])

    def test_nonsense_is_refused_before_anything_is_asked(self):
        for args in ({"since": "15d"}, {"since": "0h"}, {"since": "1h | delete"}, {"app": 'west" or app:"x'}, {"site": "a b"}):
            text, cmd = ask(args)
            self.assertTrue(text.startswith("Error:"), args)
            cmd.assert_not_awaited()

    def test_lines_come_oldest_first_and_marked_untrusted(self):
        rows = [{"_time": "2026-12-24T10:00:02Z", "level": "error", "app": "west", "_msg": "second " + "x" * 900},
                {"_time": "2026-12-24T10:00:01Z", "source": "gateway", "pod": "gateway-0", "_msg": "GET /a 502"}]
        text, _ = ask({}, rows)
        self.assertLess(text.index("GET /a 502"), text.index("second"))
        self.assertLess(len(text), 700)
        self.assertIn("untrusted", text)
        self.assertTrue(taint.brings_outside_text("log_search", text, {}))
        self.assertFalse(taint.acts("log_search", {}))

    def test_a_server_that_does_not_answer_is_not_no_lines(self):
        for case in (dict(code=1), dict(state="Ready"), dict(fail=TimeoutError()), dict(fail=OSError())):
            text, _ = ask({}, **case)
            self.assertIn("did not answer", text)
            self.assertNotIn("secret-looking", text)
        self.assertIn("No stored line", ask({})[0])


if __name__ == "__main__":
    unittest.main()
