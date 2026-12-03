"""Headless DOM checks for the panel, drafts, controls and narrow windows."""
import json
import re
import unittest
from pathlib import Path
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]


class CompanionUITests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_edit_drafts_routines_watches_and_quiet(self):
        state = dict(quiet=dict(active=False, manual=False, automatic=True, reason=''),
                     recap=dict(threads=[], unfinished=[], recent=[dict(role='user', content='Our unfinished project', ts=1)], summary=''),
                     facts=[dict(id=1, text='<script>old preference</script>', pinned=False)],
                     routines=[dict(id='evening', title='Evening', steps=[dict(tool='open', args={'target': 'notepad'})])],
                     activity=[], tasks=[], watches=[], last_steps=[dict(tool='open', args={'target': 'notepad'})])
        requests = []
        html = re.sub(r'<script[^>]*>.*?</script>', '', (ROOT / 'web/index.html').read_text(encoding='utf-8'), flags=re.S)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport=dict(width=900, height=720))
                async def route(request_route):
                    request = request_route.request
                    url = request.url
                    if '/api/companion' in url:
                        body = request.post_data_json if request.post_data else None
                        requests.append((request.method, url, body))
                        if request.method == 'PUT' and '/facts/1' in url:
                            state['facts'][0].update(body)
                        if request.method == 'PUT' and url.endswith('/quiet'):
                            state['quiet'].update(active=body['enabled'], manual=body['enabled'], automatic=body['automatic'])
                        await request_route.fulfill(json=state)
                    elif url.endswith('.css'):
                        await request_route.fulfill(body=(ROOT / 'web' / url.rsplit('/', 1)[-1]).read_text(encoding='utf-8'), content_type='text/css')
                    else:
                        await request_route.fulfill(body=html, content_type='text/html')
                await page.route('http://nova.test/**', route)
                await page.goto('http://nova.test/')
                await page.add_script_tag(content="var busy=false, ws={readyState:1}; window.sent=[]; window.notes=[]; function sendUser(text){sent.push(text)} function addNote(text){notes.push(text)}")
                await page.add_script_tag(content=(ROOT / 'web/companion.js').read_text(encoding='utf-8'))
                await page.wait_for_function('window.NovaCompanion !== undefined')
                await page.get_by_role('button', name='Companion', exact=True).click()
                await page.get_by_text('Our unfinished project', exact=True).wait_for()
                await page.get_by_role('button', name='Notebook', exact=True).click()
                await page.get_by_text('<script>old preference</script>', exact=True).wait_for()
                self.assertEqual(await page.locator('#companion-content script').count(), 0)
                await page.get_by_role('button', name='Edit', exact=True).click()
                editor = page.locator('#companion-content textarea').first
                await editor.fill('Corrected preference')
                state['activity'].append(dict(id='new', title='An arriving action', state='done', updated=2))
                await page.evaluate('NovaCompanion.refresh()')
                self.assertEqual(await editor.input_value(), 'Corrected preference')
                await page.get_by_role('button', name='Save correction', exact=True).click()
                await page.get_by_text('Corrected preference', exact=True).wait_for()
                await page.get_by_role('button', name='Pin', exact=True).click()
                await page.get_by_role('button', name='Unpin', exact=True).wait_for()
                await page.get_by_role('button', name='Routines', exact=True).click()
                await page.get_by_role('button', name='Run', exact=True).click()
                self.assertIn('run_routine', (await page.evaluate('sent'))[0])
                await page.get_by_role('button', name='Edit', exact=True).click()
                await page.get_by_label('Routine name', exact=True).wait_for()
                await page.get_by_label('Exact steps (JSON)', exact=True).fill('invalid json')
                await page.get_by_role('button', name='Save routine', exact=True).click()
                await page.locator('#companion-error:not([hidden])').wait_for()
                await page.get_by_role('button', name='Task shelf', exact=True).click()
                await page.get_by_text('Watch something for me', exact=True).click()
                await page.get_by_label('Full file path, PID, or URL', exact=True).fill('C:\\work\\build.log')
                await page.get_by_role('button', name='Start watch', exact=True).click()
                await page.wait_for_function('true')
                self.assertTrue(any(method == 'POST' and url.endswith('/watches') and body['target'].endswith('build.log') for method, url, body in requests))
                await page.locator('#quiet-company').check()
                await page.wait_for_function('NovaCompanion.quiet')
                await page.evaluate('NovaCompanion.defer()')
                await page.locator('#quiet-company').uncheck()
                await page.wait_for_function('!NovaCompanion.quiet')
                self.assertTrue(any('updates arrived' in text for text in await page.evaluate('notes')))
                await page.set_viewport_size(dict(width=600, height=640))
                box = await page.locator('#companion-panel').bounding_box()
                self.assertGreaterEqual(box['x'], 0)
                self.assertLessEqual(box['x'] + box['width'], 600)
                self.assertLessEqual(box['y'] + box['height'], 640)
                # On a phone the button and its panel are left out altogether (style.css).
                await page.set_viewport_size(dict(width=400, height=720))
                self.assertFalse(await page.locator('#btn-companion').is_visible())
                self.assertFalse(await page.locator('#companion-panel').is_visible())
            finally:
                await browser.close()


if __name__ == '__main__':
    unittest.main()
