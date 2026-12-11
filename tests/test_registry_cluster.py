import json
import os
import tempfile
import unittest

from app import registry


class ClusterSites(unittest.TestCase):
    """A site whose upstream is a k3s Service is checked through the gateway and never repaired locally."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"sites": [
                {"host": "manga.spherein.space", "upstream": "http://manga.sphere.svc.cluster.local:8799",
                 "health": "/healthz", "task": "SphereManga"},
                {"host": "west.spherein.space", "upstream": "http://localhost:8870", "health": "/healthz",
                 "task": "SphereWest"},
            ]}, f)

    def tearDown(self):
        os.unlink(self.path)

    def test_cluster_site_goes_through_gateway(self):
        cfg = {"sphere_config": self.path, "services": [
            {"id": "manga", "url": "http://127.0.0.1:8799", "port": 8799, "repair": True, "task": "SphereManga"}]}
        manga, west = registry.merged(cfg)
        self.assertEqual(manga["url"], "http://127.0.0.1:8700")
        self.assertEqual(manga["headers"], {"Host": "manga.spherein.space"})
        self.assertIs(manga["repair"], False)
        self.assertNotIn("port", manga)
        self.assertNotIn("task", manga)
        self.assertEqual(manga["health_path"], "/healthz")
        self.assertEqual(west["url"], "http://127.0.0.1:8870")
        self.assertEqual(west["port"], 8870)
        self.assertNotIn("repair", west)


class ClusterSiteMonitor(unittest.IsolatedAsyncioTestCase):
    """The App Monitor sends the site's Host to the gateway and keeps repairs off, whatever config.json says."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"sites": [{"host": "manga.spherein.space", "health": "/healthz", "task": "SphereManga",
                                  "upstream": "http://manga.sphere.svc.cluster.local:8799"}]}, f)

    def tearDown(self):
        os.unlink(self.path)

    async def test_check_goes_to_gateway_with_host(self):
        import httpx
        from app.dashboard import Monitor
        monitor = Monitor({"game_link": "", "discord_env": "no-such-file.env", "sphere_config": self.path,
                           "services": [{"id": "manga", "url": "http://127.0.0.1:8799", "port": 8799,
                                         "process": ["server.py"], "repair_on": ["down"]}]})
        manga = {s["id"]: s for s in monitor.services()}["manga"]
        self.assertEqual((manga["url"], manga["repair"]), ("http://127.0.0.1:8700", False))
        self.assertNotIn("port", manga)
        self.assertNotIn("task", manga)
        seen = []

        def respond(request):
            seen.append((str(request.url), request.headers.get("host")))
            return httpx.Response(200, json={"ok": True})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            result = await monitor.check(client, manga)
        self.assertEqual(result["status"], "up")
        self.assertEqual(seen, [("http://127.0.0.1:8700/healthz", "manga.spherein.space")])


if __name__ == "__main__":
    unittest.main()
