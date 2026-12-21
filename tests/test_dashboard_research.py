import socket
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from app.dashboard import make_router
from plugins import research_safety as research


class ResearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_url_never_uses_network(self):
        with patch.object(httpx, "AsyncClient", side_effect=AssertionError("Network forbidden")), \
                patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS forbidden")):
            result = await research.inspect_url_private({"url": "https://example.com/?url=https%3A%2F%2Fdestination.test%2Fx"}, None)
            opaque = await research.inspect_url_private({"url": "https://bit.ly/opaque"}, None)
        self.assertIn("2. https://destination.test/x", result)
        self.assertIn("unverified", result)
        self.assertIn("cannot be expanded", opaque)

    async def test_url_rejects_credentials_and_bad_schemes(self):
        for value in ("file:///secret", "https://user:pass@example.com", "https://example.com:bad"):
            self.assertIn("valid HTTP(S)", await research.inspect_url_private({"url": value}, None))

    async def test_dnssec_does_not_claim_false_ad_is_broken(self):
        records = {"Status": 0, "AD": False, "Answer": []}
        with patch.object(research, "_dns", AsyncMock(return_value=records)):
            result = await research.dnssec_observe({"domain": "example.com"}, None)
        self.assertIn("AD=false is inconclusive", result)
        self.assertIn("Google receives", result)

    async def test_search_links_are_encoded_and_do_not_search_discord(self):
        result = await research.public_discord_search_links({"query": "display name"}, None)
        self.assertIn("display+name", result)
        self.assertIn("private servers are not searched", result)


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    async def test_four_app_monitoring_is_read_only_and_cached(self):
        app = FastAPI()
        app.include_router(make_router({"port":8777,"game_link":"","discord_env":"no-such-file.env"}))
        calls = []
        payloads = {
            "/api/health": {"ok":True,"events":40,"queued":3,"triage":"claude","uptimeSec":120},
            "/api/events": {"events":[{"category":"world"},{"category":"world"},{"category":"tech"}]},
            "/api/board": {"tiles":[{"symbol":"TEST","price":100,"change":1.2,"open":True}],"range":"1D"},
            "/api/extras": {"breadth":{"up":60,"down":39,"of":100}},
            "/api/status": {"name":"Nova","boot":"100","tts":True,"stt":True},
            "/api/usage": {"today":{"calls":5,"input":1000,"output":100}},
        }
        async def get(client, url, **kwargs):
            calls.append((url,kwargs))
            if ":8791" in url: raise httpx.ConnectError("offline")
            return httpx.Response(200,json=payloads[httpx.URL(url).path],request=httpx.Request("GET",url))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
            quiet = lambda ident: AsyncMock(return_value=dict(id=ident, name=ident, status="up", latency_ms=None, metrics={}, detail="", data={}))
            with patch.object(httpx.AsyncClient,"get",get),patch('app.newsmap._env',return_value={"PORT":"3000","PUBLIC_URL":"https://news.example.com"}),                     patch('app.cluster.cluster_check', quiet("cluster")), patch('app.cluster.hostlink_check', quiet("hostlink")),                     patch('app.cluster.pods_check', AsyncMock(side_effect=lambda s: dict(id=s["id"], name=s["name"], status="up", latency_ms=None, metrics={}, detail="", data={}))), patch('app.dashboard.STALL', 1e9):   # no retake of a look on a busy machine (it made this count 8 now and then)
                first=await client.request("GET","/api/dashboard?url=http://untrusted.test")
                second=await client.request("GET","/api/dashboard")
            page=await client.get("/dashboard")
            mutation=await client.post("/api/dashboard/action",json={"tool":"risk_register"})
        data=first.json()
        self.assertEqual(len(calls),7,[u for u,_ in calls])
        self.assertTrue(all(url.startswith("http://127.0.0.1:") for url,_ in calls))
        infra = ["postgres","valkey","tunnel","registry","anubis"]   # the cluster's parts (dashboard.PODS)
        self.assertEqual([a["id"] for a in data["apps"]],["newsmap","marketwall","nova","streamwall","hytale","cluster","hostlink"] + infra)
        self.assertEqual([a["status"] for a in data["apps"]],["up","up","up","down","down","up","up"] + ["up"] * 5)
        self.assertEqual(data["apps"][4]["detail"],"Not set up (game_link)")
        self.assertEqual(data["apps"][0]["data"]["categories"][0],{"label":"world","value":2})
        self.assertEqual(data["apps"][2]["metrics"]["tokens_today"],1100)
        self.assertEqual(data["apps"][3]["metrics"],{})
        self.assertEqual(calls[0][1]["headers"]["Host"],"news.example.com")
        series=second.json()["series"]
        self.assertEqual(set(series),{"newsmap","marketwall","nova","streamwall","hytale","cluster","hostlink", *infra})
        self.assertEqual(len(series["nova"]),1)
        self.assertEqual(series["nova"][0][1:4],[1,0,0])
        self.assertEqual(series["streamwall"][0][1:4],[0,0,1])
        self.assertIsNone(series["streamwall"][0][4])
        self.assertEqual(second.json()["window_seconds"],86400)
        for key in ("actions","tools","workspace","connections"):self.assertNotIn(key,data)
        self.assertEqual(mutation.status_code,404)
        self.assertIn("Service health",page.text)

    async def test_degraded_news_health_and_optional_stats_failure(self):
        from app.dashboard import Monitor
        monitor=Monitor({})
        def respond(request):
            return httpx.Response(503,json={"ok":False,"events":12,"queued":60,"problems":["No source poll"]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            app=await monitor.probe(client,("newsmap","NewsMap","http://127.0.0.1:3000",{}))
        self.assertEqual(app["status"],"degraded")
        self.assertEqual(app["metrics"]["events"],12)
        self.assertTrue(app["data"]["stats_unavailable"])
        self.assertNotIn("categories",app["data"])

    def test_history_buckets_persist_and_expire(self):
        import tempfile, time as _t
        from app.dashboard import Monitor, WINDOW
        with tempfile.TemporaryDirectory() as tmp:
            m=Monitor({"dashboard_history":tmp+"/h.json"})
            now=_t.time()
            m.record(now-WINDOW-900,[{"id":"nova","status":"up","latency_ms":5}])
            m.record(now,[{"id":"nova","status":"up","latency_ms":4},{"id":"newsmap","status":"degraded","latency_ms":None}])
            m.record(now,[{"id":"nova","status":"down","latency_ms":None}])
            self.assertEqual(len(m.series()["nova"]),1)
            self.assertEqual(m.series()["nova"][0][1:],[1,0,1,4.0,4.0])
            m.save(); fresh=Monitor({"dashboard_history":tmp+"/h.json"}); fresh.load()
            self.assertEqual(fresh.series(),m.series())

    async def test_monitor_rejects_remote_origin_without_requests(self):
        from app.dashboard import Monitor
        client=AsyncMock()
        result=await Monitor({}).probe(client,("marketwall","MarketWall","https://remote.example.com",{}))
        self.assertEqual(result["status"],"down")
        client.get.assert_not_called()
