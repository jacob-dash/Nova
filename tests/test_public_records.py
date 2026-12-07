"""Public-record integration checks, with external services replaced at the boundary."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import toolkit
from plugins import public_records as records
from plugins._record_sources import SOURCES, STATES, normalize_state, select_sources


class SourceTests(unittest.TestCase):
    def test_nationwide_routes_and_unique_ids(self):
        self.assertEqual(len(STATES), 51)
        self.assertEqual(len({s['id'] for s in SOURCES}), len(SOURCES))
        response = json.loads(records.public_record_sources({}, None))
        self.assertEqual(len([s for s in response['sources'] if s['state']]), 51)

    def test_state_routing_and_validation(self):
        self.assertEqual(normalize_state('new york'), 'NY')
        self.assertEqual(normalize_state('dc'), 'DC')
        chosen = select_sources('court', 'PA', 'Allegheny')
        self.assertIn('courts-pa', [s['id'] for s in chosen])
        self.assertNotIn('courts-ny', [s['id'] for s in chosen])
        for args in ({'state': 'Ontario'}, {'county': 'Washington'},
                     {'source': 'made-up'}, {'category': 'unknown'},
                     {'state': 'NY', 'source': 'courts-pa'},
                     {'category': 'property', 'source': 'pacer'}):
            with self.subTest(args=args):
                self.assertEqual(json.loads(records.public_record_sources(args, None))['status'], 'invalid_request')

    def test_scope_rejects_impostor_domains(self):
        source = SOURCES[0]
        self.assertTrue(records._allowed('https://www.courtlistener.com/opinion/1/', source))
        for url in ('https://courtlistener.com.evil.test/', 'https://evilcourtlistener.com/',
                    'https://courtlistener.com@evil.test/', 'file:///etc/passwd',
                    'https://courtlistener.com:8888/', 'https://courtlistener.com:invalid/'):
            self.assertFalse(records._allowed(url, source))

    def test_tool_registration(self):
        for name in ('public_record_sources', 'search_public_records', 'read_public_record'):
            self.assertIn(name, toolkit.registry)
            self.assertEqual(toolkit.registry[name].approval, 'safe')


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def run_search(self, args, rows=None, error=None):
        with patch.dict('os.environ', {'COURTLISTENER_API_TOKEN': ''}), \
             patch.object(records, '_lookup_key', return_value=''), \
             patch.object(records.web, '_search', return_value=rows or [], side_effect=error):
            return json.loads(await records.search_public_records(args, None))

    async def test_no_results_never_asserts_no_records(self):
        result = await self.run_search({'query': 'test'})
        self.assertEqual(result['status'], 'incomplete_search')  # PACER remains manual
        self.assertIn('not proof', result['coverage_note'])
        self.assertTrue(any(s['status'] == 'manual_search_required' for s in result['sources']))

    async def test_dedup_and_domain_scope(self):
        result = await self.run_search({'query': 'Brown v Board'}, [
            {'title': 'Case', 'href': 'https://www.courtlistener.com/opinion/1/', 'body': 'snippet'},
            {'title': 'Duplicate', 'href': 'https://www.courtlistener.com/opinion/1/#top'},
            {'title': 'Ignore', 'href': 'https://courtlistener.com.evil.test/opinion/1/'},
        ])
        self.assertEqual(result['status'], 'partial_results')
        self.assertEqual(result['result_count'], 1)
        self.assertEqual(result['results'][0]['source_ids'], ['courtlistener'])
        self.assertIn('not yet read', result['results'][0]['evidence'])

    async def test_archive_types_do_not_mix_opinions_and_dockets(self):
        rows = [{'title': 'Opinion', 'href': 'https://www.courtlistener.com/opinion/1/'},
                {'title': 'Docket', 'href': 'https://www.courtlistener.com/docket/2/'},
                {'title': 'Home', 'href': 'https://www.courtlistener.com/'}]
        opinions = await self.run_search({'query': 'test', 'source': 'courtlistener'}, rows)
        dockets = await self.run_search({'query': 'test', 'source': 'recap'}, rows)
        self.assertEqual(opinions['result_count'], 1)
        self.assertIn('/opinion/', opinions['results'][0]['url'])
        self.assertEqual(dockets['result_count'], 1)
        self.assertIn('/docket/', dockets['results'][0]['url'])

    async def test_engine_failure_is_not_empty_success(self):
        result = await self.run_search({'query': 'test', 'source': 'courtlistener'}, error=RuntimeError('offline'))
        self.assertEqual(result['status'], 'incomplete_search')
        self.assertEqual(result['sources'][0]['status'], 'unavailable')

    async def test_invalid_query_and_limit(self):
        for args in ({'query': ''}, {'query': 'x' * 301}, {'query': 'x', 'limit': 20},
                     {'query': 'x', 'limit': 2.5}, {'query': 'x', 'limit': True},
                     {'query': 'x', 'limit': None}):
            self.assertEqual((await self.run_search(args))['status'], 'invalid_request')

    async def test_discovery_only_accepts_government_hosts(self):
        result = await self.run_search({'query': 'parcel search', 'category': 'property', 'state': 'PA', 'county': 'Allegheny'}, [
            {'title': 'Assessor', 'href': 'https://www.alleghenycounty.us/real-estate'},
            {'title': 'Broker', 'href': 'https://example.com/records'},
        ])
        self.assertEqual(result['result_count'], 1)
        self.assertEqual(result['sources'][0]['method'], 'government_source_discovery')

    async def test_api_normalization_and_token_redaction(self):
        requests = []
        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={'count': 2, 'next': 'next-page', 'results': [{
                'caseName': 'Brown v. Board', 'court': 'Supreme Court', 'court_id': 'scotus',
                'docketNumber': '1', 'dateFiled': '1954-05-17', 'absolute_url': '/opinion/1/brown/',
                'opinions': [{'snippet': '<mark>Equal</mark> protection'}],
            }]})
        factory = httpx.AsyncClient
        with patch.dict('os.environ', {'COURTLISTENER_API_TOKEN': 'private-test-token'}), \
             patch.object(records.httpx, 'AsyncClient', side_effect=lambda **kw: factory(transport=httpx.MockTransport(handle), **kw)):
            output = await records.search_public_records({'query': 'Brown', 'source': 'courtlistener'}, None)
        result = json.loads(output)
        self.assertNotIn('private-test-token', output)
        self.assertEqual(requests[0].headers['Authorization'], 'Token private-test-token')
        self.assertEqual(requests[0].url.params['type'], 'o')
        self.assertEqual(result['results'][0]['filed'], '1954-05-17')
        self.assertEqual(result['results'][0]['snippet'], 'Equal protection')
        self.assertTrue(result['sources'][0]['more_available'])

    async def test_api_auth_failure_falls_back_without_leaking_token(self):
        factory = httpx.AsyncClient
        with patch.dict('os.environ', {'COURTLISTENER_API_TOKEN': 'private-test-token'}), \
             patch.object(records.httpx, 'AsyncClient', side_effect=lambda **kw: factory(transport=httpx.MockTransport(lambda req: httpx.Response(401)), **kw)), \
             patch.object(records.web, '_search', return_value=[]):
            output = await records.search_public_records({'query': 'Brown', 'source': 'recap'}, None)
        result = json.loads(output)
        self.assertNotIn('private-test-token', output)
        self.assertEqual(result['sources'][0]['api_http_status'], 401)
        self.assertEqual(result['sources'][0]['method'], 'web_index')

    async def test_api_redirect_does_not_forward_credentials(self):
        requests = []
        def handle(request):
            requests.append(request)
            return httpx.Response(302, headers={'Location': 'https://evil.test/'})
        factory = httpx.AsyncClient
        with patch.object(records.httpx, 'AsyncClient', side_effect=lambda **kw: factory(transport=httpx.MockTransport(handle), **kw)):
            result = await records._courtlistener(SOURCES[0], 'Brown', '', '', 'secret', 3)
        self.assertEqual(len(requests), 1)
        self.assertEqual(result['http_status'], 302)

    async def test_read_failures_and_pagination(self):
        with patch.object(records.web, 'read_page', new=AsyncMock(return_value='PDF needs manual viewing')):
            result = json.loads(await records.read_public_record({'url': 'https://example.gov/file.pdf'}, None))
            self.assertEqual(result['status'], 'not_read')
        with patch.object(records.web, 'read_page', new=AsyncMock(return_value='[Web page: https://example.gov/]\ntext')) as reader:
            result = json.loads(await records.read_public_record({'url': 'https://example.gov/', 'start': 6000}, None))
            reader.assert_awaited_once_with('https://example.gov/', 6000)
            self.assertEqual(result['status'], 'page_read')


if __name__ == '__main__':
    unittest.main()
