"""Headless DOM checks for the T3 Code jobs sheet (web/jobs.js) at phone size."""
import os
import re
import time
import unittest
from pathlib import Path
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
NOW = time.time()


def job(tid, state, title, minutes, project='nova', status=None):
    return dict(id=tid, title=title, project=project, state=state, model='Fable 5.2', updated=NOW - minutes * 60,
                created=NOW - minutes * 60 - 900, link=f'https://app.t3.codes/threads/e/{tid}',
                status=status or dict(needs='running', working='running', failed='failed', done='completed')[state])


def listing():
    groups = dict(
        needs=[job('n1', 'needs', 'Move the status page to its own port', 4)],
        working=[job('w1', 'working', 'Nova Mobile Version should have a more clean way to view my T3 jobs', 1),
                 job('w2', 'working', 'Start noosphere because it is down', 12, 'noosphere')],
        failed=[job('f1', 'failed', 'Port the bridge tests', 95, status='interrupted')],
        done=[job('d1', 'done', '<img src=x onerror=window.hacked=1> Add a dark mode to NewsMap', 30, 'NewsMap'),
              job('d2', 'done', 'Fix the reminder clock', 200)],
    )
    return dict(at=NOW - 5, hours=24, counts={k: len(v) for k, v in groups.items()}, groups=groups,
                projects=['NewsMap', 'noosphere', 'nova'], problems=[])


class JobsUITests(unittest.IsolatedAsyncioTestCase):
    async def test_sheet_on_a_phone(self):
        state, asked = listing(), []
        detail = dict(id='w1', title='t', status='running', pending=0, branch='nova-updates', runs=2, error='',
                      asked='Make it clean.', said='<b>Done so far</b>\n' + 'line of work\n' * 40)
        html = re.sub(r'<script[^>]*>.*?</script>', '', (ROOT / 'web/index.html').read_text(encoding='utf-8'), flags=re.S)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport=dict(width=390, height=844), has_touch=True, is_mobile=True)
                async def route(request_route):
                    url = request_route.request.url
                    if '/api/t3/jobs/' in url:
                        asked.append(url)
                        await request_route.fulfill(json=dict(detail, pending=1) if url.endswith('/n1') else detail)
                    elif '/api/t3/jobs' in url:
                        asked.append(url)
                        await request_route.fulfill(json=state)
                    elif url.endswith('.css'):
                        await request_route.fulfill(body=(ROOT / 'web' / url.rsplit('/', 1)[-1]).read_text(encoding='utf-8'), content_type='text/css')
                    else:
                        await request_route.fulfill(body=html, content_type='text/html')
                await page.route('http://nova.test/**', route)
                await page.goto('http://nova.test/')
                await page.add_script_tag(content=(ROOT / 'web/jobs.js').read_text(encoding='utf-8'))
                # The button carries the jobs under way, and says when one waits on him.
                await page.locator('#jobs-count:not([hidden])').wait_for()
                self.assertEqual(await page.locator('#jobs-count').text_content(), '3')
                self.assertIn('needs', await page.locator('#btn-jobs').get_attribute('class'))
                self.assertFalse(await page.locator('#jobs-panel').is_visible())
                await page.locator('#btn-jobs').tap()
                await page.get_by_text('Start noosphere because it is down', exact=True).wait_for()
                self.assertEqual(await page.locator('#jobs-tiles b').all_text_contents(), ['1', '2', '1', '2'])
                self.assertEqual(await page.locator('#jobs-list h2').all_text_contents(), ['Needs you1', 'Working2', 'Stopped1', 'Finished2'])
                self.assertEqual(await page.locator('.job-status').all_text_contents(), ['interrupted'])
                # A thread's words are text, never markup.
                self.assertEqual(await page.locator('#jobs-list img').count(), 0)
                self.assertFalse(await page.evaluate('window.hacked === 1'))
                # The sheet fits the phone: inside the screen, clear of the buttons and the message bar.
                box = await page.locator('#jobs-panel').bounding_box()
                bar = await page.locator('#bar').bounding_box()
                gear = await page.locator('#btn-settings').bounding_box()
                self.assertGreaterEqual(box['x'], 0)
                self.assertLessEqual(box['x'] + box['width'], 390)
                self.assertGreaterEqual(box['y'], gear['y'] + gear['height'])
                self.assertLessEqual(box['y'] + box['height'], bar['y'])
                self.assertFalse(await page.evaluate('document.documentElement.scrollWidth > 390'))
                # One job: what was asked, what the agent said (folded when long), the way into T3 Code.
                await page.get_by_text('Nova Mobile Version should have', exact=False).tap()
                await page.get_by_text('Make it clean.', exact=True).wait_for()
                said = page.locator('.job.open .job-message').nth(1)
                self.assertIn('clipped', await said.get_attribute('class'))
                self.assertEqual(await page.locator('.job.open .job-message b').count(), 0)
                await page.get_by_role('button', name='Show all', exact=True).tap()
                self.assertNotIn('clipped', await said.get_attribute('class') or '')
                self.assertEqual(await page.locator('.job.open .job-foot a').get_attribute('href'), 'https://app.t3.codes/threads/e/w1')
                # A refresh with news redraws without closing what is open, or reading the unchanged thread again.
                state['groups']['done'].insert(0, job('d0', 'done', 'A job that just finished', 0))
                state['counts']['done'] = 3
                before = len([u for u in asked if u.endswith('/w1')])
                await page.get_by_role('button', name='Refresh', exact=True).tap()
                await page.get_by_text('A job that just finished', exact=True).wait_for()
                self.assertTrue(any('refresh=1' in url for url in asked))
                self.assertTrue(await page.get_by_role('button', name='Show less', exact=True).is_visible())
                self.assertEqual(len([u for u in asked if u.endswith('/w1')]), before)
                await page.get_by_text('Move the status page to its own port', exact=True).tap()
                await page.get_by_text('It is waiting for you to answer or approve something in T3 Code.', exact=True).wait_for()
                if os.environ.get('JOBS_SHOT'):
                    await page.screenshot(path=os.environ['JOBS_SHOT'])
                # One project, then a longer look back.
                await page.locator('#jobs-projects').get_by_role('button', name='noosphere', exact=True).tap()
                self.assertEqual(await page.locator('.job-title').all_text_contents(), ['Start noosphere because it is down'])
                self.assertEqual(await page.locator('#jobs-tiles b').all_text_contents(), ['0', '1', '0', '0'])
                await page.locator('#jobs-projects').get_by_role('button', name='All', exact=True).tap()
                await page.locator('#jobs-hours').select_option('168')
                await page.wait_for_function('true')
                self.assertTrue(any('hours=168' in url for url in asked))
                # Nothing at all, and T3 Code out of reach.
                empty = dict(listing(), counts=dict(needs=0, working=0, failed=0, done=0), groups=dict(needs=[], working=[], failed=[], done=[]), projects=[])
                state.clear(); state.update(empty)
                await page.evaluate('NovaJobs.load()')
                await page.get_by_text('Nothing is running, and nothing finished in the last week.', exact=True).wait_for()
                self.assertFalse(await page.locator('#jobs-count').is_visible())
                await page.locator('#jobs-close').tap()
                self.assertFalse(await page.locator('#jobs-panel').is_visible())
                # A wide window: a panel in the corner, not over the message bar.
                await page.set_viewport_size(dict(width=1280, height=800))
                await page.locator('#btn-jobs').click()
                box = await page.locator('#jobs-panel').bounding_box()
                self.assertLessEqual(box['width'], 430)
                self.assertLessEqual(box['x'] + box['width'], 1280)
            finally:
                await browser.close()


if __name__ == '__main__':
    unittest.main()
