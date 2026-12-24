"""Leases on her local models (app/local_llama.py): another program uses one without it being unloaded under it, and
without it ever stopping another model. No model is started; a fake process stands in."""
import asyncio
import contextlib
import itertools
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from app import local_llama as ll


class Proc:
    pid = 0

    def __init__(self): self.code = None
    def poll(self): return self.code
    def terminate(self): self.code = 0
    def wait(self, *a): return 0


class LeaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = {}
        for name in ("qwen_server", "qwen_model", "qwen4_model"):
            file = Path(self.tmp.name) / (name + ".gguf")
            file.write_text("x")
            self.cfg[name] = str(file)
        self.cfg["qwen4_parallel"] = 2
        self.started = []

        def popen(cmd, **k):
            self.started.append(cmd)
            return Proc()
        for p in (mock.patch.object(ll, "SERVERS", {}), mock.patch.object(ll.subprocess, "Popen", popen),
                  mock.patch.object(ll.Server, "_tie", lambda s, p: None), mock.patch.object(ll.Server, "_watch", lambda s, i: None),
                  mock.patch.object(ll.httpx, "get", lambda *a, **k: mock.Mock(status_code=200))):
            p.start()
            self.addCleanup(p.stop)

    def lease(self, prefix="qwen4", wait=5, ident=None):
        self.ident = ident or f"{next(IDS):032x}"
        return asyncio.run(ll.lease(self.cfg, prefix, self.ident, wait))

    def idle(self, s, idle=600):
        """One round of the real idle watcher, long after the last use."""
        s.last_used = time.monotonic() - 10_000
        with mock.patch.object(ll.time, "sleep", side_effect=[None, StopIteration]):
            try:
                WATCH(s, idle)
            except StopIteration:
                pass
        return s.running()

    def test_a_lease_starts_the_model_and_keeps_it_loaded(self):
        status, got = self.lease()
        self.assertEqual(status, 200)
        s = ll.server("qwen4")
        self.assertEqual(got["port"], int(s.url.rsplit(":", 1)[1]))
        self.assertTrue(self.idle(s))
        self.assertTrue(ll.end_lease(self.ident))
        self.assertFalse(ll.end_lease(self.ident))
        self.assertLess(time.monotonic() - s.last_used, 5)   # given back: the idle time starts now
        self.assertFalse(self.idle(s))

    def test_a_forgotten_lease_ends_by_itself(self):
        _, got = self.lease()
        s = ll.server("qwen4")
        s.leases[self.ident] = (time.monotonic() - 1, True)
        self.assertFalse(self.idle(s))

    def test_the_same_id_is_the_same_lease_and_one_given_back_is_never_granted(self):
        self.assertEqual(self.lease(ident="a" * 32)[0], 200)
        self.assertEqual(self.lease(ident="a" * 32)[0], 200)
        self.assertEqual(ll.server("qwen4").leased(), ["a" * 32])
        ll.end_lease("a" * 32)
        ll.end_lease("b" * 32)                                # before it was ever granted
        for ident in ("a" * 32, "b" * 32):
            self.assertEqual(self.lease(ident=ident)[0], 410)
        self.assertEqual(ll.server("qwen4").leased(), [])

    def test_one_slot_stays_hers(self):
        self.assertEqual(self.lease()[0], 200)
        self.assertEqual(self.lease()[0], 429)

    def test_it_never_stops_another_model_but_hers_does(self):
        ll.server("qwen").ensure(self.cfg)
        status, got = self.lease()
        self.assertEqual((status, "error" in got), (409, True))
        self.assertTrue(ll.server("qwen").running())
        ll.server("qwen").stop()
        self.assertEqual(self.lease()[0], 200)
        ll.server("qwen").ensure(self.cfg)                    # her own conversation goes first, lease or not
        self.assertFalse(ll.server("qwen4").running())

    def test_not_while_she_is_answering_unless_it_runs_beside(self):
        with ll.chatting():
            self.assertEqual(self.lease(wait=0), (202, {"state": "chatting"}))
            self.assertEqual(self.started, [])
            self.cfg["qwen4_beside"] = True
            self.assertEqual(self.lease()[0], 200)

    def test_a_slow_load_goes_on_and_is_there_the_next_time(self):
        ready = [False]
        with mock.patch.object(ll.httpx, "get", lambda *a, **k: mock.Mock(status_code=200 if ready[0] else 503)):
            self.assertEqual(self.lease(wait=0), (202, {"state": "loading"}))
            self.assertEqual(self.lease(wait=0), (202, {"state": "loading"}))
            ready[0] = True
            self.assertEqual(self.lease(wait=5)[0], 200)
        self.assertEqual(len(self.started), 1)

    def test_unknown_missing_and_broken(self):
        self.assertEqual(self.lease("nope")[0], 404)
        self.assertEqual([m["name"] for m in ll.available(self.cfg)], ["qwen", "qwen4"])
        self.assertEqual(ll.available({}), [])
        with mock.patch.object(ll.Server, "ensure", side_effect=ll.NotReady("no memory")):
            self.assertEqual(self.lease(), (503, {"error": "no memory"}))

    def test_two_gentle_loads_at_once_load_one_model(self):
        both, refused = threading.Barrier(2), []

        def meet(cfg, p):                       # asked after the look at the other models: here both have looked
            with contextlib.suppress(threading.BrokenBarrierError):
                both.wait(1)
            return False

        def load(s):
            try:
                s.ensure(self.cfg, gentle=True)
            except ll.Taken:
                refused.append(s.prefix)
        servers = {p: ll.Server(p) for p in ("qwen", "qwen4")}
        with mock.patch.object(ll, "SERVERS", servers), mock.patch.object(ll, "_kept_beside", meet):
            threads = [threading.Thread(target=load, args=(s,)) for s in servers.values()]
            for t in threads:
                t.start()
            for t in threads:
                t.join(10)
        self.assertEqual((len(self.started), len(refused)), (1, 1))

    def test_a_lent_request_is_not_unloaded_under(self):
        seen = []

        class Http:
            async def post(http, *a, **k):
                seen.append(self.idle(ll.server("qwen4")))
                return mock.Mock(status_code=200, content=b"{}")
        self.assertEqual(asyncio.run(ll.lend(self.cfg, "qwen4", {"messages": []}, Http()))[0], 200)
        self.assertEqual((seen, ll.server("qwen4").leased()), ([True], []))


IDS = itertools.count(1)
WATCH = ll.Server._watch

if __name__ == "__main__":
    unittest.main()
