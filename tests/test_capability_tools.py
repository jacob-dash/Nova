"""Offline safety, persistence and real local protocol/browser checks."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app import knowledge
from app.evaluate import score, main as evaluate_main
from app.memory import Memory
from app.task_queue import TaskQueue
from plugins import browser_control as browser, background_tasks as tasks, mcp_client as mcp


def context(folder):
    return SimpleNamespace(data_dir=Path(folder), cfg={}, memory=None, origin=None,
                           tell_page=AsyncMock(return_value=True))


class KnowledgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_sources_reindex_remove_and_conversation(self):
        from plugins.knowledge import knowledge_manage
        with tempfile.TemporaryDirectory() as folder:
            ctx = context(folder)
            notes = Path(folder) / 'notes'
            notes.mkdir()
            path = notes / 'observatory.md'
            path.write_text('The observatory opens in March.', encoding='utf-8')
            (notes / 'secret-token.txt').write_text('should never index')
            (notes / '.env.txt').write_text('should never index')
            result = knowledge.index(ctx.data_dir, str(notes))
            self.assertEqual(result['indexed_files'], 1)
            found = await knowledge.search(ctx, 'observatory')
            self.assertEqual(found['results'][0]['source'], str(path.resolve()))
            path.write_text('The telescope opens in April.', encoding='utf-8')
            knowledge.index(ctx.data_dir, str(path))
            self.assertFalse((await knowledge.search(ctx, 'observatory'))['results'])
            ctx.memory = Memory(Path(folder) / 'memory.db')
            try:
                ctx.memory.add_message({'role': 'user', 'content': 'I prefer decaf coffee.'})
                ctx.memory.add_message({'role': 'assistant', 'content': 'Noted.'})
                ctx.memory.add_message({'role': 'user', 'content': 'What did I say about decaf?'})
                found = await knowledge.search(ctx, 'decaf')
                self.assertIn('decaf', found['results'][0]['excerpt'])
                await knowledge_manage({'action': 'remove', 'path': str(path)}, ctx)
                self.assertFalse((await knowledge.search(ctx, 'telescope'))['results'])
            finally:
                ctx.memory.db.close()

    async def test_semantic_failure_retains_keyword_hits(self):
        with tempfile.TemporaryDirectory() as folder:
            ctx = context(folder)
            ctx.cfg['knowledge_embedding_model'] = 'fixture'
            path = Path(folder) / 'notes.md'
            path.write_text('An observatory note')
            knowledge.index(folder, str(path))
            with patch.object(knowledge, 'embed', AsyncMock(side_effect=ValueError('offline'))):
                result = await knowledge.search(ctx, 'observatory', True)
            self.assertTrue(result['results'])
            self.assertIn('unavailable', result['semantic_status'])

    async def test_semantics_find_synonym_and_cache_documents(self):
        with tempfile.TemporaryDirectory() as folder:
            ctx = context(folder)
            ctx.cfg['knowledge_embedding_model'] = 'fixture'
            path = Path(folder) / 'notes.md'
            path.write_text('The automobile is red.')
            knowledge.index(folder, str(path))
            fake = AsyncMock(side_effect=lambda cfg, texts: [[1.0, 0.0] for _ in texts])
            with patch.object(knowledge, 'embed', fake):
                self.assertTrue((await knowledge.search(ctx, 'car', True))['results'])
                await knowledge.search(ctx, 'car', True)
            self.assertEqual(fake.await_count, 3)  # query + chunk, then cached chunk

    def test_external_embedding_endpoints_rejected(self):
        for url in ('http://example.org', 'http://127.0.0.1.evil.org', 'http://user:pass@localhost', 'file:///tmp', 'http://localhost/?token=x'):
            with self.assertRaises(ValueError):
                knowledge.local_url(url)
        self.assertEqual(knowledge.local_url('http://[::1]:11434/'), 'http://[::1]:11434')


class TaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_recovery_and_resume_skip_completed_steps(self):
        from app import tools
        with tempfile.TemporaryDirectory() as folder:
            ctx, db = context(folder), TaskQueue(folder)
            plan = [{'tool': 'web_search', 'args': {'query': q}} for q in ('first', 'second')]
            job = db.submit('Read research', plan, None, tools.validate_args)
            job['state'] = 'running'
            job['steps'][0].update(state='done', result='Saved first result')
            job['steps'][1]['state'] = 'running'
            db.put(job)
            db.recover()
            self.assertEqual(db.get(job['id'])['state'], 'interrupted')
            job = db.resume(job['id'])
            with patch.object(tools, 'run_tool', AsyncMock(return_value='Second result')) as run:
                await tasks.execute(ctx, db, job)
            self.assertEqual(run.await_count, 1)
            self.assertEqual(run.call_args.args[1]['query'], 'second')
            self.assertEqual(db.get(job['id'])['state'], 'done')
            self.assertEqual(db.get(job['id'])['steps'][0]['result'], 'Saved first result')

    async def test_failure_stops_plan_and_cancel_persists(self):
        from app import tools
        with tempfile.TemporaryDirectory() as folder:
            ctx, db = context(folder), TaskQueue(folder)
            job = db.submit('Failure', [{'tool': 'web_search', 'args': {'query': 'one'}}]*2, None, tools.validate_args)
            with patch.object(tools, 'run_tool', AsyncMock(return_value='Error: offline')) as run:
                await tasks.execute(ctx, db, job)
            self.assertEqual(run.await_count, 1)
            self.assertEqual(db.get(job['id'])['state'], 'failed')
            job = db.resume(job['id'])
            started = asyncio.Event()
            async def wait(*args):
                started.set()
                await asyncio.Event().wait()
            with patch.object(tools, 'run_tool', wait):
                worker = asyncio.create_task(tasks.execute(ctx, db, job))
                await started.wait()
                cancelled = db.get(job['id'])
                cancelled['state'] = 'cancelled'
                db.put(cancelled)
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            self.assertEqual(db.get(job['id'])['state'], 'cancelled')

    def test_mutating_tools_cannot_be_queued(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ('run_powershell', 'browser_control', 'mcp_call', 'background_task'):
                with self.assertRaises(ValueError):
                    TaskQueue(folder).submit('Unsafe', [{'tool': name, 'args': {}}], None, lambda *a: None)

    def test_submission_and_resume_have_mandatory_tripwire(self):
        self.assertTrue(tasks.task_risk({'action': 'submit'}, None))
        self.assertTrue(tasks.task_risk({'action': 'resume'}, None))
        self.assertIsNone(tasks.task_risk({'action': 'show'}, None))


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_discovery_and_call(self):
        with tempfile.TemporaryDirectory() as folder:
            ctx = context(folder)
            ctx.cfg['mcp_servers'] = {'fixture': {'command': sys.executable, 'args': [str(Path(__file__).parent / 'fixtures/mcp_echo.py')]}}
            discovered = json.loads(await mcp.mcp_discover({'server': 'fixture', 'query': 'echo'}, ctx))
            schema = json.loads(discovered['schema_fragment'])
            self.assertEqual(schema['name'], 'echo')
            self.assertIn('text', schema['inputSchema']['properties'])
            result = json.loads(await mcp.mcp_call({'server': 'fixture', 'tool': 'echo', 'arguments_json': '{"text":"hello"}'}, ctx))
            self.assertFalse(result['is_error'])
            self.assertIn('Echo: hello', result['text'])

    async def test_server_and_arguments_are_restricted(self):
        ctx = context('.')
        with self.assertRaises(ValueError):
            mcp.server_config(ctx, 'not-configured')
        with self.assertRaises(ValueError):
            await mcp.mcp_call({'server': 'x', 'tool': 'x', 'arguments_json': '[]'}, ctx)
        self.assertTrue(mcp.call_risk({}, None))


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_accessible_targets_and_ambiguity(self):
        from playwright.async_api import async_playwright
        async with async_playwright() as driver:
            engine = await driver.chromium.launch(headless=True)
            try:
                ctx = await engine.new_context()
                page = await ctx.new_page()
                await page.set_content('<label>Name<input aria-label="Name"></label><label>Password<input type="password" aria-label="Password"></label><button>Save</button><button>Save</button>')
                browser._pages.clear()
                browser._pages['1'] = page
                with patch.object(browser, 'context', AsyncMock(return_value=ctx)):
                    result = await browser.browser_control({'action': 'inspect', 'tab': '1'}, None)
                    self.assertIn('textbox "Name"', result)
                    await browser.browser_control({'action': 'fill', 'tab': '1', 'role': 'textbox', 'name': 'Name', 'text': 'Nova'}, None)
                    self.assertEqual(await page.get_by_role('textbox', name='Name', exact=True).input_value(), 'Nova')
                    with self.assertRaisesRegex(ValueError, 'ambiguous'):
                        await browser.browser_control({'action': 'click', 'tab': '1', 'role': 'button', 'name': 'Save'}, None)
                    with self.assertRaises(ValueError):
                        await browser.browser_control({'action': 'fill', 'tab': '1', 'role': 'textbox', 'name': 'Password', 'text': 'secret'}, None)
            finally:
                browser._pages.clear()
                await engine.close()

    async def test_invalid_url_does_not_launch_browser(self):
        with patch.object(browser, 'context', AsyncMock()) as launch:
            for url in ('file:///C:/secret.txt', 'javascript:alert(1)', 'https://user:pass@example.org'):
                with self.assertRaises(ValueError):
                    await browser.browser_control({'action': 'open', 'url': url}, None)
            launch.assert_not_awaited()


class EvaluationTests(unittest.TestCase):
    def test_cli_reports_saved_trace_metrics_without_model_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            suite = root / 'suite.json'
            traces = root / 'traces.json'
            report = root / 'report.json'
            suite.write_text(json.dumps([{'id': 'fixture', 'expected_tools': ['search_memory'], 'answer_contains': ['decaf']}]))
            usage = [{'model': 'fixture', 'input': 12, 'output': 3, 'cost': None}]
            traces.write_text(json.dumps([{'id': 'fixture', 'calls': [{'name': 'search_memory'}], 'answer': 'decaf', 'latency_seconds': 1.5, 'usage': usage}]))
            with patch.object(sys, 'argv', ['evaluate', '--suite', str(suite), '--trace', str(traces), '--output', str(report)]):
                with self.assertRaises(SystemExit) as end:
                    evaluate_main()
            self.assertEqual(end.exception.code, 0)
            result = json.loads(report.read_text())
            self.assertEqual(result['passed'], 1)
            self.assertEqual(result['results'][0]['usage'], usage)
            self.assertEqual(result['results'][0]['latency_seconds'], 1.5)

    def test_wrong_order_and_missing_traces_fail(self):
        case = {'id': 'recovery', 'expected_tools': ['read_web_page', 'web_search'], 'answer_contains': ['March']}
        good = {'calls': [{'name': 'read_web_page'}, {'name': 'web_search'}], 'answer': 'March'}
        self.assertTrue(score(case, good)['passed'])
        self.assertFalse(score(case, dict(good, calls=list(reversed(good['calls']))))['passed'])
        self.assertFalse(score(case, {'error': 'Missing trace'})['passed'])


class AccessibilityTests(unittest.TestCase):
    def test_stale_controls_and_passwords_cannot_be_operated(self):
        folder = str(Path(__file__).resolve().parent.parent / "plugins")
        if folder not in sys.path:
            sys.path.append(folder)   # the plugins' shared _name.py helpers, as app/toolkit.py does when it loads them
        from plugins import accessibility as access
        import pywinauto
        import pythoncom
        def control(runtime, name, kind, password=False):
            item = Mock()
            item.element_info = SimpleNamespace(runtime_id=runtime, name=name, control_type=kind,
                                                element=SimpleNamespace(CurrentIsPassword=password))
            item.is_visible.return_value = item.is_enabled.return_value = True
            return item
        window = control((1,), 'Fixture', 'Window')
        edit = control((2,), 'Name', 'Edit')
        password = control((3,), 'Password', 'Edit', True)
        window.descendants.return_value = [edit, password]
        desktop = Mock()
        desktop.window.return_value.wrapper_object.return_value = window
        with patch.object(pywinauto, 'Desktop', return_value=desktop), patch.object(pythoncom, 'CoInitialize'), patch.object(pythoncom, 'CoUninitialize'):
            rows = access.windows_accessibility({'action': 'inspect', 'window': 12}, None)
            self.assertNotIn('Password', rows)
            access.windows_accessibility({'action': 'fill', 'window': 12, 'control': '0', 'text': 'Nova'}, None)
            edit.set_edit_text.assert_called_once_with('Nova')
            with self.assertRaisesRegex(ValueError, 'snapshot'):
                access.windows_accessibility({'action': 'fill', 'window': 12, 'control': '0', 'text': 'Again'}, None)
            access.windows_accessibility({'action': 'inspect', 'window': 12}, None)
            edit.element_info.runtime_id = (999,)
            with self.assertRaisesRegex(ValueError, 'changed'):
                access.windows_accessibility({'action': 'invoke', 'window': 12, 'control': '0'}, None)
            edit.invoke.assert_not_called()
        access._snapshots.clear()


if __name__ == '__main__':
    unittest.main()
