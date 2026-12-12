"""Local browser tests; no paid provider requests."""
import asyncio
from unittest.mock import AsyncMock, patch

from app import captcha, captcha_solver
from tests.test_captcha import Base, HUMAN, PLAIN


class AutomaticSolver(Base):
    async def prepare(self):
        await self.page.route('https://example.test/**', lambda route: route.fulfill(body=HUMAN))
        await self.page.goto('https://example.test/')
        with patch.dict('os.environ', {'TEST_CAPTCHA_KEY': 'test-key'}):
            self.desk.solver = captcha_solver.Solver({'enabled': True, 'api_key_env': 'TEST_CAPTCHA_KEY',
                                                      'allowed_hosts': ['example.test']})

    async def test_disallowed_host_never_sends(self):
        await self.prepare()
        self.desk.solver.hosts = {'elsewhere.test'}
        with patch.object(self.desk.solver, 'token', new_callable=AsyncMock) as token:
            item = self.desk.queue(self.page, captcha.Finding('reCAPTCHA'), 'test', 'read')
            self.assertIsNone(self.desk._live[item].solver_task)
            token.assert_not_awaited()

    async def test_widget_token_callback_and_recheck(self):
        await self.prepare()
        await self.page.set_content(HUMAN + '''<div class="g-recaptcha" data-sitekey="test-site"
            data-callback="passed"></div><textarea name="g-recaptcha-response"></textarea>
            <script>window.passed = token => { if (token === 'test-token')
            document.body.innerHTML = '<h1>Welcome</h1>' + 'ordinary content '.repeat(200); }</script>''')
        with patch.object(self.desk.solver, 'token', new_callable=AsyncMock, return_value='test-token') as token:
            item = self.desk.queue(self.page, captcha.Finding('reCAPTCHA'), 'test', 'read')
            self.assertEqual(await self.desk.wait(item, 15), 'solved')
            token.assert_awaited_once()

    async def test_failure_stays_manual_and_redacts_error(self):
        await self.prepare()
        with patch.object(self.desk.solver, 'attempt', new_callable=AsyncMock,
                          side_effect=ValueError('secret-key')):
            item = self.desk.queue(self.page, captcha.Finding('reCAPTCHA'), 'test', 'read')
            await self.desk._live[item].solver_task
            self.assertEqual(self.desk.item(item)['state'], 'waiting')
            self.assertNotIn('secret-key', self.desk.item(item)['note'])

    async def test_cancel_stops_pending_solver(self):
        await self.prepare()
        started = asyncio.Event()

        async def pending(*args):
            started.set()
            await asyncio.Future()

        with patch.object(self.desk.solver, 'attempt', side_effect=pending):
            item = self.desk.queue(self.page, captcha.Finding('reCAPTCHA'), 'test', 'read')
            task = self.desk._live[item].solver_task
            await started.wait()
            self.desk.cancel(item)
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(self.desk.item(item)['state'], 'cancelled')

    async def test_manual_takeover_discards_token(self):
        await self.prepare()
        await self.page.set_content('<div class="cf-turnstile" data-sitekey="test-site"></div>')
        available = True

        async def token(*args):
            nonlocal available
            available = False
            return 'test-token'

        with patch.object(self.desk.solver, 'token', side_effect=token):
            note = await self.desk.solver.attempt(self.page, lambda: available)
            self.assertEqual(note, 'Manual handoff or page changed')

    async def test_unsupported_page_never_sends(self):
        await self.prepare()
        await self.page.set_content(PLAIN)
        with patch.object(self.desk.solver, 'token', new_callable=AsyncMock) as token:
            self.assertEqual(await self.desk.solver.attempt(self.page, lambda: True),
                             'This widget needs manual solving')
            token.assert_not_awaited()
