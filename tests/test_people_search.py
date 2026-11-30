import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app import toolkit
from plugins import people_search as people

spec = importlib.util.spec_from_file_location('nova_people_lookup_test', Path(__file__).resolve().parents[1] / 'discord' / 'lookup.py')
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)


class PeopleSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_matches_deduplicate_and_reject_impostors(self):
        rows = [
            {'title': 'A profile', 'href': 'https://www.idcrawl.com/a', 'body': 'Unverified'},
            {'title': 'Duplicate', 'href': 'https://www.idcrawl.com/a#other'},
            {'title': 'Wrong host', 'href': 'https://idcrawl.com.evil.test/a'},
            {'title': 'Credentials', 'href': 'https://user@idcrawl.com/a'},
        ]
        with patch.object(people.web, '_search', return_value=rows) as search:
            data = json.loads(await people.search_people({'query': 'Example site:evil.test', 'source': 'idcrawl'}, None))
        self.assertEqual(data['result_count'], 1)
        self.assertEqual(data['results'][0]['source_id'], 'idcrawl')
        self.assertNotIn('evil.test', search.call_args.args[0])
        self.assertIn('site:idcrawl.com', search.call_args.args[0])
        self.assertIn('page not read', data['results'][0]['evidence'])

    async def test_empty_failed_and_partial_searches_are_distinguished(self):
        with patch.object(people.web, '_search', return_value=[]):
            data = json.loads(await people.search_people({'query': 'Example'}, None))
        self.assertEqual(data['status'], 'no_indexed_results')
        self.assertIn('not proof', data['coverage_note'])
        with patch.object(people.web, '_search', side_effect=RuntimeError('private details')):
            data = json.loads(await people.search_people({'query': 'Example'}, None))
        self.assertEqual(data['status'], 'incomplete_search')
        self.assertNotIn('private details', json.dumps(data))
        async def partial(query, limit, domains):
            if 'idcrawl.com' in domains:
                return {'status': 'results', 'results': [{'url': 'https://idcrawl.com/a'}]}
            return {'status': 'unavailable', 'results': []}
        with patch.object(people, 'indexed', side_effect=partial):
            data = json.loads(await people.search_people({'query': 'Example'}, None))
        self.assertEqual(data['status'], 'partial_results')

    async def test_bad_inputs_do_not_search(self):
        with patch.object(people.web, '_search') as search:
            for args in ({'query': ''}, {'query': 'a', 'source': 'unknown'}, {'query': 'a', 'limit': True},
                         {'query': 'a', 'limit': 7}, {'query': 'site:example.com'}):
                data = json.loads(await people.search_people(args, None))
                self.assertEqual(data['status'], 'invalid_request')
            for args in ({'number': '2025550123'}, {'number': 'abc'}, {'number': '+12025550123', 'region': 'XX'},
                         {'number': '911', 'region': 'US'}, {'number': '+12025550123 --hack'}):
                self.assertEqual(json.loads(await people.search_phone(args, None))['status'], 'invalid_request')
            search.assert_not_called()

    async def test_phone_validation_and_web_query(self):
        data = json.loads(people.phone_information({'number': '(202) 555-0123', 'region': 'US'}, None))
        self.assertEqual(data['number']['e164'], '+12025550123')
        self.assertTrue(data['number']['valid'])
        self.assertEqual(data['number']['region'], 'US')
        self.assertIn('not a live', data['number']['method'])
        with patch.object(people.web, '_search', return_value=[]) as search:
            data = json.loads(await people.search_phone({'number': '+442079460018'}, None))
        self.assertIn('"+442079460018"', search.call_args.args[0])
        self.assertEqual(data['status'], 'no_indexed_results')
        self.assertIn('owner', data['coverage_note'])

    async def test_discord_parsing_forwarding_and_output(self):
        self.assertEqual(lookup.people_options('idcrawl', ["O'Connor Boston --limit 2"]),
                         {'query': "O'Connor Boston", 'source': 'idcrawl', 'limit': 2})
        self.assertEqual(lookup.people_options('phone', ['(202) 555-0123 --region US'])['number'], '(202) 555-0123')
        for raw in ('Example --bad 1', 'Example --limit 7', 'Example --source', 'Example --source all --source idcrawl'):
            with self.assertRaises(ValueError):
                lookup.people_options('people', [raw])
        handler = AsyncMock(return_value=people.envelope(status='results', query='Example', result_count=1,
                             results=[{'title': '*fake*', 'url': 'https://idcrawl.com/a', 'snippet': 'A lead'}]))
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(search_people=handler)):
            result = await lookup.LOOKUPS['findmypast'](['Example'])
        self.assertEqual(handler.call_args.args[0], {'query': 'Example', 'source': 'findmypast'})
        self.assertIn('<https://idcrawl.com/a>', result)
        self.assertIn('\\*fake\\*', result)
        self.assertIn('unverified', result)

    def test_directory_and_tools(self):
        data = json.loads(people.people_search_sources({}, None))
        self.assertEqual({s['id'] for s in data['sources']}, {'idcrawl', 'registryfinder', 'findmypast'})
        self.assertIn('gift', data['sources'][1]['name'])
        for name in ('people_search_sources', 'search_people', 'phone_information', 'search_phone'):
            self.assertEqual(toolkit.registry[name].approval, 'safe')


if __name__ == '__main__':
    unittest.main()
