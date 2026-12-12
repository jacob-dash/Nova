"""Spec first, second-model review in rounds, screen checks, the evidence
folder's finish step and the verification ledger (docs/verified-work.md).
The ui_check tests start a real headless Chromium on local fixture pages; no
network. Run alone: python -m unittest tests.test_verified_work"""
import asyncio
import functools
import http.server
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import bot_teams as teams, evidence, ledger, t3, ui_check, workspec
from plugins import bot_teams as plugin

FIXTURES = Path(__file__).parent / "fixtures" / "ui_check"
MODELS = [dict(provider="claudeAgent", label="Claude", slug="claude-opus-5-5", name="Opus 5.5"),
          dict(provider="codex", label="Codex", slug="gpt-6.3-astra", name="GPT 6.3"),
          dict(provider="codex", label="Codex", slug="gpt-6-luna", name="GPT 6")]


def spec(**extra):
    base = dict(goal="Add a CSV export of the price table", rules=["UTF-8 with a header row, not Excel-specific"],
                risk="Do prices with commas survive quoting? Try a price of 1,234.50 first.",
                must_not_break="every row of the table appears in the file exactly once",
                asks=[dict(id="a1", text="Export button downloads prices.csv", check="click it; the file has 3 rows",
                           proof="ui"),
                      dict(id="a2", text="Quotes fields with commas", check="unit test on 1,234.50", proof="test")])
    base.update(extra)
    return base


def finished(text, status="completed"):
    return {"thread": {"status": status, "worktreePath": None}, "messages": [{"role": "assistant", "text": text}]}


class SpecTests(unittest.TestCase):
    def test_validate_normalises_and_adds_must_not_break(self):
        found = workspec.validate(json.dumps(spec()))
        self.assertEqual([a["id"] for a in found["asks"]], ["a1", "a2", "mnb"])
        self.assertEqual(found["asks"][-1]["proof"], "test")
        self.assertEqual(workspec.validate(found), found)      # checking a checked spec changes nothing

    def test_validate_names_what_is_missing(self):
        for broken, word in ((spec(risk=""), "risk"), (spec(rules=[]), "rule"), (spec(asks=[]), "asks"),
                             (spec(asks=[dict(id="a1", text="x", check="y", proof="vibes")]), "proof"),
                             (spec(asks=[dict(id="A 1", text="x", check="y")]), "ids"),
                             (spec(asks=[dict(id="a1", text="x")]), "check")):
            with self.subTest(word=word), self.assertRaisesRegex(ValueError, word):
                workspec.validate(broken)
        with self.assertRaisesRegex(ValueError, "JSON"):
            workspec.validate("{not json")

    def test_render_carries_goal_risk_asks_and_how_to_report(self):
        text = workspec.render(workspec.validate(spec()), "t1", teams.UI_COMMAND)
        for part in ("Goal: Add a CSV export", "Riskiest part", "a2: Quotes fields", "EVIDENCE <ask id>:",
                     "FAILS FIRST mnb:", "-m app.ui_check", "--team t1", "DECISION:"):
            self.assertIn(part, text)

    def test_draft_reads_the_models_json(self):
        answer = "Here you go:\n```json\n" + json.dumps(spec(must_not_break="")) + "\n```"
        complete = AsyncMock(return_value=answer)
        found = asyncio.run(workspec.draft({}, "export prices as csv", "repo", complete=complete))
        self.assertEqual(found["goal"], "Add a CSV export of the price table")
        prompt = complete.await_args.args[1]
        self.assertIn("----- request -----\nexport prices as csv", prompt)
        with self.assertRaises(ValueError):
            asyncio.run(workspec.draft({}, "x", complete=AsyncMock(return_value="I can't")))

    def test_report_lines(self):
        text = ("**EVIDENCE a1:** `npm test` -> 12 passed\n- EVIDENCE mnb: pytest -k rows -> 1 passed\n"
                "FAILS FIRST mnb: dropped the last row -> 1 failed\nDECISION: used csv module because quoting\n"
                "ASK a1: met, the file had 3 rows\nASK a2: not met - no test for commas\n"
                "F1 [Important] app/x.py:4: header missing\nF2 [minor] typo\nF1: fixed (added header)\n"
                "F2: disagree - it is a name\nF3: still open (no)\nF4: accepted")
        self.assertEqual(workspec.evidence_lines(text), {"a1": ["npm test -> 12 passed"], "mnb": ["pytest -k rows -> 1 passed"]})
        self.assertEqual(workspec.fails_first_lines(text), {"mnb": ["dropped the last row -> 1 failed"]})
        self.assertEqual(workspec.decision_lines(text), ["used csv module because quoting"])
        self.assertEqual(workspec.ask_verdicts(text)["a2"][0], "not met")
        self.assertEqual(workspec.findings(text), [(1, "Important", "app/x.py:4: header missing"), (2, "Minor", "typo")])
        self.assertEqual([(n, w) for n, w, _ in workspec.replies(text)],
                         [(1, "fixed"), (2, "disagree"), (3, "still open"), (4, "accept")])


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "repo").mkdir()
        self.db = teams.Teams(self.root)
        for p in (patch.object(t3, "_project_path", side_effect=lambda p: str(self.root / p)),
                  patch.object(t3, "models", return_value=MODELS)):
            p.start()
            self.addCleanup(p.stop)
        teams._checks.clear()
        teams.HOLD["reason"] = ""

    async def settle(self, cfg):
        for _ in range(4):
            await asyncio.gather(*teams._checks.values(), return_exceptions=True)
            await teams.tick(self.db, cfg)


class ReviewTests(Base):
    def test_reviewer_model_choice(self):
        self.assertEqual(teams.reviewer_model({"t3_provider": "claudeAgent"})[:2], ("codex", "gpt-6.3-astra"))
        self.assertEqual(teams.reviewer_model({"t3_provider": "codex"})[:2], ("claudeAgent", "claude-opus-5-5"))
        self.assertEqual(teams.reviewer_model({"bot_team_reviewer": "same"})[:2], ("", ""))
        self.assertEqual(teams.reviewer_model({"bot_team_reviewer": "gpt 6 luna"})[:2], ("codex", "gpt-6-luna"))
        with patch.object(t3, "models", return_value=MODELS[:1]):
            provider, model, why = teams.reviewer_model({"t3_provider": "claudeAgent"})
        self.assertEqual((provider, model), ("", ""))
        self.assertIn("no provider other", why)
        self.assertEqual(teams.review_rounds({}), 2)
        self.assertEqual(teams.review_rounds({"bot_team_review_rounds": 99}), 5)
        self.assertEqual(teams.review_rounds({"bot_team_review_rounds": "x"}), 2)

    async def test_spec_team_full_run_then_finish(self):
        cfg = {"t3_provider": "claudeAgent",
               "bot_team_checks": {"repo": [f'"{sys.executable}" -c "print(42)"']}}
        team = self.db.create("CSV", "repo", "export prices as csv", [dict(id="build", message="Build it")], 1, None,
                              review=True, spec=spec())
        folder = evidence.Folder(self.root, team["id"], create=False)
        self.assertTrue((folder.path / "spec.json").exists())
        self.assertIn("SPEC (written before any code", teams.prompt(team, team["jobs"][0]))
        self.assertIn("ASK <id>: met", team["jobs"][1]["message"])
        self.assertIn("- a2: Quotes fields with commas", team["jobs"][1]["message"])
        builder_1 = ("Done.\nEVIDENCE a1: opened /export -> 3 rows\nEVIDENCE a2: pytest -> 4 passed\n"
                     "EVIDENCE mnb: pytest -k rows -> 1 passed\nFAILS FIRST mnb: skipped last row -> 1 failed\n"
                     "DECISION: wrote the header in English because the table is English")
        review_1 = ("F1 [Important] app/csv.py:9: no BOM handling for Excel users\nF2 [Minor] name\n"
                    "ASK a1: met, 3 rows\nASK a2: met, test covers 1,234.50\nASK mnb: met\n"
                    "REVIEW VERDICT: changes needed")
        builder_2 = builder_1 + "\nF1: disagree, the rule says UTF-8 not Excel-specific\nF2: defer, cosmetic"
        review_2 = "F1: accept, the rule says so\nASK a1: met\nASK a2: met\nASK mnb: met\nREVIEW VERDICT: pass"
        reports = iter([builder_1, review_1, builder_2, review_2])
        threads = iter(["b", "r1", "r2"])
        current = {}
        started, prompts = [], []

        async def start(project, message, cfg, **kw):
            tid = next(threads)
            started.append(kw)
            prompts.append(message)
            return {"threadId": tid}

        async def detail(tid, messages=2):
            if tid not in current:
                current[tid] = next(reports)
            return finished(current[tid])

        async def send(tid, text):
            current.pop(tid, None)   # the thread gets a new turn and a new report
            self.assertIn("F1: fixed", text)
            return "sent"

        with patch.object(t3, "start_job", start), patch.object(t3, "thread_detail", detail), \
                patch.object(t3, "send_to_thread", AsyncMock(side_effect=send)) as sent:
            for _ in range(10):
                await self.settle(cfg)
        found = self.db.get(team["id"])
        self.assertEqual(teams.state(found), "completed", teams.describe(found))
        self.assertEqual(sent.await_count, 1)
        self.assertEqual(started[1]["provider"], "codex")          # the reviewer runs on a second model
        self.assertEqual(started[1]["model"], "gpt-6.3-astra")
        self.assertEqual(started[0].get("model", ""), "")          # the builder on the project default
        self.assertIn("review round 2", prompts[2])                # round 2 sees round 1 and the answers
        self.assertIn("F1: disagree", prompts[2])
        self.assertNotIn("No second model", prompts[1])
        no_model = dict(found["jobs"][1], model="")
        self.assertIn("stranger's seat", teams.prompt(found, no_model))

        result = evidence.finish(folder, found, cfg)
        self.assertFalse(result["ok"])
        self.assertTrue(any("a1" in p and "screen check" in p for p in result["problems"]), result["problems"])
        self.assertFalse((folder.path / "REPORT.md").exists())   # refused: nothing written

        def fake_run(url, sizes, out_dir):
            Path(out_dir).mkdir(parents=True)
            return dict(url=url, sizes=[{}] * 12, broken=0, weak=1, checked=40, broken_sizes=[], weak_sizes=["phone"])
        folder.ui_check(url="http://127.0.0.1:5173/", sizes=None, ask="a1", by="test", run=fake_run)
        result = evidence.finish(folder, found, cfg)
        self.assertTrue(result["ok"], result["problems"])
        report = (folder.path / "REPORT.md").read_text(encoding="utf-8")
        for part in ("Asks: 3 of 3 closed", "Nova's check passed", "ui_check: 12 sizes, 0 broken",
                     "fails first: skipped last row", "codex gpt-6.3-astra", "F1 [Important]", "-> resolved"):
            self.assertIn(part, report)
        decisions = (folder.path / "DECISIONS.md").read_text(encoding="utf-8")
        self.assertIn("reviewer model: codex gpt-6.3-astra", decisions)
        self.assertIn("wrote the header in English", decisions)
        self.assertIn("review round 1", decisions)

    async def test_finish_refusals_and_waivers(self):
        s = spec(asks=[dict(id="a1", text="Looks right", check="owner looks", proof="manual"),
                       dict(id="a2", text="Works", check="reviewer reads", proof="review")])
        team = self.db.create("T", "repo", "do it", [dict(id="one", message="x")], 1, None, review=True, spec=s)
        for job in team["jobs"]:
            job["state"] = "completed"
        folder = evidence.Folder(self.root, team["id"])
        folder.job_report(team, team["jobs"][0], "EVIDENCE a2: ran it -> ok\nEVIDENCE mnb: test -> pass")
        folder.job_report(team, team["jobs"][1], "F1 [Critical] x.py:1: data loss\nASK a2: not met, crashes\n"
                                                 "ASK mnb: met\nREVIEW VERDICT: changes needed")
        problems = "\n".join(evidence.finish(folder, team, {})["problems"])
        self.assertIn("a1 has no proof yet: needs the owner to look", problems)
        self.assertIn("reviewer says it is not met", problems)
        self.assertIn("no FAILS FIRST line", problems)
        self.assertIn("review-one F1 [Critical] is still open", problems)
        with self.assertRaises(ValueError):
            folder.waive("ask:a1", "ok")                        # too short
        with self.assertRaises(ValueError):
            folder.waive("anything:a1", "a long enough reason here")
        for target in ("ask:a1", "ask:a2", "ask:mnb", "finding:review-one:F1"):
            folder.waive(target, "the owner checked it by hand on the phone")
        result = evidence.finish(folder, team, {})
        self.assertTrue(result["ok"], result["problems"])
        self.assertTrue(any("waived" in w for w in result["weak"]))
        self.assertIn("waived ask:a1", (folder.path / "DECISIONS.md").read_text(encoding="utf-8"))

    async def test_a_team_without_spec_needs_independent_proof(self):
        team = self.db.create("T", "repo", "do it", [dict(id="one", message="x")], 1, None)
        team["jobs"][0]["state"] = "completed"
        folder = evidence.Folder(self.root, team["id"])
        folder.job_report(team, team["jobs"][0], "Done\n## Evidence\nnpm test -> ok")
        self.assertIn("nothing independent", "\n".join(evidence.finish(folder, team, {})["problems"]))
        folder.check_result(team["jobs"][0], True, "passed: npm test")
        self.assertTrue(evidence.finish(folder, team, {})["ok"])

    async def test_tool_drafts_a_spec_when_none_is_given(self):
        ctx = SimpleNamespace(data_dir=self.root, cfg={}, origin=None)
        args = dict(title="T", project="repo", request="export prices", plan_json=json.dumps([dict(id="one", message="x")]))
        with patch.object(workspec, "draft", AsyncMock(return_value=workspec.validate(spec()))):
            out = json.loads((await plugin.t3_team_start(args, ctx)).split("\n")[0])
        team = self.db.get(out["id"])
        self.assertEqual(team["spec"]["goal"], spec()["goal"])
        self.assertIn("drafted by the chat model", (evidence.Folder(self.root, team["id"]).path / "decisions.jsonl").read_text())
        with patch.object(workspec, "draft", AsyncMock(side_effect=ValueError("no JSON"))), \
                self.assertRaisesRegex(ValueError, "none could be drafted"):
            await plugin.t3_team_start(args, ctx)
        with self.assertRaisesRegex(ValueError, "risk"):
            await plugin.t3_team_start(dict(args, spec_json=json.dumps(spec(risk=""))), ctx)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        (self.repo / "src").mkdir()
        (self.repo / "src" / "split.py").write_bytes(b"def split(t, n):\r\n    return t // n\r\n")

    def add(self, command=None):
        command = command or f'"{sys.executable}" -c "import sys; sys.exit(0)"'
        ledger.add(self.repo, "split-even", "invariant", "shares add up to the total", "src/*.py", command)

    def test_lifecycle_and_staleness(self):
        self.add()
        self.assertEqual(ledger.status(self.repo)[0]["status"], "unchecked")
        with self.assertRaisesRegex(ValueError, "not passed"):
            ledger.sync(self.repo, "split-even", "read the split code")
        self.assertEqual(ledger.run(self.repo, yes=True, echo=lambda *_: None), [("split-even", "pass")])
        self.assertEqual(ledger.status(self.repo)[0]["status"], "unchecked")   # run alone does not bless the code
        ledger.sync(self.repo, "split-even", "read the split code")
        self.assertEqual(ledger.status(self.repo)[0]["status"], "holds")
        # the same code checked out with LF hashes the same
        (self.repo / "src" / "split.py").write_bytes(b"def split(t, n):\n    return t // n\n")
        self.assertEqual(ledger.status(self.repo)[0]["status"], "holds")
        (self.repo / "src" / "split.py").write_bytes(b"def split(t, n):\n    return round(t / n)\n")
        row = ledger.status(self.repo)[0]
        self.assertEqual((row["status"], row["why"]), ("stale", "the covered code changed after the last sync"))
        (self.repo / "src" / "split.py").unlink()
        self.assertEqual(ledger.status(self.repo)[0]["why"], "a covered file is missing")
        hist = (self.repo / "verify" / "history.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual([line.split("\t")[2] for line in hist[1:]], ["add", "run", "sync"])

    def test_failing_check_is_broken_and_paths_stay_inside(self):
        self.add(f'"{sys.executable}" -c "import sys; sys.exit(3)"')
        ledger.run(self.repo, yes=True, echo=lambda *_: None)
        self.assertEqual(ledger.status(self.repo)[0]["status"], "broken")
        with self.assertRaisesRegex(ValueError, "inside the repo"):
            ledger.add(self.repo, "x", "test", "p", "../outside/*.py", "true")
        with self.assertRaisesRegex(ValueError, "matches no file"):
            ledger.add(self.repo, "y", "test", "p", "nothing/*.py", "true")
        with self.assertRaisesRegex(ValueError, "note"):
            ledger.add(self.repo, "z", "waived", "layout", "src/*.py", "")

    def test_run_refuses_an_uncommitted_ledger(self):
        self.add()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        with self.assertRaisesRegex(ValueError, "not committed"):
            ledger.run(self.repo, echo=lambda *_: None)

    def test_finish_refuses_while_a_row_does_not_hold(self):
        root = self.repo / "data"
        with patch.object(t3, "_project_path", side_effect=lambda p: str(self.repo)):
            db = teams.Teams(root)
            team = db.create("T", "repo", "do it", [dict(id="one", message="x")], 1, None)
        team["jobs"][0]["state"] = "completed"
        self.add()
        folder = evidence.Folder(root, team["id"])
        folder.check_result(team["jobs"][0], True, "ok")
        folder.job_report(team, team["jobs"][0], "Evidence\nok")
        problems = evidence.finish(folder, team, {})["problems"]
        self.assertTrue(any("ledger row split-even" in p and "unchecked" in p for p in problems), problems)
        folder.waive("ledger:split-even", "checked by hand, a test lands next week")
        self.assertTrue(evidence.finish(folder, team, {})["ok"])


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class ScreenTests(unittest.TestCase):
    """A real headless Chromium on the fixture pages."""

    def test_only_pages_on_this_pc(self):
        for bad in ("https://example.com/", "http://192.168.4.1/", "ftp://127.0.0.1/", "http://127.0.0.1.nip.io/"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ui_check.local_target(bad)
        self.assertTrue(ui_check.local_target(str(FIXTURES / "good.html")).startswith("file:///"))
        with self.assertRaises(ValueError):
            ui_check.pick_sizes("phone,watch")
        self.assertEqual(len(ui_check.pick_sizes("phones")), 7)

    def test_a_broken_page_is_caught_and_a_good_one_is_clean(self):
        with tempfile.TemporaryDirectory() as out:
            bad = asyncio.run(ui_check.check(str(FIXTURES / "bad.html"), "phone,laptop", out))
            self.assertTrue((Path(out) / "phone.png").stat().st_size > 1000)
            self.assertTrue((Path(out) / "result.json").exists())
        phone = {r["name"]: r for r in bad["sizes"]}["phone"]
        for kind in ("zoomed-out", "sideways-scroll", "spilled-text", "tiny-target", "tiny-text", "broken-image",
                     "console-error", "blocked-outside"):
            self.assertIn(kind, phone["counts"], kind)
        laptop = {r["name"]: r for r in bad["sizes"]}["laptop"]
        self.assertNotIn("sideways-scroll", laptop["counts"])      # 900px fits a laptop
        good = asyncio.run(ui_check.check(str(FIXTURES / "good.html")))
        self.assertEqual((good["broken"], good["weak"], len(good["sizes"])), (0, 0, 12), ui_check.summary(good))

    def test_loopback_server_and_outside_requests(self):
        handler = functools.partial(_Quiet, directory=str(FIXTURES))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/bad.html"
        result = asyncio.run(ui_check.check(url, "phone"))
        counts = result["sizes"][0]["counts"]
        self.assertEqual(result["blocked_outside"], 1)            # fonts.example.com was never fetched
        self.assertIn("failed-request", counts)                    # missing-picture.png answered 404
        self.assertIn("broken-image", counts)


if __name__ == "__main__":
    unittest.main()
