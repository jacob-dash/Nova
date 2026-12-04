"""Offline checks for !mstenant (app/lookups/mstenant.py)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.lookups import mstenant

GUID = "72f988bf-86f1-41af-91ab-2d7cd011db47"
OPENID = {"issuer": f"https://login.microsoftonline.com/{GUID}/v2.0",
          "token_endpoint": f"https://login.microsoftonline.com/{GUID}/oauth2/v2.0/token",
          "tenant_region_scope": "WW", "cloud_instance_name": "microsoftonline.com"}
REALM = {"NameSpaceType": "Federated", "FederationBrandName": "Contoso",
         "AuthURL": "https://sts.contoso.com/adfs/ls/?username=nobody%40contoso.com&wa=wsignin1.0"}
MISSING = {"error": "invalid_tenant",
           "error_description": "AADSTS90002: Tenant 'nosuch.example' not found.", "error_codes": [90002]}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


def answers(openid, realm):
    async def fake(url, params=None):
        return realm if params else openid
    return fake


class MsTenantTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(mstenant, "fetch", AsyncMock()) as called:
            for text in ("", "not_a_domain", "1.2.3.4", "a.com b.com", "localhost"):
                self.assertIn("!mstenant", asyncio.run(mstenant.report(text)))
            called.assert_not_called()

    def test_accepts_url_and_email(self):
        self.assertEqual(mstenant.normalize("https://Contoso.com/path"), "contoso.com")
        self.assertEqual(mstenant.normalize("someone@contoso.com"), "contoso.com")

    def test_tenant(self):
        with patch.object(mstenant, "fetch", answers((200, OPENID), (200, REALM))):
            text = asyncio.run(mstenant.report("contoso.com"))
        self.assertIn("contoso.com is a Microsoft 365 / Entra ID tenant.", text)
        self.assertIn(f"Tenant ID: {GUID}", text)
        self.assertIn("Region: WW", text)
        self.assertIn("Federated", text)
        self.assertIn("Federation sign-in host: sts.contoso.com", text)
        self.assertNotIn("nobody", text)
        self.assertTrue(text.splitlines()[-1].startswith("Source: "))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_not_a_tenant(self):
        realm = {"NameSpaceType": "Unknown", "Login": "nobody@nosuch.example"}
        with patch.object(mstenant, "fetch", answers((400, MISSING), (200, realm))):
            text = asyncio.run(mstenant.report("nosuch.example"))
        self.assertIn("is not a Microsoft 365 / Entra ID tenant", text)
        self.assertNotIn("Tenant ID", text)
        self.assertIn("Unknown", text)

    def test_realm_failure_still_reports_tenant(self):
        async def fake(url, params=None):
            if params:
                raise TimeoutError()
            return 200, OPENID
        with patch.object(mstenant, "fetch", fake):
            text = asyncio.run(mstenant.report("contoso.com"))
        self.assertIn(f"Tenant ID: {GUID}", text)
        self.assertIn("Sign-in type: not checked", text)

    def test_service_failure_is_one_line(self):
        with patch.object(mstenant, "fetch", AsyncMock(side_effect=OSError("connection reset"))):
            text = asyncio.run(mstenant.report("contoso.com"))
        self.assertEqual(text, "The Microsoft tenant lookup failed: connection reset. Try again in a moment.")

    def test_unexpected_status_is_one_line(self):
        with patch.object(mstenant, "fetch", answers((500, None), (200, REALM))):
            text = asyncio.run(mstenant.report("contoso.com"))
        self.assertEqual(text, "Microsoft's tenant discovery answered HTTP 500.")


if __name__ == "__main__":
    unittest.main()
