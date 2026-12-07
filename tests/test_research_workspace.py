"""Offline research integration checks: persistence, jobs, watches and providers."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app import osint, toolkit
from app.memory import Memory
from app.research import ResearchStore, _stores, store
from plugins import research


def unpack(text):
    return json.loads(text.split("\n", 1)[1])


class ResearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        # Keep the PC's real %LOCALAPPDATA%\waifu\*.key files out of these tests.
        home = patch("app.lookups.common.HOME", Path(self.folder.name) / "keys")
        home.start()
        self.addCleanup(home.stop)
        self.ctx =SimpleNamespace(data_dir=Path(self.folder.name), cfg={}, say=AsyncMock(return_value=False), tell_page=AsyncMock())
        self.db = store(self.ctx)
        self.case = self.db.put("investigation", {"title": "Example investigation", "status": "open"})

    async def asyncTearDown(self):
        for task in list(research._active.values()):
            task.cancel()
        await asyncio.gather(*research._active.values(), return_exceptions=True)
        research._active.clear()
        key = str(self.ctx.data_dir / "research.db")
        _stores.pop(key).close()
        self.folder.cleanup()

    def result(self, provider="internetdb", data=None, status="ok"):
        return {"provider": provider, "target": "8.8.8.8", "status": status,
                "retrieved_at": "2026-11-26T00:00:00Z", "data": data, "source_url": "https://example.com/report"}

    async def test_store_persistence_full_text_and_scope(self):
        other = self.db.put("investigation", {"title": "Other"})
        item = self.db.put("evidence", {"title": "Registrar record", "excerpt": "Exact source evidence", "confidence": "candidate"}, self.case["id"])
        self.db.put("note", {"title": "Registrar in another case"}, other["id"])
        found = self.db.search('registrar " OR *', self.case["id"])
        self.assertEqual([r["id"] for r in found], [item["id"]])
        reopened = ResearchStore(self.ctx.data_dir / "research.db")
        try:
            self.assertEqual(reopened.get(item["id"])["excerpt"], "Exact source evidence")
        finally:
            reopened.close()

    async def test_relationships_require_evidence_and_same_case(self):
        case = self.case["id"]
        one = self.db.put("entity", {"title": "Account one"}, case)
        two = self.db.put("entity", {"title": "Account two"}, case)
        args = {"investigation": case, "kind": "relationship", "title": "Possible association", "from_id": one["id"], "to_id": two["id"]}
        with self.assertRaises(ValueError):
            research.investigation_item(args, self.ctx)
        evidence = self.db.put("evidence", {"title": "Source"}, case)
        created = unpack(research.investigation_item(dict(args, evidence_id=evidence["id"]), self.ctx))
        self.assertEqual(created["confidence"], "candidate")
        self.assertNotEqual(one["id"], two["id"])
        with self.assertRaises(ValueError):
            research.investigation_item({"investigation": case, "kind": "evidence", "title": "Bad source", "source_url": "javascript:alert(1)"}, self.ctx)

    async def test_provider_setup_and_invalid_targets_do_not_query(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(osint, "request_json", AsyncMock()) as request:
            missing = await osint.lookup(self.ctx, "virustotal", "example.com")
            self.assertEqual(missing["status"], "needs_setup")
            for provider, target in (("internetdb", "127.0.0.1"), ("internetdb", "::ffff:192.168.1.1"), ("virustotal", "http://user:pass@example.com")):
                with self.assertRaises(ValueError):
                    await osint.lookup(self.ctx, provider, target)
            request.assert_not_awaited()

    async def test_virus_total_url_report_is_get_only_and_has_provenance(self):
        self.ctx.cfg["virustotal_api_key"] = "private-test-key"
        with patch.object(osint, "request_json", AsyncMock(return_value={"data": {"attributes": {"last_analysis_stats": {"malicious": 1}}}})) as request:
            result = await osint.lookup(self.ctx, "virustotal", "https://example.com/path?a=b")
            self.assertIn("/api/v3/urls/", request.call_args.args[0])
            self.assertEqual(result["data"]["last_analysis_stats"]["malicious"], 1)
            self.assertNotIn("private-test-key", json.dumps(result))
            self.assertIn("source_url", result)

    async def test_urlscan_internetdb_and_hibp_normalization(self):
        with patch.object(osint, "request_json", AsyncMock(return_value={"results": [{"_id": "scan-1", "page": {"domain": "example.com"}, "task": {"time": "now"}}]})):
            result = await osint.lookup(self.ctx, "urlscan", "example.com")
            self.assertEqual(result["data"][0]["id"], "scan-1")
        with patch.object(osint, "request_json", AsyncMock(return_value=None)):
            self.assertEqual((await osint.lookup(self.ctx, "internetdb", "8.8.8.8"))["status"], "not_found")
            self.ctx.cfg["hibp_api_key"] = "test"
            result = await osint.lookup(self.ctx, "hibp", "me@example.com")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["data"], [])

    async def test_shodan_host_and_domain_keep_key_out_of_results(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(osint, "request_json", AsyncMock()) as request:
            self.assertEqual((await osint.lookup(self.ctx, "shodan", "8.8.8.8"))["status"], "needs_setup")
            request.assert_not_awaited()
        self.ctx.cfg["shodan_api_key"] = "private-shodan-key"
        host = {"ip_str": "8.8.8.8", "org": "Google", "ports": [53, 443], "vulns": ["CVE-2", "CVE-1"], "last_update": "t1",
                "data": [{"port": 443, "transport": "tcp", "product": "nginx", "timestamp": "t1", "http": {"title": "Hi"},
                          "_shodan": {"module": "https"}, "vulns": {"CVE-1": {}}, "raw": "x" * 5000}]}
        with patch.object(osint, "request_json", AsyncMock(return_value=host)) as request:
            result = await osint.lookup(self.ctx, "shodan", "8.8.8.8")
        self.assertEqual(request.call_args.args[0], "https://api.shodan.io/shodan/host/8.8.8.8")
        self.assertEqual(result["data"]["vulns"], ["CVE-1", "CVE-2"])
        self.assertEqual(result["data"]["services"][0], {"port": 443, "transport": "tcp", "product": "nginx", "module": "https",
                                                         "seen": "t1", "http_title": "Hi", "vulns": ["CVE-1"]})
        self.assertEqual(result["source_url"], "https://www.shodan.io/host/8.8.8.8")
        self.assertNotIn("private-shodan-key", json.dumps(result))
        # A rescan alone is not a change for a watch.
        later = dict(result, data=dict(result["data"], last_update="t2", services=[dict(result["data"]["services"][0], seen="t2")]))
        self.assertEqual(research.snapshot(result), research.snapshot(later))
        dns = {"domain": "example.com", "subdomains": ["www"], "data": [{"subdomain": "www", "type": "A", "value": "1.2.3.4", "last_seen": "t"}]}
        with patch.object(osint, "request_json", AsyncMock(return_value=dns)) as request:
            result = await osint.lookup(self.ctx, "shodan", "Example.com")
        self.assertIn("/dns/domain/example.com", request.call_args.args[0])
        self.assertEqual(result["data"]["records"][0]["value"], "1.2.3.4")
        with patch.object(osint, "request_json", AsyncMock(return_value=None)):
            self.assertEqual((await osint.lookup(self.ctx, "shodan", "8.8.8.8"))["status"], "not_found")
        self.assertEqual((await osint.lookup(self.ctx, "shodan", "https://example.com/"))["status"], "error")

    async def test_intelx_returns_metadata_only_and_terminates(self):
        self.ctx.cfg["intelx_api_key"] = "private-intelx-key"
        record = {"systemid": "abc-1", "name": "combo.txt", "date": "2024-01-01", "bucketh": "Leaks", "mediah": "Text",
                  "size": 10, "storageid": "s", "keyvalues": [{"password": "hunter2"}]}
        calls = []
        async def fake(url, headers=None, params=None, method="GET", body=None):
            calls.append((method, url, headers, params, body))
            if url.endswith("/intelligent/search"):
                return {"id": "search-1", "status": 0}
            if url.endswith("/result"):
                return {"records": [record] if len([c for c in calls if c[1].endswith("/result")]) == 2 else [], "status": 3 if len(calls) < 3 else 1}
            return None
        with patch.object(osint, "request_json", fake), patch.object(osint.asyncio, "sleep", AsyncMock()):
            result = await osint.lookup(self.ctx, "intelx", "Someone@Example.com")
        self.assertEqual(result["target_type"], "email")
        self.assertEqual(calls[0][:2], ("POST", "https://free.intelx.io/intelligent/search"))
        self.assertEqual(calls[0][4]["term"], "Someone@example.com")
        self.assertEqual(calls[0][2], {"x-key": "private-intelx-key"})
        self.assertTrue(calls[-1][1].endswith("/intelligent/search/terminate"))
        self.assertEqual(result["data"], [{"name": "combo.txt", "date": "2024-01-01", "added": None, "bucket": "Leaks",
                                           "media": "Text", "size": 10, "xscore": None, "report": "https://intelx.io/?did=abc-1"}])
        self.assertNotIn("hunter2", json.dumps(result))
        self.assertNotIn("private-intelx-key", json.dumps(result))
        self.assertFalse(any("/file/" in c[1] for c in calls))
        empty = AsyncMock(side_effect=[{"id": "s", "status": 0}, {"records": [], "status": 1}, None])
        with patch.object(osint, "request_json", empty):
            self.assertEqual((await osint.lookup(self.ctx, "intelx", "example.com"))["status"], "not_found")
        self.ctx.cfg["intelx_api_url"] = "https://evil.example.com"
        with patch.object(osint, "request_json", AsyncMock()) as request:
            self.assertEqual((await osint.lookup(self.ctx, "intelx", "example.com"))["status"], "error")
            request.assert_not_awaited()
        self.assertIn("Intelligence X", research.sensitive({"provider": "intelx", "target": "example.com"}, self.ctx))
        self.assertIn("Intelligence X", research.job_risk({"target_type": "domain", "providers": "intelx"}, self.ctx))
        self.assertEqual([s["provider"] for s in research.plan("me@example.com", "email", "intelx,hibp")], ["intelx", "hibp"])

    async def test_provider_limits_and_errors_never_become_clean_results(self):
        def response(request):
            return httpx.Response(429, json={"message": "secret test key"})
        original = httpx.AsyncClient
        with patch.object(osint.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(response), **kw)):
            result = await osint.lookup(self.ctx, "internetdb", "8.8.8.8")
        self.assertEqual(result["status"], "error")
        self.assertIn("rate limit", result["detail"])
        self.assertNotIn("secret test key", json.dumps(result))
        with patch.object(osint, "request_json", AsyncMock(return_value={"unexpected": True})):
            for provider in ("internetdb", "urlscan"):
                result = await osint.lookup(self.ctx, provider, "8.8.8.8")
                self.assertEqual(result["status"], "error")

    async def test_job_persists_sources_and_resume_retries_only_failures(self):
        args = {"investigation": self.case["id"], "target": "8.8.8.8", "target_type": "ip", "providers": "internetdb,virustotal"}
        job = research.enqueue(self.ctx, args)
        with patch.object(research, "perform", AsyncMock(side_effect=[self.result(), self.result("virustotal", status="needs_setup")])):
            await research.run_job(self.ctx, job)
        saved = self.db.get(job["id"])
        self.assertEqual(saved["status"], "partial")
        self.assertEqual(len(self.db.list("evidence", self.case["id"])), 2)
        resumed = unpack(await research.research_job({"action": "resume", "job_id": job["id"]}, self.ctx))
        self.assertEqual([s["status"] for s in resumed["steps"]], ["done", "pending"])
        with patch.object(research, "perform", AsyncMock(return_value=self.result("virustotal"))) as perform:
            await research.run_job(self.ctx, resumed)
            perform.assert_awaited_once()
        self.assertEqual(self.db.get(job["id"])["status"], "completed")
        self.assertEqual(len(self.db.list("evidence", self.case["id"])), 2)

    async def test_cancel_running_job_does_not_save_partial_result(self):
        job = research.enqueue(self.ctx, {"investigation": self.case["id"], "target": "8.8.8.8", "target_type": "ip", "providers": "internetdb"})
        began = asyncio.Event()
        async def pending(*args):
            began.set()
            await asyncio.Event().wait()
        with patch.object(research, "perform", pending):
            task = asyncio.create_task(research.run_job(self.ctx, job))
            research._active[job["id"]] = task
            await began.wait()
            await research.research_job({"action": "cancel", "job_id": job["id"]}, self.ctx)
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.db.get(job["id"])["status"], "cancelled")
        self.assertEqual(self.db.list("evidence", self.case["id"]), [])

    async def test_watch_baseline_survives_failure_and_alerts_only_on_changes(self):
        watch = unpack(await research.research_watch({"action": "create", "investigation": self.case["id"], "target": "8.8.8.8", "target_type": "ip", "provider": "internetdb"}, self.ctx))
        job = {"watch_id": watch["id"]}
        research.watch_result(self.ctx, job, self.result(data={"ports": [80]}))
        research.watch_result(self.ctx, job, self.result(status="error"))
        self.assertEqual(self.db.get(watch["id"])["baseline"], {"ports": [80]})
        self.assertEqual(self.db.list("alert"), [])
        research.watch_result(self.ctx, job, self.result(data={"ports": [443, 80]}))
        alerts = self.db.list("alert")
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["diff"]["ports"]["before"], [80])
        research.watch_result(self.ctx, job, self.result(data={"ports": [80, 443]}))
        self.assertEqual(len(self.db.list("alert")), 1)

    async def test_disabled_tool_and_approval_override_block_background_bypass(self):
        args = {"investigation": self.case["id"], "target": "8.8.8.8", "target_type": "ip", "providers": "internetdb"}
        self.ctx.cfg["tool_approval"] = {"osint_lookup": "always"}
        with self.assertRaises(ValueError):
            research.enqueue(self.ctx, args)
        self.assertTrue(research.job_risk({"target_type": "email"}, self.ctx))

    async def test_optional_embeddings_fail_without_losing_full_text(self):
        self.db.put("note", {"title": "Registrar", "excerpt": "Useful source"}, self.case["id"])
        self.ctx.cfg["research_embedding_model"] = "example"
        self.ctx.cfg["research_embedding_url"] = "https://external.example"
        with patch.object(httpx, "AsyncClient", side_effect=AssertionError("Must remain local")):
            result = unpack(await research.search_research({"query": "Registrar", "semantic": True}, self.ctx))
        self.assertEqual(len(result["full_text"]), 1)
        self.assertIn("local", result["semantic_status"])

    async def test_local_semantic_cache_and_similarity(self):
        self.db.put("note", {"title": "A domain registration"}, self.case["id"])
        self.ctx.cfg["research_embedding_model"] = "example"
        requests = []
        def response(request):
            body = json.loads(request.content)
            requests.append(body["input"])
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0] for _ in body["input"]]})
        original = httpx.AsyncClient
        with patch.object(research.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(response), **kw)):
            first, _ = await research.semantic_search(self.ctx, "registrar", self.case["id"])
            second, _ = await research.semantic_search(self.ctx, "registrar", self.case["id"])
        self.assertEqual(first[0]["semantic_score"], 1.0)
        self.assertEqual(second[0]["id"], first[0]["id"])
        self.assertEqual(len(requests), 3)  # evidence batch once, query twice

    async def test_briefing_waits_for_delivery_without_refetching(self):
        today = research.datetime.now().strftime("%Y-%m-%d")
        research.briefing_schedule({"enabled": True, "at": "00:00"}, self.ctx)
        with patch.object(research, "briefing_data", AsyncMock(return_value={"sources": {"news": "unavailable"}})) as prepare:
            await research.tick(self.ctx)
            await research.tick(self.ctx)
            prepare.assert_awaited_once()
        self.assertEqual(self.db.list("briefing")[0]["status"], "pending")
        self.ctx.say.return_value = True
        await research.tick(self.ctx)
        self.assertEqual(self.db.list("briefing")[0]["status"], "delivered")
        self.assertEqual(self.db.get("daily_briefing_schedule")["last_date"], today)

    async def test_sherlock_helper_is_used_instead_of_queue_receipt(self):
        from plugins import sherlock  # noqa: F401  (importing it registers sherlock_search)
        entry = toolkit.registry["sherlock_search"]
        helper = AsyncMock(return_value="Sherlock public username search: example.\nReport: sample.txt\n[+] GitHub: https://github.com/example")
        with patch.dict(entry.handler.__globals__, {"await_sherlock": helper}):
            result = await research.perform(self.ctx, {"provider": "sherlock", "target": "example"})
        helper.assert_awaited_once()
        self.assertEqual(result["status"], "ok")
        self.assertIn("github.com/example", result["data"])

    async def test_restart_requeues_running_job_and_retains_completed_steps(self):
        job = research.enqueue(self.ctx, {"investigation": self.case["id"], "target": "8.8.8.8", "target_type": "ip", "providers": "internetdb,virustotal"})
        steps = job["steps"]
        steps[0].update(status="done", outcome="ok")
        steps[1]["status"] = "running"
        self.db.update(job["id"], status="running", steps=steps)
        observed = asyncio.Event()
        async def tick(ctx):
            observed.set()
            await asyncio.Event().wait()
        with patch.object(research, "tick", tick):
            worker = asyncio.create_task(research.research_worker(self.ctx))
            await observed.wait()
            saved = self.db.get(job["id"])
            self.assertEqual(saved["status"], "queued")
            self.assertEqual(saved["steps"][0]["status"], "done")
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_job_rechecks_disabled_sources_when_execution_starts(self):
        job = research.enqueue(self.ctx, {"investigation": self.case["id"], "target": "8.8.8.8", "target_type": "ip", "providers": "internetdb"})
        self.ctx.cfg["disabled_tools"] = ["osint_lookup"]
        with patch.object(osint, "lookup", AsyncMock()) as lookup:
            await research.run_job(self.ctx, job)
            lookup.assert_not_awaited()
        self.assertEqual(self.db.get(job["id"])["status"], "partial")


class MemorySearchTests(unittest.TestCase):
    def test_existing_history_is_indexed_and_new_messages_are_searchable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.db"
            memory = Memory(path)
            memory.add_message({"role": "user", "content": "We investigated a registrar yesterday."})
            self.assertEqual(len(memory.search("registrar")), 1)
            memory.db.close()
            reopened = Memory(path)
            reopened.add_message({"role": "assistant", "content": "Another research finding."})
            self.assertEqual(len(reopened.search('research OR " *')), 1)
            self.assertEqual(len(reopened.search("registrar")), 1)
            reopened.db.close()


if __name__ == "__main__":
    unittest.main()
