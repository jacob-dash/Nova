"""Run with python -m unittest tests.test_cloudflare_sites."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from plugins import cloudflare_sites as cf

CTX = SimpleNamespace(cfg={"cloudflare_zone_id": "zone1", "cloudflare_domain": "example.com"})
HSTS_OFF = {"strict_transport_security": {"enabled": False, "max_age": 0, "include_subdomains": False,
                                          "preload": False, "nosniff": True}}


class ZoneSettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []
        self.values = {"always_use_https": "off", "min_tls_version": "1.0", "security_header": HSTS_OFF}
        self.error = None
        env = patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret-token"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CLOUDFLARE_ZONE_ID", "CLOUDFLARE_DOMAIN", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_TUNNEL_ID"):
            os.environ.pop(name, None)

        async def call(client, method, path, **kw):
            self.calls.append((method, path, kw))
            if self.error:
                raise RuntimeError(self.error)
            if path.endswith("/settings"):
                return [{"id": k, "value": v} for k, v in self.values.items()]
            if path.endswith("/dns_records"):
                return [{"type": "CNAME", "name": "news.example.com", "content": "t.cfargotunnel.com", "proxied": True}]
            key = path.rsplit("/", 1)[1]
            if method == "PATCH":
                self.values[key] = kw["json"]["value"]
            return {"id": key, "value": self.values[key]}

        patcher = patch.object(cf.Cloudflare, "call", call)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_zone_tools_need_only_the_zone_and_token(self):
        result = await cf.list_zone_settings({}, CTX)
        self.assertIn("always_use_https: off", result)
        self.assertIn("hsts: off", result)
        self.assertIn("ssl: not reported", result)
        self.assertNotIn("secret-token", result)
        with patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": ""}):
            self.assertIn("missing cloudflare_key_file", await cf.list_zone_settings({}, CTX))
        self.assertIn("cloudflare_tunnel_id", await cf.list_subdomains({}, CTX))

    async def test_set_reports_before_and_after(self):
        result = await cf.set_zone_setting({"setting": "Always-Use-HTTPS", "value": "enabled"}, CTX)
        self.assertEqual(result, "always_use_https: off -> on.")
        self.assertEqual(self.calls[-1], ("PATCH", "/zones/zone1/settings/always_use_https", {"json": {"value": "on"}}))
        again = await cf.set_zone_setting({"setting": "always_use_https", "value": "on"}, CTX)
        self.assertIn("already on", again)
        self.assertEqual(self.calls[-1][0], "GET")
        self.assertIn("-> 1.2", await cf.set_zone_setting({"setting": "min_tls_version", "value": "TLS 1.2"}, CTX))

    async def test_unknown_settings_and_values_are_refused_without_a_call(self):
        for args in ({"setting": "development_mode", "value": "on"}, {"setting": "ssl", "value": "maybe"},
                     {"setting": "min_tls_version", "value": "1.4"}, {}):
            with self.subTest(args=args):
                self.assertIn("Could not change", await cf.set_zone_setting(args, CTX))
        self.assertEqual(self.calls, [])

    async def test_hsts_keeps_other_fields_and_never_preloads(self):
        result = await cf.set_zone_setting({"setting": "hsts", "value": "on", "max_age_days": 60}, CTX)
        sent = self.calls[-1][2]["json"]["value"]["strict_transport_security"]
        self.assertEqual(sent, {"enabled": True, "max_age": 60 * 86400, "include_subdomains": False,
                                "preload": False, "nosniff": True})
        self.assertIn("off -> on (max-age 60 days, subdomains not included, preload off)", result)
        self.assertIn("between 1 and 365", await cf.set_zone_setting(
            {"setting": "hsts", "value": "on", "max_age_days": 4000}, CTX))
        await cf.set_zone_setting({"setting": "hsts", "value": "off"}, CTX)
        self.assertEqual(self.calls[-1][2]["json"]["value"]["strict_transport_security"]["max_age"], 0)

    def test_risky_changes_always_ask(self):
        risky = [("hsts", "on"), ("ssl", "flexible"), ("always_use_https", "off"),
                 ("min_tls_version", "1.0"), ("min_tls_version", "1.3")]
        fine = [("always_use_https", "on"), ("min_tls_version", "1.2"), ("hsts", "off"),
                ("automatic_https_rewrites", "on")]
        for setting, value in risky:
            self.assertTrue(cf._setting_risk({"setting": setting, "value": value}, None), (setting, value))
        for setting, value in fine:
            self.assertIsNone(cf._setting_risk({"setting": setting, "value": value}, None), (setting, value))

    async def test_a_permission_refusal_names_the_permission(self):
        self.error = "Cloudflare refused PATCH /zones/zone1/settings/always_use_https: 9109: Unauthorized to access requested resource"
        result = await cf.set_zone_setting({"setting": "always_use_https", "value": "on"}, CTX)
        self.assertIn("Zone > Zone Settings > Edit", result)
        self.error = "Cloudflare refused GET /zones/zone1/settings: 1001: something else"
        self.assertNotIn("permission", await cf.list_zone_settings({}, CTX))

    async def test_dns_listing(self):
        result = await cf.list_dns_records({"name": "news"}, CTX)
        self.assertEqual(self.calls[-1][2]["params"], {"per_page": 100, "name": "news.example.com"})
        self.assertIn("CNAME news.example.com -> t.cfargotunnel.com (proxied)", result)


class TunnelConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_saving_rules_keeps_the_rest_of_the_config(self):
        sent = []
        live = {"config": {"ingress": [{"hostname": "a.example.com", "service": "http://localhost:1"},
                                       cf.CATCH_ALL],
                           "warp-routing": {"enabled": False}, "originRequest": {"connectTimeout": 10}}}

        async def call(client, method, path, **kw):
            if method == "PUT":
                sent.append(kw["json"])
            return live

        settings = {"cloudflare_account_id": "acc", "cloudflare_tunnel_id": "tun"}
        with patch.object(cf.Cloudflare, "call", call):
            async with cf.Cloudflare(settings, "token") as client:
                rules = await client.ingress()
                await client.save_ingress([*rules, {"hostname": "b.example.com", "service": "http://localhost:2"}])
            async with cf.Cloudflare(settings, "token") as client:   # saved without reading first
                await client.save_ingress([])
        for config in (sent[0]["config"], sent[1]["config"]):
            self.assertEqual(config["warp-routing"], {"enabled": False})
            self.assertEqual(config["originRequest"], {"connectTimeout": 10})
            self.assertEqual(config["ingress"][-1], cf.CATCH_ALL)
        self.assertEqual([r.get("hostname") for r in sent[0]["config"]["ingress"]],
                         ["a.example.com", "b.example.com", None])


if __name__ == "__main__":
    unittest.main()
