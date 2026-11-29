"""Discord public-record commands without a Discord connection or live search."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

spec = importlib.util.spec_from_file_location(
    'nova_discord_records_test', Path(__file__).resolve().parents[1] / 'discord' / 'lookup.py')
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)


class RecordOptionTests(unittest.TestCase):
    def test_full_query_names_quotes_and_flags_survive(self):
        options = lookup.record_options('records', ['O\'Connor v Board --state "New York" --county="New York" --limit 2'])
        self.assertEqual(options, {'query': "O'Connor v Board", 'state': 'NY', 'county': 'New York', 'limit': 2, 'category': 'court'})
        self.assertEqual(lookup.record_options('records', ['"Brown v Board" --source govinfo-courts'])['query'], 'Brown v Board')
        self.assertEqual(lookup.record_options('records', ['Microsoft --source sec'])['category'], 'business')
        self.assertEqual(lookup.record_options('records', ['topic #1 --state PA'])['query'], 'topic #1')
        self.assertEqual(lookup.record_options('records', ['--state PA -- --literal query'])['query'], '--literal query')

    def test_directory_shorthand_and_explicit_discovery_source(self):
        self.assertEqual(lookup.record_options('courts', ['New York'])['state'], 'NY')
        self.assertEqual(lookup.record_options('courts', [])['state'], '')
        options = lookup.record_options('records', ['deeds --category property --state PA --source local-directory'])
        self.assertEqual(options['source'], 'local-directory')

    def test_invalid_options_fail_before_any_lookup(self):
        bad = ['test --unknown value', 'test --limit 0', 'test --limit 3.5',
               'test --state', 'test --state "New York', 'test --county Allegheny',
               'test --state PA --state NY', 'test --source bogus',
               'test --category property --source recap', 'test --state Ontario',
               '--state PA', 'x' * 301]
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                lookup.record_options('records', [raw])

    def test_reader_only_accepts_url_and_offset(self):
        self.assertEqual(lookup.record_options('recordread', ['<https://example.gov/case> --start 6000']),
                         {'url': 'https://example.gov/case', 'start': 6000})
        for raw in ('file:///local', 'https://u:pass@example.gov/', 'https://example.gov/ --start -1',
                    'https://example.gov/ --state PA', 'https://example.gov/ extra'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                lookup.record_options('recordread', [raw])


class DiscordRecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_help_and_invalid_input_do_not_load_plugin(self):
        with patch.object(lookup, 'plugin') as plugin:
            self.assertIn('!recordread', await lookup.records(['--help']))
            self.assertIn('!records --help', await lookup.records(['test --bad 1']))
            self.assertIn('!records Brown', await lookup.records([]))
            plugin.assert_not_called()

    async def test_search_forwarding_and_readable_partial_results(self):
        data = {'status': 'partial_results', 'query': 'Brown v Board', 'category': 'court', 'state': 'nationwide',
                'result_count': 1, 'retrieved_at': '2026-11-26T00:00:00Z',
                'results': [{'title': '**Injected** title', 'url': 'https://www.govinfo.gov/case', 'snippet': 'Summary',
                             'court': 'Supreme Court', 'case_number': '1', 'filed': '1954-05-17', 'source_ids': ['govinfo-courts']}],
                'sources': [{'source_name': 'GovInfo', 'status': 'results'},
                            {'source_name': 'PACER', 'status': 'manual_search_required', 'portal_url': 'https://pacer.uscourts.gov/'}]}
        handler = AsyncMock(return_value=json.dumps(data))
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(search_public_records=handler)):
            answer = await lookup.records(['Brown v Board --source govinfo-courts --limit 2'])
        self.assertEqual(handler.call_args.args[0]['query'], 'Brown v Board')
        self.assertEqual(handler.call_args.args[0]['limit'], 2)
        for text in ('partial coverage', 'https://www.govinfo.gov/case', 'manual search required',
                     '1954-05-17', 'not yet read', 'never prove', 'Retrieved:', '!recordread'):
            self.assertIn(text, answer)
        self.assertIn(r'\*\*Injected\*\*', answer)
        self.assertNotIn('"results":', answer)

    async def test_empty_failed_sources_retain_manual_route(self):
        answer = lookup.format_record_search({'status': 'incomplete_search', 'results': [],
                    'sources': [{'source_name': 'CourtListener', 'status': 'unavailable',
                                 'api_status': 'unavailable', 'portal_url': 'https://www.courtlistener.com/'}]})
        self.assertIn('incomplete search', answer)
        self.assertIn('API unavailable', answer)
        self.assertIn('https://www.courtlistener.com/', answer)
        self.assertIn('never prove', answer)

    async def test_directory_collapses_states_and_preserves_state_links(self):
        from plugins._record_sources import SOURCES
        data = {'sources': [s for s in SOURCES if s['category'] == 'court'], 'state': 'nationwide'}
        handler = Mock(return_value=json.dumps(data))
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(public_record_sources=handler)):
            answer = await lookup.courts([])
        self.assertIn('all 50 states + DC', answer)
        self.assertIn('!courts PA', answer)
        self.assertNotIn('https://www.wyocourts.gov/', answer)
        one = lookup.format_record_sources({'sources': [s for s in SOURCES if s['id'] == 'courts-pa'], 'state': 'PA'})
        self.assertIn('https://ujsportal.pacourts.us/CaseSearch', one)

    async def test_reader_continuation_and_manual_failure(self):
        from app.web import UNTRUSTED
        data = {'status': 'page_read', 'text': '[Web page: https://example.gov/case]\n'
                '[Characters 0 to 6000 of 9000. To read on, call read_web_page again with start=6000.]\n'
                + UNTRUSTED + '\n**record text**', 'retrieved_at': 'now'}
        handler = AsyncMock(side_effect=[json.dumps(data), json.dumps({'status': 'not_read', 'text': 'PDF requires manual viewing.'})])
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(read_public_record=handler)):
            answer = await lookup.recordread(['https://example.gov/case'])
            self.assertIn('!recordread https://example.gov/case --start 6000', answer)
            self.assertNotIn('read_web_page', answer)
            self.assertNotIn(UNTRUSTED, answer)
            failed = await lookup.recordread(['https://example.gov/case.pdf'])
            self.assertIn('could not be read', failed)
            self.assertIn('Open the original portal manually', failed)


if __name__ == '__main__':
    unittest.main()
