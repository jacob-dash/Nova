"""Companion persistence, approvals, watch bounds and provider isolation."""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app import tools, toolkit
from app.companion import Companion, quiet_status
from app.companion_api import make_router
from app.memory import Memory
from app.screen_pointer import rectangle

companion_globals = toolkit.registry['watch_something'].handler.__globals__
image_globals = toolkit.registry['generate_image'].handler.__globals__


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.memory = Memory(self.root / 'memory.db')
        self.store = Companion(self.root)

    def tearDown(self):
        self.memory.db.close()
        self.temp.cleanup()

    def test_memory_edit_pin_and_migration(self):
        one = self.memory.add_fact('Old preference')
        two = self.memory.add_fact('Other preference')
        self.assertTrue(self.memory.update_fact(two, 'Correct preference', True))
        self.assertEqual(self.memory.facts()[0]['id'], two)
        self.assertTrue(self.memory.facts()[0]['pinned'])
        self.assertFalse(self.memory.update_fact(9000, 'No match'))
        with self.assertRaises(ValueError):
            self.memory.update_fact(one, ' ')
        # Restart preserves existing ids and pin state.
        self.memory.db.close()
        self.memory = Memory(self.root / 'memory.db')
        self.assertEqual(self.memory.facts()[0]['text'], 'Correct preference')
        self.assertTrue(self.memory.delete_fact(one))

    def test_routines_validate_and_recover(self):
        steps = [dict(tool='read_file', args={'path': 'example.txt'})]
        self.store.routine('Evening', steps, tools.validate_args)
        self.assertEqual(Companion(self.root).get('routine', 'evening')['steps'], steps)
        for bad in ([], [dict(tool='run_routine', args={'name': 'Evening'})],
                    [dict(tool='does_not_exist', args={})], [dict(tool='read_file', args={})]):
            with self.assertRaises(ValueError):
                self.store.routine('Bad', bad, tools.validate_args)
        self.store.put('activity', dict(id='waiting', title='Open', state='waiting'))
        self.store.recover()
        self.assertEqual(self.store.get('activity', 'waiting')['state'], 'interrupted')

    def test_quiet_manual_and_auto(self):
        self.store.set_setting('auto_quiet', False)
        self.assertFalse(quiet_status(self.store, {})['active'])
        self.store.set_setting('quiet', True)
        self.assertTrue(quiet_status(self.store, {})['active'])

    def test_api_notebook_routines_and_quiet(self):
        app = FastAPI()
        changed = Mock()
        app.include_router(make_router(self.memory, self.store, {}, self.root, changed))
        client = TestClient(app)
        key = client.post('/api/companion/facts', json={'text': 'I prefer tea', 'pinned': True}).json()['id']
        self.assertEqual(client.put(f'/api/companion/facts/{key}', json={'text': 'I prefer coffee'}).status_code, 200)
        self.assertEqual(client.post('/api/companion/facts', json={'text': '  '}).status_code, 400)
        self.assertEqual(client.put('/api/companion/facts/999', json={'text': 'Missing'}).status_code, 404)
        self.assertTrue(client.put('/api/companion/quiet', json={'enabled': True}).json()['active'])
        plan = [dict(tool='read_file', args={'path': 'a.txt'})]
        self.assertEqual(client.post('/api/companion/routines', json={'name': 'Tea', 'steps': plan}).status_code, 200)
        state = client.get('/api/companion').json()
        self.assertEqual(state['routines'][0]['title'], 'Tea')
        self.assertEqual(state['facts'][0]['text'], 'I prefer coffee')
        self.assertEqual(client.delete('/api/companion/routines/tea').status_code, 200)
        self.assertTrue(changed.called)

    def test_pointer_maps_negative_monitors_and_rejects_bad_rectangles(self):
        monitors = [dict(left=0, top=0, width=1920, height=1080), dict(left=-1280, top=0, width=1280, height=1024)]
        result = rectangle(dict(monitor=1, x=.5, y=.25, width=.1, height=.2), monitors)
        self.assertEqual(result['left'], -640)
        for update in ({'monitor': 3}, {'x': 1}, {'width': float('nan')}, {'seconds': float('inf')}):
            with self.assertRaises(ValueError):
                rectangle(dict(monitor=1, x=.5, y=.25, width=.1, height=.2, **{}) | update, monitors)


class WatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_change_survives_restart_and_fires_once(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Companion(folder)
            path = Path(folder) / 'build.txt'
            path.write_text('running')
            item = await companion_globals['add_watch'](db, 'file', str(path), minutes=5, interval=15)
            path.write_text('finished with more output')
            await companion_globals['check_watches'](Companion(folder), item['next_check'] + 1)
            self.assertEqual(db.get('watch', item['id'])['state'], 'done')
            updated = db.get('watch', item['id'])['updated']
            await companion_globals['check_watches'](db, item['next_check'] + 100)
            self.assertEqual(db.get('watch', item['id'])['updated'], updated)

    async def test_expiry_failure_and_cancellation_race(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Companion(folder)
            item = db.put('watch', dict(kind='file', target='missing', title='Test', state='watching', baseline='missing',
                                       expires=time.time() + 1000, next_check=0, interval=15, errors=0))
            with patch.dict(companion_globals, sample_watch=AsyncMock(side_effect=OSError('offline'))):
                for index in range(5):
                    await companion_globals['check_watches'](db, time.time() + index * 20)
            self.assertEqual(db.get('watch', item['id'])['state'], 'failed')
            item.update(id='expired', state='watching', expires=1)
            db.put('watch', item)
            await companion_globals['check_watches'](db)
            self.assertEqual(db.get('watch', 'expired')['state'], 'expired')
            item.update(id='race', state='watching', expires=time.time() + 1000, errors=0)
            db.put('watch', item)
            async def cancelled(value):
                db.put('watch', dict(value, state='cancelled'))
                return 'changed'
            with patch.dict(companion_globals, sample_watch=cancelled):
                await companion_globals['check_watches'](db)
            self.assertEqual(db.get('watch', 'race')['state'], 'cancelled')

    async def test_watch_bounds_and_public_url_checks(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Companion(folder)
            for minutes, interval in ((0, 30), (10081, 30), (60, 1), (float('nan'), 30)):
                with self.assertRaises(ValueError):
                    await companion_globals['add_watch'](db, 'file', 'x', minutes=minutes, interval=interval)
            with self.assertRaises(Exception):
                await companion_globals['add_watch'](db, 'page', 'http://127.0.0.1:8777')


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import server
        self.server = server
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.temp.name) / 'memory.db')
        self.store = Companion(self.temp.name)
        self.patches = patch.multiple(server, memory=self.memory, companion=self.store)
        self.patches.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))

    async def asyncTearDown(self):
        self.patches.stop()
        self.memory.db.close()
        self.temp.cleanup()

    async def test_routine_stops_on_error_and_keeps_model_protocol_valid(self):
        self.store.routine('Test', [dict(tool='read_file', args={'path': 'one'}), dict(tool='read_file', args={'path': 'two'})], tools.validate_args)
        call = dict(id='outer', name='run_routine', args={'name': 'Test'})
        self.memory.add_message(dict(role='assistant', content='', tool_calls=[dict(id='outer', function=dict(name='run_routine', arguments=call['args']))]))
        run = AsyncMock(return_value='Error: file is missing')
        with patch.object(self.server, 'run_tool', run):
            results, pictures = await self.session._run_tools([call])
        self.assertEqual(run.await_count, 1)
        self.assertFalse(results[0][2])
        messages = [row for _, row in self.memory.context_rows()]
        self.assertEqual([m['role'] for m in messages], ['assistant', 'tool'])
        self.assertEqual(messages[-1]['tool_call_id'], 'outer')
        self.assertEqual(self.store.get('activity', 'outer')['state'], 'failed')

    async def test_routine_step_requires_current_approval_and_can_cancel(self):
        self.store.routine('Write', [dict(tool='write_file', args={'path': 'one', 'content': 'hello'})], tools.validate_args)
        self.session.auto_approve = False
        # Approve the outer routine only; the nested write must ask separately.
        original = self.session.approve
        async def approve(call):
            if call['name'] == 'run_routine':
                return True
            return await original(call)
        self.session.approve = approve
        run = AsyncMock(return_value='written')
        with patch.object(self.server, 'run_tool', run):
            task = asyncio.create_task(self.session._run_tools([dict(id='outer', name='run_routine', args={'name': 'Write'})]))
            for _ in range(100):
                await asyncio.sleep(.001)
                if self.session.pending:
                    break
            self.assertTrue(self.session.pending)
            self.assertIn('waiting', [item['state'] for item in self.store.list('activity')])
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        run.assert_not_awaited()
        self.assertFalse(self.session.pending)
        self.assertTrue(all(i['state'] == 'failed' for i in self.store.list('activity')))

    async def test_quiet_suppresses_unprompted_and_pointer_requires_fresh_screen(self):
        self.store.set_setting('quiet', True)
        self.assertFalse(await self.server.speak_up('Reminder'))
        run = AsyncMock()
        with patch.object(self.server, 'run_tool', run):
            results, _ = await self.session._run_tools([dict(id='point', name='point_at_screen', args=dict(monitor=1, x=.1, y=.1, width=.2, height=.2))])
        self.assertFalse(results[0][2])
        run.assert_not_awaited()


SVG = {'image_provider': 'claude-svg'}


class ImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_codex_picture_is_copied_out_and_its_folder_removed(self):
        import io as _io
        png = _io.BytesIO()
        Image.new('RGB', (8, 8), 'red').save(png, 'PNG')
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as folder:
            made = Path(home) / 'generated_images' / 'thread-1'
            made.mkdir(parents=True)

            def run(command, task, timeout):
                (made / 'exec-1.png').write_bytes(png.getvalue())
                self.assertIn('--disable', command)
                self.assertEqual(command[-1], '-')
                self.assertIn('"A fox"', task)
                self.assertIn('portrait', task)
                return 0, [{'type': 'thread.started', 'thread_id': 'thread-1'}, {'type': 'turn.completed'}]

            with patch.dict(image_globals, FOLDER=Path(folder), CODEX_HOME=Path(home), _codex_run=run,
                            _recent=Mock(return_value=0), codex_exe=Mock(return_value='codex.exe')):
                path = await image_globals['create_async']('A fox', 'portrait', cfg={})
            self.assertTrue(path.is_file())
            self.assertEqual(Path(path).parent, Path(folder))
            self.assertFalse(made.exists())

    async def test_codex_signed_out_says_so(self):
        events = [{'type': 'thread.started', 'thread_id': 't'},
                  {'type': 'turn.failed', 'error': {'message': 'Your refresh token was revoked. Please sign in again.'}}]
        with tempfile.TemporaryDirectory() as home, patch.dict(image_globals, CODEX_HOME=Path(home), _recent=Mock(return_value=0),
                                                                _codex_run=Mock(return_value=(1, events)), codex_exe=Mock(return_value='codex.exe')):
            with self.assertRaises(image_globals['ImageError']) as error:
                await image_globals['create_async']('A fox', cfg={'image_provider': 'codex'})
        self.assertIn('codex login', str(error.exception))

    async def test_claude_subscription_illustration_renders_png(self):
        from app import cli
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="pink"/><circle cx="50" cy="50" r="20" fill="purple"/></svg>'
        with tempfile.TemporaryDirectory() as folder, patch.dict(image_globals, FOLDER=Path(folder)):
            with patch.object(cli, 'usable', return_value=True), patch.object(cli, 'complete', AsyncMock(return_value=svg)) as complete:
                path = await image_globals['create_async']('A fox', 'portrait', cfg={'claude_tool_model': 'sonnet', 'image_provider': 'claude-svg'})
                self.assertTrue(path.is_file())
                with Image.open(path) as image:
                    self.assertEqual(image.size, (1024, 1536))
                settings = complete.call_args.args[0]
                self.assertEqual(settings['provider'], 'claude')
                self.assertEqual(settings['backend'], 'cli')
                self.assertEqual(settings['claude_model'], 'sonnet')

    async def test_subscription_failure_never_falls_back(self):
        from app import cli
        with patch.dict(image_globals, _recent=Mock(return_value=0)):
            with patch.object(cli, 'usable', return_value=True), patch.object(cli, 'complete', AsyncMock(side_effect=cli.CliError('limit'))) as complete:
                with patch('httpx.post') as post:
                    with self.assertRaises(image_globals['ImageError']) as error:
                        await image_globals['create_async']('A fox', cfg=SVG)
                    self.assertIn('No paid fallback', str(error.exception))
                    post.assert_not_called()
                    complete.assert_awaited_once()
            with patch.object(cli, 'usable', return_value=False), patch.object(cli, 'complete', AsyncMock()) as complete:
                with self.assertRaises(image_globals['ImageError']):
                    await image_globals['create_async']('A fox', cfg=SVG)
                complete.assert_not_awaited()

    def test_svg_rejects_scripts_external_resources_and_entities(self):
        sanitize = image_globals['sanitize_svg']
        unsafe = [
            '<svg><script>alert(1)</script></svg>',
            '<svg><image href="file:///private.txt"/></svg>',
            '<svg><rect style="fill:url(https://evil.example/x)"/></svg>',
            '<svg><rect fill="url(https://evil.example/x)"/></svg>',
            '<svg><foreignObject/></svg>',
            '<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///secret">]><svg><text>&x;</text></svg>',
            '<svg viewBox="0 0 NaN 100"/>',
        ]
        for svg in unsafe:
            with self.subTest(svg=svg), self.assertRaises(image_globals['ImageError']):
                sanitize(svg, 100, 100)
        safe = '<svg viewBox="0 0 100 100"><defs><linearGradient id="g"><stop offset="0" stop-color="pink"/></linearGradient></defs><rect width="100" height="100" fill="url(#g)"/></svg>'
        self.assertIn('url(#g)', sanitize(safe, 100, 100))

    def test_openai_voice_is_gone_even_with_key(self):
        from app import voice as voice_module
        from app.voice import Voice
        voice = Voice({'openai_voice_fallback': True, 'local_voice': False})
        self.assertFalse(hasattr(voice_module, '_api_key'))
        self.assertFalse(hasattr(voice, 'synthesize'))
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'must-not-be-used'}), patch('app.voice._fish_key', return_value=''):
            self.assertFalse(voice.tts_available)
            with self.assertRaises(RuntimeError):
                voice.speak('Hello')


if __name__ == '__main__':
    unittest.main()
