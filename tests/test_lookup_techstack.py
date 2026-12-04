"""Offline checks for !techstack (app/lookups/techstack.py)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import web
from app.lookups import techstack

HTML = """<html><head><title>Shop &amp; Blog</title>
<meta name="generator" content="WordPress 6.6.2">
<link rel="stylesheet" href="/wp-content/themes/x/style.css">
<script src="/wp-includes/js/jquery/jquery-3.7.1.min.js"></script>
<script async src="https://www.googletagmanager.com/gtag/js?id=G-ABC123XYZ"></script>
<script>(function(w,d,s,l,i){})(window,document,'script','dataLayer','GTM-WXYZ12');</script>
</head><body></body></html>"""
CERT = {"cert": {"subject": ((("commonName", "shop.example"),),),
                 "issuer": ((("organizationName", "Let's Encrypt"),), (("commonName", "R11"),)),
                 "notBefore": "Nov  1 00:00:00 2026 GMT", "notAfter": "Jan 30 00:00:00 2099 GMT",
                 "subjectAltName": tuple(("DNS", f"n{i}.shop.example") for i in range(8))},
        "version": "TLSv1.3", "cipher": "TLS_AES_256_GCM_SHA384"}


def page(url, status=200, body="", headers=None, cookies=(), hops=0):
    return {"url": url, "status": status, "body": body, "headers": httpx.Headers(headers or {}),
            "cookies": list(cookies), "hops": hops}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


def site(pages):
    async def fake(url, limit=techstack.PAGE_BYTES):
        answer = pages.get(url)
        if answer is None:
            return page(url, 404)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    return fake


class TechstackTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(techstack.normalize("Example.COM"), ("https://example.com/", "example.com"))
        self.assertEqual(techstack.normalize("http://example.com/some/path?x=1"), ("https://example.com/", "example.com"))
        self.assertEqual(techstack.normalize("8.8.8.8"), ("https://8.8.8.8/", "8.8.8.8"))

    def test_refuses_bad_input_without_network(self):
        with patch.object(techstack, "fetch", AsyncMock()) as fetch, \
                patch.object(techstack, "certificate", AsyncMock()) as cert:
            for text in ("", "a.com b.com", "ftp://example.com", "not_a_domain", "https://user:pw@example.com/"):
                self.assertIn("!techstack", asyncio.run(techstack.report(text)))
            for text in ("127.0.0.1", "http://192.168.1.1/", "10.1.2.3"):
                self.assertIn("not a public address", asyncio.run(techstack.report(text)))
            fetch.assert_not_called()
            cert.assert_not_called()

    def test_private_host_refused(self):
        async def private(url):
            raise web.WebError("intranet.example is on this PC or the local network, and this tool only reads the public internet.")
        with patch.object(techstack.web, "_check_public", private), \
                patch.object(techstack, "fetch", AsyncMock()) as fetch:
            text = asyncio.run(techstack.report("intranet.example"))
        self.assertIn("local network", text)
        fetch.assert_not_called()

    def test_report(self):
        headers = {"Server": "nginx", "Strict-Transport-Security": "max-age=1", "X-Frame-Options": "DENY",
                   "cf-ray": "abc-LAX", "X-Powered-By": "PHP/8.2.1", "Content-Type": "text/html"}
        cookies = ["sid=SECRETVALUE123; Path=/; Secure; HttpOnly; SameSite=lax", "pref=dark; Path=/"]
        robots = "User-agent: *\nDisallow: /wp-admin/\nDisallow: /cart  # shop\nDisallow:\nSitemap: https://shop.example/sitemap_index.xml\n"
        sitemap = "<urlset>" + "<url><loc>https://shop.example/p</loc></url>" * 7 + "</urlset>"
        pages = {"https://shop.example/": page("https://www.shop.example/", 200, HTML, headers, cookies, hops=1),
                 "https://www.shop.example/robots.txt": page("https://www.shop.example/robots.txt", 200, robots),
                 "https://www.shop.example/sitemap.xml": page("https://www.shop.example/sitemap.xml", 200, sitemap)}
        with patch.object(techstack.web, "_check_public", AsyncMock()), \
                patch.object(techstack, "fetch", site(pages)), \
                patch.object(techstack, "certificate", AsyncMock(return_value=CERT)):
            text = asyncio.run(techstack.report("shop.example"))
        self.assertIn("Final URL: https://www.shop.example/ (HTTP 200, 1 redirect)", text)
        self.assertIn("Title: Shop & Blog", text)
        self.assertIn("Subject: shop.example; issuer: Let's Encrypt / R11", text)
        self.assertIn("days left", text)
        self.assertIn("Names (8): n0.shop.example", text)
        self.assertIn("TLSv1.3 with TLS_AES_256_GCM_SHA384", text)
        self.assertIn("Security headers present: Strict-Transport-Security, X-Frame-Options", text)
        self.assertIn("missing: Content-Security-Policy, X-Content-Type-Options, Referrer-Policy, Permissions-Policy", text)
        self.assertIn("Server: nginx", text)
        self.assertIn("CDN / hosting hints: Cloudflare", text)
        self.assertIn("sid (Secure, HttpOnly, SameSite=Lax); pref (no flags)", text)
        self.assertNotIn("SECRETVALUE123", text)
        self.assertNotIn("dark", text)
        for hint in ("WordPress", "jQuery 3.7.1", "Google Analytics G-ABC123XYZ", "Google Tag Manager GTM-WXYZ12",
                     "PHP 8.2.1", "generator: WordPress 6.6.2"):
            self.assertIn(hint, text)
        self.assertIn("robots.txt Disallow (2): /wp-admin/, /cart", text)
        self.assertIn("robots.txt Sitemap: https://shop.example/sitemap_index.xml", text)
        self.assertIn("sitemap.xml: 7 URLs", text)
        self.assertTrue(text.splitlines()[-1].startswith("Source: "))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_bare_site_with_tls_failure(self):
        pages = {"https://bare.example/": page("https://bare.example/", 200, "<p>hi</p>")}
        with patch.object(techstack.web, "_check_public", AsyncMock()), \
                patch.object(techstack, "fetch", site(pages)), \
                patch.object(techstack, "certificate", AsyncMock(side_effect=TimeoutError())):
            text = asyncio.run(techstack.report("bare.example"))
        self.assertIn("TLS certificate: could not be read (timed out)", text)
        self.assertIn("Security headers present: none", text)
        self.assertIn("Technology hints: none recognised", text)
        self.assertIn("robots.txt: none found", text)
        self.assertIn("sitemap.xml: none found", text)

    def test_huge_robots_stays_under_limit(self):
        robots = "".join(f"Disallow: /private/area/number/{i}/with/a/long/path/\n" for i in range(500))
        pages = {"https://big.example/": page("https://big.example/", 200, HTML, {"Server": "x" * 300}),
                 "https://big.example/robots.txt": page("https://big.example/robots.txt", 200, robots)}
        with patch.object(techstack.web, "_check_public", AsyncMock()), \
                patch.object(techstack, "fetch", site(pages)), \
                patch.object(techstack, "certificate", AsyncMock(return_value=CERT)):
            text = asyncio.run(techstack.report("big.example"))
        self.assertLessEqual(len(text), 1900)
        self.assertIn("and 485 more", text)
        self.assertTrue(text.splitlines()[-1].startswith("Source: "))

    def test_failure_is_one_line(self):
        with patch.object(techstack.web, "_check_public", AsyncMock()), \
                patch.object(techstack, "fetch", AsyncMock(side_effect=OSError("connection refused"))), \
                patch.object(techstack, "certificate", AsyncMock(return_value=CERT)):
            text = asyncio.run(techstack.report("down.example"))
        self.assertEqual(text, "The site fingerprint failed: connection refused. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
