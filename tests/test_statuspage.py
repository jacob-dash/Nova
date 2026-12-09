"""The public, read-only App Monitor port (app/statuspage.py)."""
import asyncio
import json
import unittest

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import statuspage
from app.dashboard import Monitor

HOST = "status.example.com"
PORT = 8779

SNAPSHOT = {
    "time": 1.0,
    "series": {"nova": [[0, 1, 0, 0]]},
    "apps": [{
        "id": "nova", "name": "Nova", "status": "up", "latency_ms": 5,
        "url": "http://127.0.0.1:8777", "checked": "GET http://127.0.0.1:8777/api/status",
        "pids": [{"pid": 1, "started": 0}], "ports": [8777],
        "repair": {"fault": None, "hold": "waiting",
                   "job": {"id": "r-1", "status": "working", "thread": "mcp:secret-thread"},
                   "last": {"id": "r-0", "outcome": "fixed", "closed": 1, "thread": "mcp:t",
                            "summary": r"read C:\Users\someone\app.log"}},
    }],
}


class Scoped:
    """TestClient says every request came in on its URL's port; this pins the port instead."""
    def __init__(self, app, port):
        self.app, self.port = app, port

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, server=("127.0.0.1", self.port))
        await self.app(scope, receive, send)


async def snapshot():
    return SNAPSHOT


class StatusPortTest(unittest.TestCase):
    def setUp(self):
        app = FastAPI()

        @app.get("/api/status")
        async def private():
            return {"private": True}

        @app.get("/api/dashboard")
        async def dashboard():
            return SNAPSHOT

        @app.websocket("/ws")
        async def ws(socket):
            await socket.accept()
            await socket.send_text("private")

        self.status = statuspage.StatusPort({"status_hostname": HOST, "status_port": PORT}, snapshot)
        served = self.status.wrap(app)
        self.public = TestClient(Scoped(served, PORT), base_url=f"https://{HOST}")
        self.local = TestClient(Scoped(served, 8777), base_url="http://127.0.0.1:8777")

    def test_serves_the_page_and_its_files(self):
        for path in ("/", "/dashboard", "/status/status.css", "/status/status.js", "/tv.js", "/status/icons/west.svg"):
            r = self.public.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertIn("<title>Status</title>", self.public.get("/").text)
        html = self.public.get("/").text
        self.assertRegex(html, r'href="status/status\.css\?v=[0-9a-f]{10}"')
        self.assertRegex(html, r'src="status/status\.js\?v=[0-9a-f]{10}"')
        self.assertEqual(self.public.get("/status/status.css?v=abc").status_code, 200)
        for private in ("/dashboard.js", "/dashboard.css", "/status/icons/nope.svg"):
            self.assertEqual(self.public.get(private).status_code, 404, private)  # Nova's own dashboard stays hers
        self.assertRegex(html, r'href="status/logo\.svg\?v=[0-9a-f]{10}"')
        for path in ("/status/logo.svg", "/status/apple-touch-icon.png", "/status/site.webmanifest", "/favicon.ico"):
            self.assertEqual(self.public.get(path).status_code, 200, path)
        self.assertEqual(self.public.get("/icons/icon-192.png").status_code, 404)  # Nova's own icons stay hers

    def test_snapshot_is_cleaned(self):
        r = self.public.get("/api/dashboard")
        self.assertEqual(r.status_code, 200)
        app = r.json()["apps"][0]
        for key in ("url", "checked", "pids", "ports", "repair"):
            self.assertNotIn(key, app)
        for private in ("r-1", "r-0", "thread", "summary", "fixed"):
            self.assertNotIn(private, r.text)
        self.assertEqual(r.json()["series"], SNAPSHOT["series"])
        self.assertNotIn("8777", r.text)
        self.assertIn("url", SNAPSHOT["apps"][0])  # the original is left alone

    def test_only_public_services_and_their_health_go_out(self):
        snap = {
            "time": 2.0, "interval": 5, "bucket_seconds": 300, "window_seconds": 86400, "secret_top": 1,
            "repair": {"enabled": True, "paused": False, "open": 0, "max_jobs": 2, "notes": "x"},
            "series": {"newsmap": [[0, 1, 0, 0, 5.5, 9.0, "extra"], "junk"], "streamwall": [[0, 1, 0, 0]],
                       "thread-tracker": [[0, 1, 0, 0]], "auth": [[0, 1, 0, 0]]},
            "apps": [
                {"id": "streamwall", "name": "StreamWall", "status": "up", "latency_ms": 7, "detail": "Responding",
                 "metrics": {"live": 7}, "data": {"slots": [{"title": "what is on the screen"}]}},
                {"id": "nova", "name": "Nova", "status": "up", "latency_ms": 3, "detail": "Healthy",
                 "metrics": {"calls_today": 41, "tokens_today": 123456, "uptime_seconds": 99}},
                {"id": "newsmap", "name": "NewsMap", "status": "degraded", "latency_ms": 7,
                 "detail": r"feed failed reading C:\Users\someone\NewsMap\data",
                 "metrics": {"events_24h": 5}, "data": {"triage": "claude", "categories": [{"label": "x"}]},
                 "repair": {"fault": "unhealthy", "streak": 3, "hold": "watching, 3 of 6 checks",
                            "job": {"id": "r-1", "status": "working", "thread": "t", "service": "newsmap"}}},
                {"id": "flights", "name": "Flights", "status": "weird", "detail": "HTTP 503",
                 "metrics": {"http": 503}, "data": {"anything": 1}},
                {"id": "thread-tracker", "name": "Thread Tracker", "status": "up", "metrics": {"http": 200}},
                {"id": "partychat", "name": "Party chat", "status": "up"},
                {"id": "auth", "name": "Sphere auth", "status": "up"},
                {"id": "vpn", "name": "VPN", "status": "up"},
                {"id": "doujinvault", "name": "DoujinVault", "status": "up"},
                {"id": "orbi", "name": "Orbi", "status": "up"},
                {"id": "hytale", "name": "Hytale", "status": "down"},
            ],
        }
        out = statuspage.clean(snap)
        text = json.dumps(out)
        for private in ("secret", "what is on the screen", "someone", "extra", "notes", "anything", "streak",
                        "tokens_today", "calls_today", "123456", "uptime_seconds", "repair", "r-1", "triage",
                        "Thread Tracker", "Sphere auth", "VPN", "DoujinVault", "Hytale", "StreamWall"):
            self.assertNotIn(private, text)
        self.assertEqual([a["id"] for a in out["apps"]], ["nova", "newsmap", "flights", "partychat", "auth", "orbi"])
        nova, news, flights = out["apps"][:3]
        self.assertEqual(nova, {"id": "nova", "name": "Nova", "status": "up", "latency_ms": 3, "detail": "Healthy",
                                "icon": "status/icons/nova.png", "metrics": {}})
        self.assertEqual(out["apps"][4]["name"], "Sign-in")      # the site's own name, not the registry's
        self.assertEqual(news["metrics"], {"events_24h": 5})
        self.assertEqual(news["detail"], statuspage.PROBLEM)
        self.assertEqual((flights["status"], flights["detail"], flights["metrics"]), ("unknown", "HTTP 503", {"http": 503}))
        self.assertEqual(out["series"], {"newsmap": [[0, 1, 0, 0, 5.5, 9.0]], "auth": [[0, 1, 0, 0]]})
        self.assertEqual(out["groups"], [
            {"id": "home", "name": "spherein.space", "members": ["auth"]},
            {"id": "newsmap", "name": "NewsMap", "members": ["newsmap"]},
            {"id": "nova", "name": "Nova", "members": ["nova"]},
            {"id": "flights", "name": "Flights", "members": ["flights"]},
            {"id": "games", "name": "Games", "members": ["orbi", "partychat"]}])
        self.assertEqual(set(out), set(statuspage.TOP_KEYS) | {"apps", "groups", "series"})
        self.assertEqual({k: out[k] for k in statuspage.TOP_KEYS}, {k: snap[k] for k in statuspage.TOP_KEYS})

    def test_a_service_in_no_group_gets_its_own_row(self):
        snap = {"apps": [{"id": "vpn", "name": "VPN", "status": "down"}, {"id": "west", "name": "West", "status": "up"}]}
        out = statuspage.clean(snap, frozenset({"vpn", "west"}))
        self.assertEqual(out["groups"], [{"id": "media", "name": "Media", "members": ["west"]},
                                         {"id": "vpn", "name": "VPN", "members": ["vpn"]}])

    def test_config_can_mark_a_service_public_or_private(self):
        ids = statuspage.public_ids({"services": [{"id": "vpn", "public": True}, {"id": "music", "public": False},
                                                  {"id": "west", "public": "yes"}, "junk"]})
        self.assertIn("vpn", ids)
        self.assertNotIn("music", ids)
        self.assertIn("west", ids)          # only a real true/false changes anything
        self.assertEqual(statuspage.public_ids({}), statuspage.PUBLIC)

    def test_headers_keep_files_fresh_and_out_of_search(self):
        for path in ("/", "/dashboard.js", "/api/dashboard"):
            r = self.public.get(path)
            self.assertIn("no-", r.headers["cache-control"], path)
            self.assertNotIn("max-age", r.headers["cache-control"], path)
            self.assertEqual(r.headers["cdn-cache-control"], "no-store", path)
            self.assertIn("noindex", r.headers["x-robots-tag"], path)
            self.assertIn("max-age=", r.headers["strict-transport-security"], path)

    def test_nothing_else_reaches_the_app(self):
        for path in ("/api/status", "/mcp", "/index.html", "/research", "/api/weblogin"):
            self.assertEqual(self.public.get(path).status_code, 404, path)
        self.assertEqual(self.public.post("/api/dashboard").status_code, 405)
        with self.assertRaises(WebSocketDisconnect):
            with self.public.websocket_connect("/ws") as ws:
                ws.receive_text()

    def test_wrong_host_is_refused(self):
        other = TestClient(Scoped(self.status.wrap(FastAPI()), PORT), base_url="https://evil.example")
        self.assertEqual(other.get("/").status_code, 421)

    def test_other_ports_are_untouched(self):
        self.assertEqual(self.local.get("/api/status").json(), {"private": True})
        self.assertIn("url", self.local.get("/api/dashboard").json()["apps"][0])

    def test_her_own_ports_serve_the_public_page_at_status(self):
        r = self.local.get("/status")
        self.assertEqual(r.status_code, 200)
        self.assertIn("status/status.js?v=", r.text)
        self.assertIn("frame-ancestors http://127.0.0.1:*", r.headers["content-security-policy"])
        self.assertEqual(self.local.get("/status/status.css").status_code, 200)
        api = self.local.get("/status/api")
        self.assertNotIn("8777", api.text)               # the cleaned snapshot, not hers
        self.assertIn("groups", api.json())
        self.assertIn("url", self.local.get("/api/dashboard").json()["apps"][0])
        self.assertEqual(self.public.get("/status/api").status_code, 200)
        self.assertIn("frame-ancestors 'none'", self.public.get("/").headers["content-security-policy"])

    def test_resources_are_group_totals_of_public_services_only(self):
        history = {"time": 1000, "step": 300, "cpus": 16, "series": {
            "west": [[600, 0.5, 2.0, 30.0, 10.0], [900, 0.25, 1.0, 31.0, 10.0]],
            "manga": [[600, 1.5, 3.0, 20.0, 8.0], ["junk"], [900, None, 0, 0, 0]],
            "vpn": [[600, 9.0, 9.0, 120.0, 30.0]], "tunnel": [[600, 1.0, 1.0, 80.0, 30.0]],
            "_pc": [[600, 20.5, 30.0, 28000.4, 65116.0]]}}
        out = statuspage.clean_resources(history)
        self.assertEqual(out["groups"], [{"id": "media", "name": "Media", "rows": [[600, 2.0, 50.0], [900, 0.25, 31.0]]}])
        self.assertEqual(out["pc"], {"rows": [[600, 20.5, 28000]], "total_mb": 65116})
        for private in ("vpn", "tunnel", "manga", "west", "cpus"):
            self.assertNotIn(private, json.dumps(out))
        self.assertEqual(statuspage.clean_resources(None)["groups"], [])

    def test_resources_route_fetches_once_and_survives_a_dead_sampler(self):
        calls = []
        def fetch():
            calls.append(1)
            if len(calls) > 1:
                raise OSError("sampler down")
            return {"time": 1, "step": 300, "series": {"nova": [[0, 1.0, 1.0, 140.0, 100.0]]}}
        self.status._fetch_resources = fetch
        r = self.public.get("/status/api/resources")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["groups"][0]["rows"], [[0, 1.0, 140.0]])
        self.assertEqual(self.local.get("/status/api/resources").status_code, 200)
        self.assertEqual(len(calls), 1)                  # kept for RESOURCES_TTL
        self.status._resources[0] -= statuspage.RESOURCES_TTL
        self.assertEqual(self.public.get("/status/api/resources").status_code, 503)

    def test_off_without_a_hostname(self):
        off = statuspage.StatusPort({"status_port": PORT}, snapshot)
        self.assertFalse(off.enabled)
        self.assertIsNone(off.bind())
        self.assertFalse(off.remote({"server": ("127.0.0.1", PORT)}))


class ServiceHeadersTest(unittest.TestCase):
    """A service from config.json can send headers with its health check, for an app that
    answers by host name (the sphere-auth gateway's /healthz is 404 without its Host)."""

    def test_config_headers_reach_the_health_check(self):
        monitor = Monitor({"game_link": "", "discord_env": "no-such-file.env", "services": [
            {"id": "auth", "url": "http://127.0.0.1:8700", "health_path": "/healthz",
             "headers": {"Host": "auth.example.com", "Bad Name": "x", "X-Split": "a\r\nInjected: 1"}},
            {"id": "plain", "url": "http://127.0.0.1:8701", "health_path": "/healthz", "headers": "junk"}]})
        services = {s["id"]: s for s in monitor.services()}
        self.assertEqual(services["auth"]["headers"], {"Host": "auth.example.com"})
        self.assertEqual(services["plain"]["headers"], {})
        seen = []

        def respond(request):
            seen.append(request.headers["host"])
            ok = request.headers["host"] == "auth.example.com"
            return httpx.Response(200, json={"ok": True}) if ok else httpx.Response(404)

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                return [await monitor.check(client, services[i]) for i in ("auth", "plain")]

        auth, plain = asyncio.run(run())
        self.assertEqual(seen, ["auth.example.com", "127.0.0.1:8701"])
        self.assertEqual((auth["status"], plain["status"], plain["detail"]), ("up", "degraded", "HTTP 404"))
        self.assertNotIn("headers", auth)   # results (and so the public page) never carry them


if __name__ == "__main__":
    unittest.main()
