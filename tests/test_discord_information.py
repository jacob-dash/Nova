import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

spec = importlib.util.spec_from_file_location('nova_discord_lookup_test', Path(__file__).resolve().parents[1] / 'discord' / 'lookup.py')
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)


class DiscordInformationTests(unittest.IsolatedAsyncioTestCase):
    async def test_expand_always_goes_through_tor_or_proxy(self):
        handler = AsyncMock(return_value='tor result')
        with patch.object(lookup, 'operations_handler', return_value=handler) as factory:
            self.assertEqual(await lookup.expand(['<https://example.com>']), 'tor result')
            factory.assert_called_with('expandproxy')
            handler.assert_awaited_with(['https://example.com'])

    async def test_ip_forwarding_and_usage(self):
        handler = AsyncMock(return_value='{"ip":"8.8.8.8"}')
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(ip_information=handler)):
            self.assertIn('8.8.8.8', await lookup.ip(['8.8.8.8']))
            self.assertEqual(handler.call_args.args[0], {'ip': '8.8.8.8'})
            await lookup.ip([])
            self.assertEqual(handler.call_args.args[0], {'ip': ''})
            self.assertIn('Use', await lookup.ip(['a', 'b']))
            self.assertEqual(handler.await_count, 2)

    async def test_wireless_context_and_camera_forwarding(self):
        module = SimpleNamespace(wireless_network_info=AsyncMock(return_value='SSID: test'), webcam_information=AsyncMock(return_value='camera'))
        with patch.object(lookup, 'plugin', return_value=module):
            self.assertIn('SSID', await lookup.wifi(['nearby']))
            self.assertEqual(module.wireless_network_info.call_args.args[0], {'nearby': True})
            self.assertIs(lookup.toolkit.ctx.powershell, lookup.local_powershell)
            self.assertIn('Use', await lookup.wifi(['password']))
            self.assertEqual(await lookup.webcam([]), 'camera')
            self.assertIn('Use', await lookup.webcam(['record']))

    async def test_metadata_keeps_path_and_formats_properties(self):
        handler = Mock(return_value='[Local metadata note]\n{"image":{"width":23}}')
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(inspect_file_metadata=handler)):
            result = await lookup.metadata(['C:\\My Photos\\original.jpg'])
            self.assertEqual(handler.call_args.args[0]['path'], 'C:\\My Photos\\original.jpg')
            self.assertIn('"width": 23', result)
            self.assertNotIn('[Local', result)
            self.assertIn('Use', await lookup.metadata([]))

    async def test_github_format_retains_provenance_and_partial_errors(self):
        data = {'emails': [{'email': 'contact@example.com', 'evidence': [{'kind': 'historical commit author', 'source': 'https://github.com/u/r/commit/abc'}]}],
                'excluded_noreply_addresses': 2, 'notes': ['README rate limit; partial results.']}
        handler = AsyncMock(return_value='[untrusted]\n' + json.dumps(data))
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(github_contact_emails=handler)):
            result = await lookup.github(['<https://github.com/u/r>', '--no-commits'])
            self.assertEqual(handler.call_args.args[0], {'url': 'https://github.com/u/r', 'include_commits': False})
            for text in ('contact@example.com', 'historical commit author', '/commit/abc', 'partial results', 'Excluded 2'):
                self.assertIn(text, result)
            self.assertIn('Use', await lookup.github(['url', '--bogus']))

    async def test_empty_and_failure_results_remain_honest(self):
        handler = AsyncMock(side_effect=['{"emails": [], "notes": []}', 'GitHub contact lookup failed: invalid URL'])
        with patch.object(lookup, 'plugin', return_value=SimpleNamespace(github_contact_emails=handler)):
            self.assertIn('not proof', await lookup.github(['https://github.com/u']))
            self.assertIn('failed', await lookup.github(['bad']))


if __name__ == '__main__':
    unittest.main()
