"""server.quiet_hangups: a peer hanging up first is not logged as a traceback; real errors still are."""
import unittest
from unittest.mock import MagicMock

from app import server


class QuietLogTest(unittest.TestCase):
    def test_a_reset_while_closing_is_dropped(self):
        loop = MagicMock()
        for error in (ConnectionResetError(10054, "forcibly closed"), ConnectionAbortedError(10053, "aborted")):
            server.quiet_hangups(loop, {"message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
                                        "exception": error, "handle": "<Handle _ProactorBasePipeTransport._call_connection_lost()>"})
        loop.default_exception_handler.assert_not_called()

    def test_everything_else_is_still_reported(self):
        loop = MagicMock()
        contexts = [{"message": "Task exception was never retrieved", "exception": ConnectionResetError(10054, "x")},
                    {"message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
                     "exception": ValueError("x"), "handle": "<Handle _call_connection_lost()>"},
                    {"message": "something without an exception"}]
        for context in contexts:
            server.quiet_hangups(loop, context)
        self.assertEqual(loop.default_exception_handler.call_count, len(contexts))


if __name__ == "__main__":
    unittest.main()
