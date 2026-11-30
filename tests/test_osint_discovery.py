"""Offline checks for provider boundaries, provenance and command forwarding."""
import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from plugins import osint_discovery as discovery

spec = importlib.util.spec_from_file_location("discord_discovery_lookup", Path(__file__).resolve().parents[1] / "discord" / "lookup.py")
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)


def unpack(text):
    return json.loads(text.splitlines()[-1])


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_email_discovery_enforces_exact_domain_and_keeps_sources(self):
        rows = [{"href": "https://example.com/contact", "body": "Hi TEAM@example.com team@example.com wrong@sub.example.com wrong@example.com.evil"},
                {"href": "javascript:alert(1)", "body": "bad@example.com"}]
        with patch.object(discovery.web, "_search", return_value=rows) as search:
            data = unpack(await discovery.domain_email_search({"domain": "EXAMPLE.com"}, None))
            self.assertEqual(data["emails"], [{"email": "team@example.com", "sources": ["https://example.com/contact"]}])
            self.assertEqual(search.call_args.args, ('"@example.com"',))
        with patch.object(discovery.web, "_search") as search:
            self.assertEqual(unpack(await discovery.domain_email_search({"domain": "--help"}, None))["status"], "unavailable")
            search.assert_not_called()

    async def test_search_failure_and_empty_are_distinct(self):
        with patch.object(discovery.web, "_search", side_effect=RuntimeError("provider failure")):
            self.assertEqual(unpack(await discovery.domain_email_search({"domain": "example.com"}, None))["status"], "unavailable")
        with patch.object(discovery.web, "_search", return_value=[]):
            self.assertEqual(unpack(await discovery.domain_email_search({"domain": "example.com"}, None))["status"], "no_indexed_matches")

    async def test_dns_sends_only_domain_and_preserves_dns_status(self):
        seen = []
        def respond(request):
            seen.append(str(request.url))
            kind, name = request.url.params["type"], request.url.params["name"]
            if kind == "MX":
                return httpx.Response(200, json={"Status": 0, "Answer": [{"type": 15, "data": "0 ."}]})
            if name.startswith("_dmarc"):
                return httpx.Response(200, json={"Status": 2})
            return httpx.Response(200, json={"Status": 0, "Answer": [{"type": 16, "data": '"v=spf1 -all"'}, {"type": 16, "data": '"unrelated"'}]})
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(discovery.httpx, "AsyncClient", return_value=client):
            data = unpack(await discovery.email_domain_info({"target": "private@example.com"}, None))
        self.assertTrue(all("private" not in url for url in seen))
        self.assertEqual(len(seen), 3)
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["records"]["mx"]["answers"], ["0 ."])
        self.assertEqual(data["records"]["spf"]["answers"], ['"v=spf1 -all"'])

    async def test_invalid_dns_target_does_not_contact_provider(self):
        with patch.object(discovery, "dns_record", AsyncMock()) as dns:
            for target in ("@example.com", "a@b@example.com", "https://example.com", "127.0.0.1"):
                self.assertEqual(unpack(await discovery.email_domain_info({"target": target}, None))["status"], "invalid_input")
            dns.assert_not_awaited()

    async def test_github_links_keep_evidence_and_partial_errors(self):
        with patch.object(discovery, "_api", AsyncMock(side_effect=[
            [{"provider": "mastodon", "url": "https://example.social/@test"}], ValueError("rate limit")])):
            data = unpack(await discovery.github_identity_links({"username": "test"}, None))
        self.assertEqual(data["status"], "partial")
        self.assertIn("social_accounts", data["linked_accounts"][0]["source"])
        self.assertEqual(data["public_gpg_keys"], [])
        with patch.object(discovery, "_api", AsyncMock()) as api:
            self.assertIn("Give one", await discovery.github_identity_links({"username": "--help"}, None))
            api.assert_not_awaited()

    async def test_api_posts_authenticated_without_premium_and_keeps_provenance(self):
        captured = []
        def respond(request):
            captured.append(request)
            return httpx.Response(200, json={"source": "provider", "confidence": "candidate", "warning": "test", "echo": "fake-test-key"})
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.dict(discovery.os.environ, {"OSINT_INDUSTRIES_API_KEY": "fake-test-key"}), patch.object(discovery.httpx, "AsyncClient", return_value=client):
            output = await discovery.osint_industries_lookup({"type": "email", "query": "test@example.com"}, None)
        request = captured[0]
        body = json.loads(request.content)
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://api.osint.industries/v2/request")
        self.assertEqual(request.headers["api-key"], "fake-test-key")
        self.assertEqual(body, {"type": "email", "query": "test@example.com", "timeout": 60, "exact_match": True, "premium": False})
        self.assertNotIn("fake-test-key", output)
        for field in ("source", "confidence", "warning"):
            self.assertIn(field, unpack(output))

    async def test_api_errors_do_not_echo_credentials_or_server_body(self):
        for status, word in ((401, "rejected"), (402, "credits"), (429, "rate limited")):
            client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status, text="fake-test-key")))
            with patch.dict(discovery.os.environ, {"OSINT_INDUSTRIES_API_KEY": "fake-test-key"}), patch.object(discovery.httpx, "AsyncClient", return_value=client):
                output = await discovery.osint_industries_lookup({"type": "username", "query": "test"}, None)
            self.assertIn(word, output)
            self.assertNotIn("fake-test-key", output)
        with patch.object(discovery.httpx, "AsyncClient") as client:
            self.assertIn("Give type", await discovery.osint_industries_lookup({"type": "bad", "query": "x"}, None))
            client.assert_not_called()

    async def test_missing_api_key_is_actionable(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(discovery.os.environ, {"OSINT_INDUSTRIES_API_KEY": "", "LOCALAPPDATA": directory}):
            self.assertIn("not configured", await discovery.osint_industries_lookup({"type": "email", "query": "test@example.com"}, None))

    async def test_paid_oversize_or_malformed_response_is_withheld_without_retry(self):
        for payload, expected in ((b'{invalid', "invalid JSON"), (json.dumps({"data": "x" * 11000}).encode(), "display limit"),
                                  (b'x' * 1_000_001, "1 MB")):
            requests = []
            def respond(request):
                requests.append(request)
                return httpx.Response(200, content=payload)
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            with patch.dict(discovery.os.environ, {"OSINT_INDUSTRIES_API_KEY": "fake-test-key"}), patch.object(discovery.httpx, "AsyncClient", return_value=client):
                output = await discovery.osint_industries_lookup({"type": "email", "query": "test@example.com"}, None)
            self.assertIn(expected, output)
            self.assertEqual(len(requests), 1)

    async def test_discord_does_not_truncate_paid_response_after_pretty_printing(self):
        data = {str(n): {"source": "https://example.com", "confidence": "candidate"} for n in range(125)}
        output = discovery.web.UNTRUSTED + "\n" + json.dumps(data)
        module = SimpleNamespace(osint_industries_lookup=AsyncMock(return_value=output))
        with patch.object(lookup, "plugin", return_value=module):
            forwarded = await lookup.discovery_lookup("osint", ["username", "test"])
        self.assertEqual(json.loads(forwarded), data)

    async def test_harvester_rejects_flags_and_builds_bounded_passive_argv(self):
        with tempfile.TemporaryDirectory() as directory:
            ctx = SimpleNamespace(data_dir=Path(directory), cfg={"theharvester_command": ["C:/Tools/theHarvester.exe"]})
            with patch.object(discovery, "run_harvester", AsyncMock(return_value=(0, "found"))) as runner:
                for options in ({"domain": "--help"}, {"domain": "example.com", "sources": "crtsh,--screenshot"}):
                    await discovery.harvest_domain(options, ctx)
                runner.assert_not_awaited()
                data = unpack(await discovery.harvest_domain({"domain": "example.com"}, ctx))
                argv = runner.call_args.args[0]
                self.assertEqual(argv[:7], ["C:/Tools/theHarvester.exe", "-d", "example.com", "-b", "crtsh,certspotter", "-l", "100"])
                self.assertEqual(data["status"], "completed")
                self.assertTrue(Path(data["report_directory"]).is_relative_to(Path(directory)))
            with patch.object(discovery, "run_harvester", AsyncMock(return_value=("timeout", "partial"))):
                self.assertEqual(unpack(await discovery.harvest_domain({"domain": "example.com"}, ctx))["status"], "incomplete")

    async def test_harvester_process_output_is_capped(self):
        with tempfile.TemporaryDirectory() as directory:
            code, output = await discovery.run_harvester([sys.executable, "-c", "print('x' * 25000)"], Path(directory))
        self.assertEqual(code, 0)
        self.assertEqual(len(output), 12000)

    async def test_discord_dispatch_uses_same_handlers(self):
        module = SimpleNamespace(**{name: AsyncMock(return_value='{"status":"ok"}') for name in
            ("domain_email_search", "email_domain_info", "github_identity_links", "harvest_domain", "osint_industries_lookup")})
        with patch.object(lookup, "plugin", return_value=module):
            for kind, args, tool, expected in (
                ("emails", ["example.com"], "domain_email_search", {"domain": "example.com"}),
                ("emailinfo", ["test@example.com"], "email_domain_info", {"target": "test@example.com"}),
                ("identity", ["test"], "github_identity_links", {"username": "test"}),
                ("harvest", ["example.com", "crtsh"], "harvest_domain", {"domain": "example.com", "sources": "crtsh"}),
                ("osint", ["name", "Example", "Person"], "osint_industries_lookup", {"type": "name", "query": "Example Person"}),
            ):
                self.assertIn('"ok"', await lookup.discovery_lookup(kind, args))
                self.assertEqual(getattr(module, tool).call_args.args[0], expected)
                self.assertIn("Use", await lookup.discovery_lookup(kind, []))

    def test_real_loader_registers_all_tools_without_duplicate_imports(self):
        # Isolate registry state from test imports and load only the relevant plugins.
        script = """from pathlib import Path
from app import toolkit
folder = Path('plugins')
keep = {'osint_discovery', 'domain_tools', 'github_contacts'}
toolkit.load(folder, disabled=[p.stem for p in folder.glob('*.py') if p.stem not in keep])
assert not toolkit.problems, toolkit.problems
assert all(name in toolkit.registry for name in ['find_subdomains', 'github_contact_emails', 'domain_email_search', 'email_domain_info', 'github_identity_links', 'osint_industries_lookup', 'harvest_domain'])
assert toolkit.registry['domain_email_search'].source == 'plugins/osint_discovery.py'
"""
        completed = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
