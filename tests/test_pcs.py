"""The other PCs' reports (app/pcs.py) and how the status page and the App Monitor show them."""
import asyncio
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import pcs, statuspage
from app.dashboard import Monitor
from tests.test_statuspage import HOST, LAYOUT, PORT, REGISTRY, Scoped

KEY = "sph_" + "a" * 40
REPORT = {"label": "OMEN", "cpu_percent": 42.5, "cores": 16, "mem_used_mb": 9000, "mem_total_mb": 16000,
          "uptime_seconds": 3600, "gpus": [{"util_percent": 30, "vram_used_mb": 2000, "vram_total_mb": 8000}],
          "disks": [{"drive": "C", "free_mb": 200000, "total_mb": 1000000}]}


class Clock:
    def __init__(self, now=100000.0):
        self.now = now

    def __call__(self):
        return self.now


def board(clock=None, **opt):
    b = pcs.Board({"pc_reports": opt} if opt else {}, path="", clock=clock or Clock())
    b._ask_gateway = lambda key: key == KEY   # the gateway's /v1/me, faked
    return b


def post(b, body, key=KEY):
    headers = {"authorization": f"Bearer {key}"} if key else {}
    return asyncio.run(b.handle(headers, json.dumps(body).encode() if not isinstance(body, bytes) else body))


class ParseTests(unittest.TestCase):
    def test_a_good_report_is_kept_as_numbers_and_a_label(self):
        r = pcs.parse(json.dumps({**REPORT, "user": "someone", "host": "DESKTOP-1", "processes": ["x"]}))
        self.assertEqual(set(r), {"label", "cpu_percent", "cores", "mem_used_mb", "mem_total_mb", "uptime_seconds",
                                  "gpus", "disks"})
        self.assertEqual(r["disks"], [{"drive": "C", "free_mb": 200000.0, "total_mb": 1000000.0}])

    def test_bad_reports_are_refused(self):
        bad = [b"nope", b"[]", {**REPORT, "label": "<script>"}, {**REPORT, "label": ""}, {**REPORT, "label": "x" * 30},
               {**REPORT, "cpu_percent": 101}, {**REPORT, "cpu_percent": True}, {**REPORT, "mem_total_mb": 0},
               {**REPORT, "disks": [{"drive": "C:\\Users", "free_mb": 1, "total_mb": 2}]},
               {**REPORT, "gpus": [{}] * 5}, {**REPORT, "cpu_percent": float("nan")}]
        for body in bad:
            with self.assertRaises(ValueError, msg=str(body)[:60]):
                pcs.parse(body if isinstance(body, bytes) else json.dumps(body))

    def test_ids(self):
        self.assertEqual(pcs.ident_of("OMEN 2"), "pc-omen-2")
        self.assertTrue(pcs.is_pc("pc-omen-2"))
        self.assertFalse(pcs.is_pc("nova"))


class BoardTests(unittest.TestCase):
    def test_a_post_needs_a_key_the_gateway_accepts(self):
        b = board()
        self.assertEqual(post(b, REPORT, key=None)[0], 401)
        self.assertEqual(post(b, REPORT, key="sph_" + "b" * 40)[0], 401)
        self.assertEqual(post(b, REPORT), (200, {"ok": True, "id": "pc-omen"}))
        self.assertEqual(post(b, {**REPORT, "cpu_percent": -1})[0], 400)
        self.assertEqual(post(b, b"x" * (pcs.MAX_BODY + 1))[0], 413)

    def test_gateway_down_refuses_without_remembering(self):
        b = board()
        b._ask_gateway = lambda key: None
        self.assertEqual(post(b, REPORT)[0], 503)
        b._ask_gateway = lambda key: True
        self.assertEqual(post(b, REPORT)[0], 200)

    def test_a_key_is_limited_per_minute(self):
        clock = Clock()
        b = board(clock)
        codes = []
        for _ in range(pcs.PER_MINUTE + 1):
            codes.append(post(b, REPORT)[0])
        self.assertEqual(codes[-1], 429)
        clock.now += 61
        self.assertEqual(post(b, REPORT)[0], 200)

    def test_status_follows_reports_and_disks_not_load(self):
        clock = Clock()
        b = board(clock)
        service = {"id": "pc-omen", "name": "OMEN"}
        self.assertEqual(b.check(service)["detail"], "Not reporting")
        post(b, {**REPORT, "cpu_percent": 99, "mem_used_mb": 15900})   # busy is normal on these PCs
        self.assertEqual((b.check(service)["status"], b.check(service)["detail"]), ("up", "Reporting"))
        post(b, {**REPORT, "disks": [{"drive": "D", "free_mb": 50, "total_mb": 1000}]})
        self.assertEqual((b.check(service)["status"], b.check(service)["detail"]), ("degraded", "Low disk space"))
        clock.now += 181
        self.assertEqual((b.check(service)["status"], b.check(service)["detail"]), ("down", "Not reporting"))

    def test_forgotten_after_a_week_and_capped(self):
        clock = Clock()
        b = board(clock)
        post(b, REPORT)
        clock.now += 8 * 86400
        self.assertEqual(b.known(), ())
        for n in range(pcs.MAX_PCS):
            self.assertIsNotNone(b.accept(pcs.parse(json.dumps({**REPORT, "label": f"pc{n}"}))))
        self.assertIsNone(b.accept(pcs.parse(json.dumps({**REPORT, "label": "one-too-many"}))))

    def test_view_has_rows_and_totals_of_the_fresh_ones(self):
        clock = Clock(3000.0)
        b = board(clock)
        b.accept(pcs.parse(json.dumps(REPORT)))
        b.accept(pcs.parse(json.dumps({**REPORT, "label": "Laptop", "cpu_percent": 10, "cores": 8, "gpus": [],
                                       "mem_used_mb": 4000, "mem_total_mb": 8000})))
        clock.now += 60
        b.accept(pcs.parse(json.dumps({**REPORT, "cpu_percent": 47.5})))
        v = b.view()
        self.assertEqual([p["name"] for p in v["pcs"]], ["Laptop", "OMEN"])
        omen = v["pcs"][1]
        self.assertEqual(omen["rows"], [[3000, 45.0, 9000.0, 30.0]])
        self.assertEqual(v["total"]["reporting"], 2)
        self.assertEqual(v["total"]["mem_total_mb"], 24000.0)
        self.assertEqual(v["total"]["cores"], 24.0)
        self.assertAlmostEqual(v["total"]["cpu_cores_busy"], 0.475 * 16 + 0.1 * 8, places=2)
        clock.now += 200                                      # Laptop went quiet; OMEN too
        self.assertEqual(b.view()["total"]["reporting"], 0)

    def test_saved_and_loaded(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pcs.json")
            clock = Clock()
            b = pcs.Board({}, path=path, clock=clock)
            b.accept(pcs.parse(json.dumps(REPORT)))
            b.save(force=True)
            again = pcs.Board({}, path=path, clock=clock)
            self.assertEqual(again.known(), (("pc-omen", "OMEN"),))
            self.assertEqual(again.view()["pcs"][0]["rows"], b.view()["pcs"][0]["rows"])


async def snapshot():
    return {"time": 1.0, "series": {"pc-omen": [[0, 1, 0, 0]]}, "apps": [
        {"id": "nova", "name": "Nova", "status": "up", "latency_ms": 5},
        {"id": "pc-omen", "name": "OMEN", "status": "down", "latency_ms": None, "detail": "Not reporting",
         "metrics": {"report_age_seconds": 400}}]}


class StatusPageTests(unittest.TestCase):
    def setUp(self):
        self.board = board()
        patcher = patch.object(pcs, "_board", self.board)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.status = statuspage.StatusPort({"status_hostname": HOST, "status_port": PORT, **REGISTRY}, snapshot)
        served = self.status.wrap(FastAPI())
        self.public = TestClient(Scoped(served, PORT), base_url=f"https://{HOST}")

    def test_reporters_post_to_the_status_port(self):
        r = self.public.post(pcs.REPORT, json=REPORT, headers={"Authorization": f"Bearer {KEY}"})
        self.assertEqual((r.status_code, r.json()), (200, {"ok": True, "id": "pc-omen"}))
        self.assertEqual(self.public.post(pcs.REPORT, json=REPORT).status_code, 401)
        self.assertEqual(self.public.get(pcs.REPORT).status_code, 404)
        # still read-only everywhere else
        self.assertEqual(self.public.post("/status/api", json={}).status_code, 405)

    def test_everyone_sees_the_pcs_row_and_panel(self):
        self.public.post(pcs.REPORT, json=REPORT, headers={"Authorization": f"Bearer {KEY}"})
        api = self.public.get("/status/api").json()
        self.assertIn({"id": "pcs", "name": "Other PCs", "members": ["pc-omen"], "color": "#4fb39a"}, api["groups"])
        row = next(a for a in api["apps"] if a["id"] == "pc-omen")
        self.assertEqual((row["name"], row["status"], row["detail"]), ("OMEN", "down", "Not reporting"))
        self.assertIn("pc-omen", api["series"])
        panel = self.public.get("/status/api/pcs").json()
        self.assertEqual(panel["pcs"][0]["name"], "OMEN")
        self.assertEqual(panel["total"]["reporting"], 1)

    def test_off_when_not_public(self):
        self.board.opt["public"] = False
        self.assertEqual(self.public.get("/status/api/pcs").status_code, 404)
        api = self.public.get("/status/api").json()
        self.assertNotIn("pc-omen", [a["id"] for a in api["apps"]])


class MonitorTests(unittest.TestCase):
    def test_each_reporting_pc_is_a_service_that_is_never_repaired(self):
        b = board()
        with patch.object(pcs, "_board", b):
            monitor = Monitor({})
            self.assertNotIn("pc-omen", [s["id"] for s in monitor.services()])
            post(b, REPORT)
            listed = {s["id"]: s for s in monitor.services()}
            self.assertEqual((listed["pc-omen"]["kind"], listed["pc-omen"]["repair"]), ("pc", False))
            self.assertEqual(asyncio.run(monitor.check(None, listed["pc-omen"]))["status"], "up")
            for part in ("postgres", "valkey", "tunnel", "registry", "anubis"):
                self.assertEqual((listed[part]["kind"], listed[part]["repair"]), ("pods", False))

    def test_the_status_page_layout_names_them(self):
        self.assertEqual(statuspage.groups(["nova", "pc-b", "pc-a"], LAYOUT)[-1],
                         {"id": "pcs", "name": "Other PCs", "members": ["pc-b", "pc-a"]})


if __name__ == "__main__":
    unittest.main()
