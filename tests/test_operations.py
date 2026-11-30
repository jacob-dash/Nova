import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from defusedxml.common import DefusedXmlException
from app import operations
from app.research import _stores


class OperationsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctx = SimpleNamespace(cfg={}, data_dir=Path(self.tmp.name))

    def tearDown(self):
        key = str(self.ctx.data_dir / 'research.db')
        if key in _stores: _stores.pop(key).close()
        self.tmp.cleanup()

    async def test_tor_unavailable_never_attempts_network(self):
        from app import tor
        with patch.object(tor, 'ensure', AsyncMock(side_effect=RuntimeError('tor.exe not found.'))),              patch.object(httpx, 'AsyncClient', side_effect=AssertionError('network forbidden')):
            result = await operations.expand_url_remote({'url': 'https://example.com'}, self.ctx)
        self.assertEqual(result['status'], 'needs_setup')
        self.assertIn('no direct fallback', result['detail'])

    async def test_tor_exit_check_must_pass(self):
        from app import tor
        real = httpx.AsyncClient
        seen = []
        def respond(request):
            seen.append(request.url.host)
            return httpx.Response(200, json={'IsTor': False, 'IP': '1.2.3.4'})
        supplied = []
        def client(**kwargs):
            supplied.append(kwargs)
            return real(transport=httpx.MockTransport(respond))
        with patch.object(tor, 'ensure', AsyncMock(return_value='socks5h://127.0.0.1:9152')), patch.object(httpx, 'AsyncClient', client):
            result = await operations.expand_url_remote({'url': 'https://example.com'}, self.ctx)
        self.assertEqual(result['status'], 'error')
        self.assertEqual(seen, ['check.torproject.org'])
        self.assertEqual(supplied[0]['proxy'], 'socks5h://127.0.0.1:9152')

    async def test_proxy_redirects_no_target_dns_no_direct_fallback(self):
        self.ctx.cfg['url_expansion_proxy'] = 'https://proxy.example.com:8443'
        requests = []
        def respond(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={'location': 'https://example.net/end'}) if len(requests) == 1 else httpx.Response(200)
        real = httpx.AsyncClient
        supplied = []
        def client(**kwargs):
            supplied.append(kwargs)
            return real(transport=httpx.MockTransport(respond))
        with patch.object(httpx, 'AsyncClient', client), patch.object(socket, 'getaddrinfo', side_effect=AssertionError('target DNS forbidden')):
            result = await operations.expand_url_remote({'url': 'https://example.com'}, self.ctx)
        self.assertEqual(result['status'], 'observed')
        self.assertEqual(len(result['chain']), 2)
        self.assertEqual(supplied[0]['proxy'], self.ctx.cfg['url_expansion_proxy'])
        self.assertFalse(supplied[0]['trust_env'])
        def offline(request): raise httpx.ConnectError('proxy unavailable')
        with patch.object(httpx, 'AsyncClient', lambda **kwargs: real(transport=httpx.MockTransport(offline))):
            failure = await operations.expand_url_remote({'url': 'https://example.com'}, self.ctx)
        self.assertEqual(failure['status'], 'error')
        self.assertIn('No direct fallback', failure['detail'])

    async def test_proxy_rejects_private_redirect(self):
        self.ctx.cfg['url_expansion_proxy'] = 'https://proxy.example.com'
        real = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kwargs: real(transport=httpx.MockTransport(lambda r: httpx.Response(302, headers={'location':'http://127.0.0.1/'})))):
            with self.assertRaises(ValueError): await operations.expand_url_remote({'url': 'https://example.com'}, self.ctx)

    def test_workbench_is_offline_and_header_presence_is_not_security_verdict(self):
        self.assertEqual(operations.security_workbench({'action':'base64_decode','text':'aGVsbG8='}, self.ctx)['result'], 'hello')
        result = operations.security_workbench({'action':'compare','text':'before','other':'after'},self.ctx)
        self.assertIn('-before', result['result'])
        headers = operations.security_workbench({'action':'headers','text':'Content-Security-Policy: default-src self'}, self.ctx)
        self.assertTrue(headers['checks'][0]['present'])
        self.assertIn('does not prove', headers['detail'])

    def test_burp_dedup_and_reject_external_entities(self):
        xml='<issues><issue><name>Example</name><severity>Low</severity><request>SECRET</request></issue></issues>'
        first=operations.import_burp_report({'xml':xml},self.ctx)
        second=operations.import_burp_report({'xml':xml},self.ctx)
        self.assertEqual(first['findings'][0]['id'], second['findings'][0]['id'])
        self.assertNotIn('SECRET',json.dumps(first))
        with self.assertRaises(DefusedXmlException):
            operations.import_burp_report({'xml':'<!DOCTYPE issues [<!ENTITY secret SYSTEM "file:///secret">]><issues>&secret;</issues>'},self.ctx)

    def test_risk_register_persists_and_resolves(self):
        item=operations.risk_register({'action':'finding','title':'Missing owner','due':'2000-01-01','likelihood':4,'impact':5},self.ctx)
        summary=operations.risk_register({'action':'summary'},self.ctx)
        self.assertEqual(summary['high_risk'],1)
        self.assertEqual(summary['overdue'],1)
        operations.risk_register({'action':'update','item_id':item['id'],'status':'resolved'},self.ctx)
        self.assertEqual(operations.risk_register({'action':'summary'},self.ctx)['open'],0)
        with self.assertRaises(ValueError): operations.risk_register({'action':'finding','title':'Invalid','impact':9},self.ctx)

    def test_discord_import_search_matches_exact_user_id_and_deduplicates(self):
        data=json.dumps({'messages':[{'id':'1','author':{'id':'12345','name':'Example'},'content':'public message'},{'id':'2','author':{'id':'123456','name':'Example'},'content':'different user'}]})
        operations.discord_archive({'action':'import','data':data},self.ctx)
        operations.discord_archive({'action':'import','data':data},self.ctx)
        result=operations.discord_archive({'action':'search','query':'12345'},self.ctx)
        self.assertEqual(len(result['matches']),1)
        self.assertEqual(result['matches'][0]['user_id'],'12345')

    async def test_canary_registration_never_visits_token_and_event_is_local(self):
        with patch.object(httpx,'AsyncClient',side_effect=AssertionError('token visit forbidden')):
            token=await operations.canary_manage({'action':'register','title':'Own document','url':'https://example.com/token'},self.ctx)
            await operations.canary_manage({'action':'event','item_id':token['id'],'notes':'Received alert email'},self.ctx)
            listing=await operations.canary_manage({'action':'list'},self.ctx)
        self.assertEqual(listing['tokens'][0]['triggered_count'],1)
        self.assertEqual(len(listing['events']),1)

    async def test_canary_api_auth_not_persisted(self):
        self.ctx.cfg.update(canary_console='https://example.canary.tools',canary_api_key='secret-key')
        real=httpx.AsyncClient
        def handler(request):
            self.assertEqual(str(request.url),'https://example.canary.tools/api/v1/canarytoken/create')
            self.assertIn(b'auth_token=secret-key',request.content)
            return httpx.Response(200,json={'result':'success','canarytoken':{'canarytoken':'id-1','key':'secret-key','memo':'Own file','kind':'http','url':'https://example.com/token','triggered_count':0}})
        with patch.object(httpx,'AsyncClient',lambda **kwargs:real(transport=httpx.MockTransport(handler))):
            result=await operations.canary_manage({'action':'create','title':'Own file'},self.ctx)
        self.assertEqual(result['saved'],1)
        self.assertNotIn('secret-key',json.dumps(result))

    def test_app_launcher_disallows_script_and_does_not_probe(self):
        with self.assertRaises(ValueError):operations.app_bookmark({'action':'add','title':'Bad','url':'javascript:alert(1)'},self.ctx)
        result=operations.app_bookmark({'action':'add','title':'Local app','url':'http://localhost:8000'},self.ctx)
        self.assertEqual(result['url'],'http://localhost:8000')
