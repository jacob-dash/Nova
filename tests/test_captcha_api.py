"""The captcha desk's part of api.spherein.space (board card "API: captcha desk"): the gateway calls
the desk as the owner with amr ["api"] (["api", "write"] for a write). It may read the queue counts
and the per-site figures, and skip one open check; nothing else (no done, later, retry, cancel, live
view, page), and never a check's page address, job or what it was doing. An "api" assertion never
counts as a security-key session, whatever captcha_require_amr says.

Real Ed25519 assertions from a throwaway key, the desk's own app, rows put straight into its queue
file (no browser)."""
import os
import tempfile
import time
import unittest
from pathlib import Path

from app import captcha, sphere_auth
from app.sphere_kit import now_ms
from tests.test_captcha_privacy import OWNER, STRANGER, Keys

HOST = "captcha.example.test"
SECRET = "SECRETJOB"


class ApiDesk(captcha.Desk):
    @property
    def origin(self):
        return f"http://{self.hostname}"


class CaptchaApi(unittest.TestCase):
    config = {}

    def setUp(self):
        from starlette.testclient import TestClient
        self.tmp = tempfile.TemporaryDirectory()
        self.keys = Keys(self.tmp.name)
        self.kept_env = os.environ.get("SPHERE_AUTH_PUBLIC_KEY_FILE")
        os.environ["SPHERE_AUTH_PUBLIC_KEY_FILE"] = str(self.keys.path)
        sphere_auth._cache.clear()
        self.desk = ApiDesk({"captcha_hostname": HOST, "github_user_ids": [OWNER], **self.config},
                            Path(self.tmp.name) / "data")
        self.client = TestClient(captcha.build_app(self.desk), base_url=f"http://{HOST}")
        self.open_id = self.add("shop.test", "waiting", minutes_ago=5)
        self.add("shop.test", "waiting", minutes_ago=2)
        self.add("other.test", "checking", minutes_ago=1)
        self.add("shop.test", "solved", minutes_ago=0, took_minutes=0)
        self.done_id = self.add("shop.test", "expired", minutes_ago=40)

    def tearDown(self):
        self.client.close()
        if self.desk._db is not None:
            self.desk._db.close()
        if self.kept_env is None:
            os.environ.pop("SPHERE_AUTH_PUBLIC_KEY_FILE", None)
        else:
            os.environ["SPHERE_AUTH_PUBLIC_KEY_FILE"] = self.kept_env
        sphere_auth._cache.clear()
        self.tmp.cleanup()

    def add(self, site, state, minutes_ago=1, took_minutes=0):
        at = now_ms() - minutes_ago * 60000
        cur = self.desk._run("INSERT INTO items(site, job, doing, url, kind, state, added_ms, updated_ms) "
                             "VALUES (?, ?, ?, ?, 'Cloudflare Turnstile', ?, ?, ?)",
                             (site, f"{SECRET} job", f"{SECRET} doing", f"https://{site}/{SECRET}?token=x",
                              state, at, at + took_minutes * 60000))
        return cur.lastrowid

    def api(self, write=False, **kw):
        return self.keys.mint(HOST, amr=("api", "write") if write else ("api",), **kw)

    def get(self, path, token):
        return self.client.get(path, headers={"X-Sphere-Auth": token})

    def post(self, path, token, **headers):
        return self.client.post(path, headers={"X-Sphere-Auth": token, **headers}, content=b"{}")

    # ------------------------------------------------------------ reads ----
    def test_api_reads_the_queue_counts_without_page_details(self):
        r = self.get("/api/items", self.api())
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(set(body), {"time", "open"})
        self.assertEqual(len(body["open"]), 3)
        for item in body["open"]:
            self.assertEqual(set(item), {"id", "site", "kind", "state", "added_at", "expires_at"})
        self.assertEqual(body["open"][0]["id"], self.open_id, "oldest first")
        self.assertNotIn(SECRET, r.text)
        self.assertNotIn("https://", r.text)
        self.assertNotIn("recent", body, "finished items are not listed to the API")

    def test_the_owner_page_still_gets_the_full_listing(self):
        r = self.get("/api/items", self.keys.mint(HOST))
        self.assertEqual(r.status_code, 200)
        self.assertIn("recent", r.json())
        self.assertIn(SECRET, r.text)

    def test_api_reads_the_stats_with_today_and_median_seconds(self):
        r = self.get("/api/stats", self.api())
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["today"]["solved"], 1)
        self.assertGreaterEqual(body["today"]["checks"], 4)
        self.assertIn("since", body["today"])
        shop = next(s for s in body["sites"] if s["site"] == "shop.test")
        self.assertEqual(shop["solved"], 1)
        self.assertEqual(shop["median_seconds"], 0)
        self.assertNotIn(SECRET, r.text)

    # ------------------------------------------------------------ skip ----
    def test_a_write_assertion_skips_one_open_check(self):
        r = self.post(f"/api/items/{self.open_id}/skip", self.api(write=True))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"state": "cancelled", "skipped": True})
        row = self.desk.item(self.open_id)
        self.assertEqual(row["state"], "cancelled")
        self.assertIn("API", row["note"])
        # A check that has already ended is left as it is.
        again = self.post(f"/api/items/{self.done_id}/skip", self.api(write=True))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json(), {"state": "expired", "skipped": False})
        self.assertEqual(self.post("/api/items/99999/skip", self.api(write=True)).status_code, 404)

    def test_skip_needs_the_write_amr(self):
        r = self.post(f"/api/items/{self.open_id}/skip", self.api())
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.desk.item(self.open_id)["state"], "waiting")

    def test_the_api_reaches_nothing_else(self):
        w = self.api(write=True)
        for what in ("done", "cancel", "later", "retry"):
            r = self.post(f"/api/items/{self.open_id}/{what}", w)
            self.assertEqual(r.status_code, 401, what)
        for path in ("/", "/app.js", "/style.css", "/api/items/1", "/api/items/", "/api/stats/", "/login"):
            r = self.get(path, w)
            self.assertIn(r.status_code, (401, 303), path)
            if r.status_code == 303:
                self.assertNotEqual(r.headers.get("location"), "/", f"{path}: api must not count as signed in")
        self.assertEqual(self.desk.item(self.open_id)["state"], "waiting")
        from starlette.websockets import WebSocketDisconnect
        with self.assertRaises(WebSocketDisconnect) as refused:
            with self.client.websocket_connect(f"/api/items/{self.open_id}/live",
                                               headers={"X-Sphere-Auth": w, "Origin": self.desk.origin}) as ws:
                ws.receive_text()
        self.assertEqual(refused.exception.code, 4403)

    def test_api_assertions_are_checked_like_any_other(self):
        refused = {
            "someone else": self.keys.mint(HOST, sub=STRANGER, amr=("api",)),
            "another site": self.keys.mint("nova.example.test", amr=("api",)),
            "expired": self.api(age=300),
            "guest api": self.keys.mint(HOST, amr=("api", "guest")),
        }
        for why, token in refused.items():
            self.assertEqual(self.get("/api/items", token).status_code, 401, why)
        self.assertEqual(self.client.get("/api/items", headers={"X-Sphere-Auth": self.api(), "Host": "evil.test"}).status_code, 403)

    def test_a_skip_from_a_browser_page_still_needs_the_page_origin(self):
        # An owner session (hwk) posting skip from another origin is refused like any other write.
        r = self.post(f"/api/items/{self.open_id}/skip", self.keys.mint(HOST), Origin="https://evil.test")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.desk.item(self.open_id)["state"], "waiting")


class EmptyRequireAmr(CaptchaApi):
    """captcha_require_amr: [] lets any owner session in, but an api assertion still only gets the
    API routes."""
    config = {"captcha_require_amr": []}


class RequireAmrApi(CaptchaApi):
    """Even a config that names "api" in captcha_require_amr gives an api assertion nothing more."""
    config = {"captcha_require_amr": ["hwk", "api"]}


if __name__ == "__main__":
    unittest.main()
