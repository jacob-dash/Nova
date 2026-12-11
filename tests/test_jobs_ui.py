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

    async def test_answering_and_starting_jobs(self):
        """The sheet's buttons: approve what a job waits on, answer a question, message, stop, start a new job."""
        state, posts = listing(), []
        state['groups']['needs'].append(job('n2', 'needs', 'Pick the database', 2))
        state['counts']['needs'] = 2
        approval = dict(ref='abc123', kind='approval', request_kind='command', prompt='npm test <b>x</b>', reason='to check it',
                        options=[dict(decision='accept', label='Yes'), dict(decision='acceptForSession', label='Yes, this session'),
                                 dict(decision='decline', label='No')], questions=[], user_only=False)
        question = dict(ref='def456', kind='question', request_kind='user_input', prompt='', reason='', options=[], user_only=False,
                        questions=[dict(id='q1', header='DB', question='Which database?', options=['SQLite', 'Postgres'], multi=False)])
        base = dict(status='running', pending=1, branch='', runs=1, error='', asked='do it', said='')
        html = re.sub(r'<script[^>]*>.*?</script>', '', (ROOT / 'web/index.html').read_text(encoding='utf-8'), flags=re.S)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport=dict(width=390, height=844), has_touch=True, is_mobile=True)

                async def route(request_route):
                    request, url = request_route.request, request_route.request.url
                    if request.method == 'POST':
                        posts.append((url.split('/api/t3/')[1], request.post_data_json))
                        if url.endswith('/stop'):
                            await request_route.fulfill(status=409, json=dict(error='It is not running.'))
                        else:
                            await request_route.fulfill(json=dict(ok=True, message='Done: ' + url.rsplit('/', 1)[-1]))
                    elif url.endswith('/api/t3/projects'):
                        await request_route.fulfill(json=dict(projects=['Flights', 'nova']))
                    elif '/api/t3/jobs/' in url:
                        tid = url.rsplit('/', 1)[-1]
                        extra = dict(request=approval) if tid == 'n1' else dict(request=question) if tid == 'n2' else dict(pending=0)
                        await request_route.fulfill(json=dict(base, id=tid, title='t', **extra))
                    elif '/api/t3/jobs' in url:
                        await request_route.fulfill(json=state)
                    elif url.endswith('.css'):
                        await request_route.fulfill(body=(ROOT / 'web' / url.rsplit('/', 1)[-1]).read_text(encoding='utf-8'), content_type='text/css')
                    else:
                        await request_route.fulfill(body=html, content_type='text/html')
                await page.route('http://nova.test/**', route)
                await page.goto('http://nova.test/')
                await page.add_script_tag(content=(ROOT / 'web/jobs.js').read_text(encoding='utf-8'))
                await page.locator('#btn-jobs').tap()
                # An approval: what it wants to run (as text), and T3 Code's own choices.
                await page.get_by_text('Move the status page to its own port', exact=True).tap()
                await page.get_by_text('npm test <b>x</b>', exact=True).wait_for()
                ask = page.locator('.job.open .job-ask')
                self.assertEqual(await ask.locator('button').all_text_contents(), ['Yes', 'Yes, this session', 'No'])
                await ask.get_by_role('button', name='Yes, this session', exact=True).tap()
                await page.get_by_text('Done: respond', exact=True).wait_for()
                self.assertEqual(posts[-1], ('jobs/n1/respond', dict(decision='acceptForSession', ref='abc123')))
                # A question: an option is one tap.
                await page.get_by_text('Pick the database', exact=True).tap()
                await page.get_by_text('Which database?', exact=True).wait_for()
                await page.locator('.job.open .job-ask').nth(-1).get_by_role('button', name='SQLite', exact=True).tap()
                await page.wait_for_function('true')
                await page.locator('.job-said').nth(-1).wait_for()
                self.assertEqual(posts[-1], ('jobs/n2/respond', dict(answer='SQLite', ref='def456')))
                # A message to a working job, and a Stop that T3 Code refuses, said in place.
                await page.get_by_text('Start noosphere because it is down', exact=True).tap()
                reply = page.locator('.job.open[data-job="w2"] .job-reply')
                await reply.locator('textarea').fill('also restart chat')
                await reply.get_by_role('button', name='Send', exact=True).tap()
                await reply.get_by_text('Done: send', exact=True).wait_for()
                self.assertEqual(posts[-1], ('jobs/w2/send', dict(message='also restart chat')))
                self.assertEqual(await reply.locator('textarea').input_value(), '')
                await reply.get_by_role('button', name='Stop', exact=True).tap()
                await reply.get_by_text('It is not running.', exact=True).wait_for()
                # Finished jobs take a message but have no Stop.
                await page.get_by_text('Fix the reminder clock', exact=True).tap()
                done = page.locator('.job.open[data-job="d2"] .job-reply')
                await done.wait_for()
                self.assertEqual(await done.get_by_role('button', name='Stop').count(), 0)
                # A new job.
                await page.get_by_role('button', name='New', exact=True).tap()
                await page.locator('#jobs-new-project option').first.wait_for(state='attached')
                await page.locator('#jobs-new-project').select_option('Flights')
                await page.locator('#jobs-new-message').fill('make the stays tab faster')
                await page.locator('#jobs-new').get_by_role('button', name='Start', exact=True).tap()
                await page.get_by_text('Done: new', exact=True).wait_for()
                self.assertEqual(posts[-1], ('jobs/new', dict(project='Flights', message='make the stays tab faster', model='')))
                self.assertFalse(await page.evaluate('document.documentElement.scrollWidth > 390'))
                if os.environ.get('JOBS_SHOT'):
                    await page.screenshot(path=os.environ['JOBS_SHOT'].replace('.png', '-actions.png'))
            finally:
                await browser.close()


if __name__ == '__main__':
    unittest.main()
