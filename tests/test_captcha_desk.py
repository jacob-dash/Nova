"""Human-check desk additions (app/captcha.py): the live view finishing a cleared check by itself,
DMs gathered into one, "Later", per-site cooldown, per-site figures, the monitor's counts, running a
job again, frame pacing, and no solver anywhere. Real headless Chromium, pages made here, no network."""
import asyncio
import importlib
import json
import socket
import tempfile
import unittest
from pathlib import Path

from app import captcha
from app.sphere_kit import now_ms

PLAIN = "<title>Shop</title><h1>Welcome</h1><p>" + "Lots of ordinary text. " * 100 + "</p>"
HUMAN = "<title>Check</title><p>Please verify you are human to continue.</p>"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Base(unittest.IsolatedAsyncioTestCase):
    config = {}

    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)
        self.context = await self.browser.new_context(viewport={"width": 800, "height": 600})
        self.page = await self.context.new_page()
        self.tmp = tempfile.TemporaryDirectory()
        self.desk = captcha.Desk({"captcha_hostname": "captcha.example.test", "github_user_ids": [1], **self.config},
                                 self.tmp.name)

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()
        await asyncio.sleep(0.1)
        if self.desk._db is not None:
            self.desk._db.close()
        self.tmp.cleanup()

    def outbox(self):
        box = Path(self.tmp.name) / "discord" / "outbox"
        return [json.loads(f.read_text(encoding="utf-8"))["text"] for f in sorted(box.glob("msg-*.json"))]

    def add(self, site, state, minutes_ago=1, took_minutes=0):
        at = now_ms() - minutes_ago * 60000
        self.desk._run("INSERT INTO items(site, job, doing, url, kind, state, added_ms, updated_ms) "
                       "VALUES (?, 'j', 'd', ?, 'human check', ?, ?, ?)",
                       (site, f"https://{site}/", state, at, at + took_minutes * 60000))


class NoSolver(unittest.TestCase):
    def test_there_is_no_solver_and_its_config_is_ignored(self):
        with self.assertRaises(ImportError):
            importlib.import_module("app.captcha_solver")
        with tempfile.TemporaryDirectory() as tmp:
            desk = captcha.Desk({"captcha_solver": {"enabled": True, "provider": "2captcha"}}, tmp)
            self.assertFalse(hasattr(desk, "solver"))
        source = Path(captcha.__file__).read_text(encoding="utf-8").lower()
        self.assertNotIn("2captcha", source)

    def test_retry_url_drops_the_challenge_fields(self):
        self.assertEqual(captcha.retry_url("https://shop.test/p?id=4&__cf_chl_tk=abc&__cf_chl_rt_tk=x"),
                         "https://shop.test/p?id=4")
        self.assertEqual(captcha.retry_url("file:///etc/passwd"), "")
        self.assertEqual(captcha.retry_url(""), "")


class Messages(Base):
    async def pages(self, n):
        out = []
        for _ in range(n):
            page = await self.context.new_page()
            await page.set_content(HUMAN)
            out.append(page)
        return out

    async def test_checks_that_follow_quickly_go_in_one_message(self):
        a, b, c = await self.pages(3)
        first = self.desk.queue(a, captcha.Finding("human check"), "job a", "reading a")
        self.desk.queue(b, captcha.Finding("reCAPTCHA"), "job b", "reading b")
        self.desk.queue(c, captcha.Finding("hCaptcha"), "job c", "reading c")
        self.assertEqual(len(self.outbox()), 1)               # the first is told at once
        self.assertIn("job a", self.outbox()[0])
        self.desk.flush_dms()                                # within the minute: still gathering
        self.assertEqual(len(self.outbox()), 1)
        self.desk.flush_dms(force=True)
        self.assertIn("**2 more human checks waiting**", self.outbox()[1])
        self.assertIn("reCAPTCHA (job b)", self.outbox()[1])
        self.desk.cancel(first)                              # the owner ended this one himself
        await b.close()
        await c.close()                                      # these two ended without him
        await asyncio.sleep(0.2)
        self.desk.flush_dms()
        self.assertIn("**Human checks cleared**", self.outbox()[-1])
        self.assertEqual(self.outbox()[-1].count("cancelled"), 2)

    async def test_a_gathered_check_that_ended_first_is_not_told(self):
        a, b = await self.pages(2)
        self.desk.queue(a, captcha.Finding("human check"), "job a", "reading a")
        second = self.desk.queue(b, captcha.Finding("human check"), "job b", "reading b")
        self.desk.cancel(second)
        self.desk.flush_dms(force=True)
        self.assertEqual(len(self.outbox()), 1)

    async def test_no_cleared_message_when_the_owner_ended_them(self):
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d")
        await self.page.set_content(PLAIN)
        self.assertEqual((await self.desk.done(item))["state"], "solved")
        self.desk.flush_dms(force=True)
        self.assertEqual(len(self.outbox()), 1)


class Later(Base):
    async def test_later_puts_expiry_off_up_to_the_cap(self):
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d")
        self.desk._run("UPDATE items SET added_ms = added_ms - ? WHERE id=?", (captcha.EXPIRE_MS + 60000, item))
        self.assertIn("expires_at", self.desk.later(item))
        self.desk.sweep()
        self.assertEqual(self.desk.item(item)["state"], "waiting")   # put off: still waiting
        for _ in range(10):
            answer = self.desk.later(item)
        self.assertIn("cannot be put off", answer["error"])
        self.assertEqual(self.desk.item(item)["later_ms"], captcha.LATER_CAP_MS - captcha.EXPIRE_MS)
        self.desk._run("UPDATE items SET added_ms = added_ms - ? WHERE id=?", (captcha.LATER_CAP_MS, item))
        self.desk.sweep()
        self.assertEqual(self.desk.item(item)["state"], "expired")


class Cooldown(Base):
    config = {"captcha_cooldown": {"checks": 3, "minutes": 60}}

    async def test_a_busy_or_refusing_site_is_left_alone(self):
        self.desk.db()
        self.add("busy.test", "solved", 50)
        self.add("busy.test", "expired", 20)
        self.assertIsNone(self.desk.cooldown("https://busy.test/x"))
        self.add("busy.test", "solved", 5)
        cool = self.desk.cooldown("https://busy.test/x")
        self.assertFalse(cool["blocked"])
        self.assertIn("3 human checks", cool["reason"])
        self.assertAlmostEqual(cool["until_ms"], now_ms() + 10 * 60000, delta=5000)   # oldest of the 3 ages out
        self.add("old.test", "solved", 120)
        self.add("old.test", "solved", 90)
        self.add("old.test", "solved", 70)
        self.assertIsNone(self.desk.cooldown("https://old.test/"))
        self.add("refuses.test", "blocked", 10)
        self.assertTrue(self.desk.cooldown("https://refuses.test/a")["blocked"])
        self.assertIsNone(self.desk.cooldown("about:blank"))

    async def test_browser_control_refuses_to_open_a_cooling_site(self):
        bc = importlib.import_module("plugins.browser_control")
        captcha._desk, kept = self.desk, captcha._desk
        try:
            self.add("refuses.test", "blocked", 10)
            with self.assertRaises(ValueError) as said:
                bc._cooling("https://refuses.test/page")
            self.assertIn("refused the browser", str(said.exception))
            self.assertIn("Do not try it another way", str(said.exception))
            bc._cooling("https://fine.test/")   # nothing said about it: no error
        finally:
            captcha._desk = kept


class CooldownOff(Base):
    config = {"captcha_cooldown": {"checks": 0}}

    async def test_checks_zero_turns_it_off(self):
        self.desk.db()
        for _ in range(5):
            self.add("busy.test", "blocked", 1)
        self.assertIsNone(self.desk.cooldown("https://busy.test/"))


class Figures(Base):
    async def test_per_site_figures_and_monitor_counts(self):
        self.desk.db()
        self.add("a.test", "solved", 30, took_minutes=2)
        self.add("a.test", "solved", 20, took_minutes=6)
        self.add("a.test", "solved", 10, took_minutes=4)
        self.add("a.test", "expired", 5)
        self.add("b.test", "blocked", 5)
        self.add("old.test", "solved", 60 * 24 * 40)   # past the 30 days
        sites = {s["site"]: s for s in self.desk.stats()["sites"]}
        self.assertEqual(set(sites), {"a.test", "b.test"})
        a = sites["a.test"]
        self.assertEqual((a["checks"], a["solved"], a["gave_up"], a["blocked"]), (4, 3, 1, 0))
        self.assertEqual(a["median_minutes"], 4.0)
        self.assertEqual(sites["b.test"]["blocked"], 1)
        await self.page.set_content(HUMAN)
        self.desk.queue(self.page, captcha.Finding("human check"), "j", "d")
        summary = self.desk.summary()
        self.assertEqual((summary["waiting"], summary["oldest_minutes"]), (1, 0))
        self.assertEqual((summary["checks_24h"], summary["blocked_24h"]), (5, 1))

    async def test_monitor_reads_the_counts_in_process(self):
        from app import dashboard
        captcha._desk, kept = self.desk, captcha._desk
        try:
            self.desk.db()
            self.assertEqual(dashboard.own_health()["captcha"]["waiting"], 0)
        finally:
            captcha._desk = kept


class Retry(Base):
    async def test_a_job_that_ended_runs_again_once(self):
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d",
                               retry="https://shop.test/fares?__cf_chl_tk=zz")
        self.assertIn("cannot be run again", (await self.desk.retry(item))["error"])   # still open
        self.desk.cancel(item)
        self.assertIn("cannot be run again", (await self.desk.retry(item))["error"])   # nobody to run it
        seen = []

        async def again(row):
            seen.append(json.loads(row["retry"])["url"])
            return {"state": "open", "tab": "3", "item": None}

        self.desk.retry_with = again
        self.assertTrue(captcha._view(self.desk.item(item), self.desk)["can_retry"])
        self.assertEqual((await self.desk.retry(item))["tab"], "3")
        self.assertEqual(seen, ["https://shop.test/fares"])
        self.assertIn("cannot be run again", (await self.desk.retry(item))["error"])   # once only
        self.assertFalse(captcha._view(self.desk.item(item), self.desk)["can_retry"])

    async def test_never_for_a_site_that_refused_the_browser(self):
        async def again(row):
            raise AssertionError("must not run")

        self.desk.retry_with = again
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d", retry="https://shop.test/")
        self.desk.cancel(item)
        self.add("shop.test", "blocked", 1)
        self.assertIn("refused the browser", (await self.desk.retry(item))["error"])

    async def test_browser_control_refuses_an_address_it_cannot_open(self):
        bc = importlib.import_module("plugins.browser_control")
        with self.assertRaises(ValueError):
            await bc._retry({"id": 1, "retry": json.dumps({"url": "file:///c:/x"}), "site": "x", "doing": "d"})


class Pacing(unittest.TestCase):
    def test_slow_link_steps_down_and_a_quick_one_back_up(self):
        pacer = captcha.Pacer()
        self.assertEqual(pacer.params()["quality"], captcha.LEVELS[0][0])
        moved = None
        for _ in range(4):
            pacer.sent()
            pacer.sent_at -= 1.0    # a second from sent to shown
            moved = pacer.acked()
        self.assertEqual(moved, 1)
        self.assertEqual(pacer.params()["quality"], captcha.LEVELS[1][0])
        pacer.changed -= 11
        for _ in range(4):
            pacer.sent()
            moved = pacer.acked()   # at once
        self.assertEqual(moved, 0)
        self.assertIsNone(pacer.acked())   # an ack with nothing outstanding counts for nothing


class AutoFinish(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        import uvicorn
        self.port = free_port()
        self.host = f"127.0.0.1:{self.port}"
        self.desk = captcha.Desk({"captcha_hostname": self.host, "github_user_ids": [1]}, self.tmp.name)
        app = captcha.build_app(self.desk, verify=lambda headers: True)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.serving = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.kept = captcha.AUTO_SECONDS
        captcha.AUTO_SECONDS = 0.3

    async def asyncTearDown(self):
        captcha.AUTO_SECONDS = self.kept
        self.server.should_exit = True
        await self.serving
        await super().asyncTearDown()

    async def test_the_live_view_finishes_a_cleared_check(self):
        import websockets
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d")
        url = f"ws://127.0.0.1:{self.port}/api/items/{item}/live"
        async with websockets.connect(url, origin=f"https://{self.host}", max_size=None) as ws:
            json.loads(await asyncio.wait_for(ws.recv(), 10))
            await ws.send(json.dumps({"t": "ack"}))
            await asyncio.sleep(1.2)
            self.assertEqual(self.desk.item(item)["state"], "waiting")   # still a check: nothing happens
            await self.page.set_content(PLAIN)
            with self.assertRaises(websockets.exceptions.ConnectionClosed) as closed:
                while True:
                    await asyncio.wait_for(ws.recv(), 15)
            self.assertEqual(closed.exception.rcvd.code, 4410)
        row = self.desk.item(item)
        self.assertEqual((row["state"], row["tries"]), ("solved", 0))
        self.assertIn("seen clear in the live view", row["note"])
        self.assertEqual(await self.desk.wait(item), "solved")

    async def test_nobody_watching_means_no_automatic_look(self):
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d")
        await self.page.set_content(PLAIN)
        await asyncio.sleep(1.5)
        self.assertEqual(self.desk.item(item)["state"], "waiting")
        self.desk.cancel(item)


if __name__ == "__main__":
    unittest.main()
