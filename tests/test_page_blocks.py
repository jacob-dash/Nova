"""Reading public pages that sit behind bot checks (incident 2026-12-15: a fandom wiki answered 403
to scrape_page, and a reddit thread showed "blocked by network security" in the headless browser).

- A Cloudflare JS-check page (403 "Just a moment...") is handed to the browser, which runs the
  check like any browser would, instead of being reported as an error.
- The headless browser does not intercept requests (Playwright routing trips reddit's check); the
  public-only proxy is what keeps it off this PC and the network.
- A page that passed Cloudflare's check in place keeps window._cf_chl_opt: that alone is not a
  check. A "you've been blocked" page is a block, reported as such.

Nothing is fetched: fakes for the network and the browser, and a real headless Chromium only on
pages made here."""
import unittest
from unittest.mock import AsyncMock, patch

from app import captcha, scrape, site_reader, web

CF_CHECK = ('<!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title></head><body>'
            '<noscript>Enable JavaScript and cookies to continue</noscript>'
            '<script>window._cf_chl_opt={cZone:"kingdom.fandom.com"};</script>'
            '<script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1"></script></body></html>')
ARTICLE = ("<!DOCTYPE html><html><head><title>Ri Boku | Kingdom Wiki</title></head><body><main><h1>Ri Boku</h1><p>"
           + "Ri Boku is a general of Zhao and the Prime Minister. " * 40 + "</p></main></body></html>")
URL = "https://kingdom.fandom.com/wiki/Ri_Boku"


class ChallengeGoesToBrowser(unittest.IsolatedAsyncioTestCase):
    def test_recognised(self):
        self.assertTrue(web.browser_check(403, CF_CHECK.encode()))
        self.assertTrue(web.browser_check(503, CF_CHECK))
        self.assertFalse(web.browser_check(403, b"<title>Forbidden</title><p>No.</p>"))
        self.assertFalse(web.browser_check(200, CF_CHECK))
        self.assertFalse(web.browser_check(404, CF_CHECK))

    async def test_read_web_page(self):
        with patch.object(web, "_check_public", AsyncMock()), \
             patch.object(web, "_github", AsyncMock(return_value=None)), \
             patch.object(web, "_get", AsyncMock(return_value=(403, "text/html", CF_CHECK, URL))), \
             patch.object(site_reader, "render", AsyncMock(return_value=(ARTICLE, URL))) as render:
            out = await web._read(URL, 0)
        render.assert_awaited_once()
        self.assertIn("Prime Minister", out)

    async def test_scrape_page(self):
        browsed = {"html": ARTICLE, "final": URL, "shots": [], "scrapes": [], "results": []}
        with patch.object(web, "get_bytes", AsyncMock(return_value=(403, "text/html", CF_CHECK.encode(), "utf-8", URL))), \
             patch.object(site_reader, "browse", AsyncMock(return_value=browsed)) as browse:
            out = await scrape._fetch(URL, 30, 0, [], False, None, True, None, None)
        browse.assert_awaited_once()
        self.assertIn("Prime Minister", out["markdown"])

    async def test_crawl_page_text(self):
        with patch.object(web, "get_bytes", AsyncMock(return_value=(403, "text/html", CF_CHECK.encode(), "utf-8", URL))), \
             patch.object(site_reader, "render", AsyncMock(return_value=(ARTICLE, URL))):
            title, text, final, _, how = await site_reader.page_text(URL)
        self.assertIn("Prime Minister", text)
        self.assertIn("browser", how)

    async def test_plain_403_still_an_error(self):
        with patch.object(web, "get_bytes", AsyncMock(return_value=(403, "text/html", b"<p>Forbidden</p>", "utf-8", URL))), \
             patch.object(site_reader, "browse", AsyncMock()) as browse:
            with self.assertRaises(web.WebError):
                await scrape._fetch(URL, 30, 0, [], False, None, True, None, None)
        browse.assert_not_awaited()


# ------------------------------------------------- the browser it starts ----
class _Page:
    url = URL

    async def goto(self, url, **kw):
        self.url = url

    async def wait_for_load_state(self, *a, **kw):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return ARTICLE

    async def screenshot(self, **kw):
        return b"png"


class _Context:
    def __init__(self, record, options):
        self.record = record
        record["context"] = options

    def set_default_timeout(self, ms):
        pass

    async def route(self, *a, **kw):
        self.record["routed"] = True

    async def new_page(self):
        return _Page()


class _Browser:
    version = "159.0.8154.6"

    def __init__(self, record):
        self.record = record

    async def new_context(self, **options):
        return _Context(self.record, options)

    async def close(self):
        pass


class _Driver:
    def __init__(self, record):
        self.record = record
        self.devices = {}
        self.chromium = self

    async def start(self):
        return self

    async def launch(self, **options):
        self.record["launch"] = options
        return _Browser(self.record)

    async def stop(self):
        pass


class BrowserIsNotIntercepted(unittest.IsolatedAsyncioTestCase):
    async def browse(self, **kw):
        record = {}
        with patch("playwright.async_api.async_playwright", lambda: _Driver(record)), \
             patch.object(web, "_check_public", AsyncMock()), \
             patch.object(captcha, "inspect", AsyncMock(return_value=None)):
            await site_reader.browse(URL, 20, **kw)
        return record

    async def test_no_request_routing(self):
        record = await self.browse()
        self.assertNotIn("routed", record)
        self.assertIn("proxy", record["launch"])   # the public-only proxy is still the way out
        self.assertIn("--blink-settings=imagesEnabled=false", record["launch"]["args"])

    async def test_pictures_when_a_screenshot_is_wanted(self):
        record = await self.browse(shot={"full_page": False})
        self.assertNotIn("--blink-settings=imagesEnabled=false", record["launch"]["args"])

    async def test_browser_control_not_intercepted(self):
        from plugins import browser_control
        record = {}

        class Persistent(_Context):
            browser = None

        driver = _Driver(record)

        async def persistent(profile, **options):
            record["launch"] = options
            return Persistent(record, options)
        driver.launch_persistent_context = persistent
        with patch("playwright.async_api.async_playwright", lambda: driver), \
             patch.object(browser_control, "_context", None), patch.object(browser_control, "_driver", None):
            await browser_control.context({})
        self.assertNotIn("routed", record)
        self.assertIn("proxy", record["launch"])

    async def test_agent_matches_the_engine(self):
        agent = (await self.browse())["context"]["user_agent"]
        self.assertIn("Chrome/159.0.0.0", agent)
        self.assertNotIn("Headless", agent)


# ------------------------------------------------------------ detection ----
class Detection(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)
        self.page = await self.browser.new_page()

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()

    async def look(self, html):
        await self.page.set_content(html)
        return await captcha.inspect(self.page, settle=0)

    async def test_passed_check_leaves_cf_opt(self):
        self.assertIsNone(await self.look(ARTICLE.replace("<main>", "<script>window._cf_chl_opt={}</script><main>")))

    async def test_check_page_still_a_check(self):
        found = await self.look(CF_CHECK)
        self.assertEqual(found.kind, "Cloudflare challenge")

    async def test_network_security_block(self):
        found = await self.look("<title>Reddit - Dive into anything</title><p>You've been blocked by network "
                                "security.</p><p>If you think you've been blocked by mistake, file a ticket below "
                                "and we'll look into it.</p>")
        self.assertTrue(found and found.blocked)


if __name__ == "__main__":
    unittest.main()
