"""Evidence folder and finish step for a team of coding agents.

Each team gets data/evidence/<team id>/, filled as the work happens:

    spec.json, spec.md      the spec the team was given (app/workspec.py)
    jobs/<job>-<n>.md       every report an agent finished with, word for word
    checks/<job>-<n>.txt    output of the project checks Nova ran (bot_team_checks)
    ui/<stamp>-<ask>/       screen-size checks (app/ui_check.py): pictures + result.json
    evidence.jsonl          one line per piece of proof: an agent's EVIDENCE line, a check, a
                            reviewer's ASK verdict, a ui check, a waiver
    findings.jsonl          the reviewer's findings and what the builder and reviewer said to each
    decisions.jsonl         choices made while nobody was asked: the scheduler's (retries, send-backs),
                            the agents' DECISION lines, the owner's (accept, waive)
    team.json               the scheduler's record of the team, copied when finish runs
    REPORT.md, DECISIONS.md, finish.json   written by finish, only from the files above

finish refuses (writes no report, and says why) while a job is not completed,
an ask has no proof, a reviewer finding is still open, or a verification ledger
row in the project (app/ledger.py) does not hold. Each refusal can be cleared
by doing the work, or by the owner waiving that one item with a reason
(team_waive), which is logged as a decision and shown in the report.

What counts as proof for an ask (its "proof" in the spec):
    every ask but manual   the building agent's EVIDENCE line for it, and
    test                   a project check Nova ran on that job passed, or the reviewer said met
    ui                     the latest ui check filed for the ask found nothing broken
    review                 the reviewer said met
    manual                 the owner's confirmation (a waiver whose reason says what they saw)
    mnb (must not break)   also a FAILS FIRST line: the test was seen failing on a planted bug
A reviewer's "not met" for an ask blocks it whatever else was filed.
Agents can write into this folder (they run with full access), so the report
names the source of every piece of proof, and says which were Nova's own runs."""
import json
import re
import time
from pathlib import Path

from app import ledger, workspec

TEAM_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
SERIOUS = {"Critical", "Important"}
MIN_REASON = 15


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


class Folder:
    def __init__(self, data_dir, team_id, create=True):
        if not TEAM_ID.fullmatch(str(team_id)):
            raise ValueError("Unknown team id")
        self.path = Path(data_dir) / "evidence" / str(team_id)
        self.team_id = str(team_id)
        if create:
            self.path.mkdir(parents=True, exist_ok=True)
        elif not self.path.is_dir():
            raise ValueError(f"Team {team_id} has no evidence folder (was it made by Nova's team scheduler?)")

    # ------------------------------------------------------------ writing
    def _append(self, name, item):
        item = {"at": _now(), **item}
        with (self.path / name).open("a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
        return item

    def read(self, name):
        path = self.path / name
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def save(self, rel, text):
        path = self.path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(text), encoding="utf-8")
        return rel

    def add(self, kind, **fields):
        return self._append("evidence.jsonl", dict(kind=kind, **fields))

    def decide(self, decision, why="", by="scheduler"):
        return self._append("decisions.jsonl", dict(by=by, decision=str(decision)[:500], why=str(why)[:500]))

    def start(self, team):
        """A new team: its spec and request, and the first decision."""
        spec = team.get("spec")
        self.save("request.txt", team["request"])
        if spec:
            self.save("spec.json", json.dumps(spec, indent=1, ensure_ascii=False))
            self.save("spec.md", workspec.render(spec, team["id"]))
        self.decide(f"team '{team['title']}' queued with {len(team['jobs'])} jobs",
                    "spec given" if spec else "no spec: the whole request is one ask", by="scheduler")

    def job_report(self, team, job, text):
        """An agent's finished report: keep it, and file what it claims."""
        attempt = len(job.get("attempts", [])) + 1 + job.get("review_rounds", 0) + job.get("check_rounds", 0)
        rel = f"jobs/{job['id']}-{attempt}.md"
        n = 1
        while (self.path / rel).exists():
            n += 1
            rel = f"jobs/{job['id']}-{attempt}-{n}.md"
        self.save(rel, text)
        if job.get("review_of"):
            round_no = job.get("review_rounds", 0) + 1
            for key, (verdict, why) in workspec.ask_verdicts(text).items():
                self.add("review-ask", ask=key, verdict=verdict, why=why, job=job["id"], file=rel, round=round_no)
            for number, severity, body in workspec.findings(text):
                self._append("findings.jsonl", dict(review=job["id"], n=number, event="found", severity=severity,
                                                    text=body, round=round_no, file=rel))
            for number, word, why in workspec.replies(text):
                if word in ("resolved", "still open", "accept"):
                    self._append("findings.jsonl", dict(review=job["id"], n=number, event=f"reviewer:{word}",
                                                        text=why, round=round_no, file=rel))
            verdict = re.findall(r"REVIEW VERDICT:\s*(pass|changes needed)", text, re.I)
            if verdict:
                self.add("review-verdict", verdict=verdict[-1].lower(), job=job["id"], file=rel, round=round_no)
        else:
            for key, claims in workspec.evidence_lines(text).items():
                for claim in claims:
                    self.add("agent", ask=key, claim=claim, job=job["id"], file=rel)
            for key, claims in workspec.fails_first_lines(text).items():
                for claim in claims:
                    self.add("fails-first", ask=key, claim=claim, job=job["id"], file=rel)
            if re.search(r"^\W*evidence\W*$", text, re.I | re.M):
                self.add("agent-heading", job=job["id"], file=rel)
            reviewer = f"review-{job['id']}"
            for number, word, why in workspec.replies(text):
                if word in ("fixed", "disagree", "defer"):
                    self._append("findings.jsonl", dict(review=reviewer, n=number, event=f"builder:{word}",
                                                        text=why, file=rel))
        for line in workspec.decision_lines(text):
            self.decide(line, by=f"agent:{job['id']}")
        return rel

    def check_result(self, job, passed, report):
        n = 1 + sum(1 for e in self.read("evidence.jsonl") if e["kind"] == "check" and e.get("job") == job["id"])
        rel = self.save(f"checks/{job['id']}-{n}.txt", report)
        return self.add("check", job=job["id"], passed=bool(passed), file=rel, by="nova")

    def ui_check(self, url, sizes, ask, by, run):
        """Run a screen check (run(url=, sizes=, out_dir=) -> result) and file it for ask."""
        ask = str(ask or "").strip().lower()
        if ask and not workspec.ASK_ID.fullmatch(ask):
            raise ValueError("ask must be an ask id from the team's spec")
        rel = f"ui/{time.strftime('%Y%m%d-%H%M%S')}-{ask or 'page'}"
        n = 1
        while (self.path / rel).exists():
            n += 1
            rel = f"ui/{time.strftime('%Y%m%d-%H%M%S')}-{ask or 'page'}-{n}"
        result = run(url=url, sizes=sizes, out_dir=str(self.path / rel))
        self.add("ui", ask=ask, url=result["url"], broken=result["broken"], weak=result["weak"],
                 sizes=len(result["sizes"]), broken_sizes=result["broken_sizes"], weak_sizes=result["weak_sizes"],
                 checked=result["checked"], folder=rel, by=f"ui_check ({by})")
        return result

    def waive(self, target, reason, by="owner"):
        """Excuse one item finish would refuse on: ask:<id>, ledger:<row id> or finding:<review job>:F<n>."""
        reason = " ".join(str(reason or "").split())
        if len(reason) < MIN_REASON:
            raise ValueError(f"A waiver needs a reason of at least {MIN_REASON} characters")
        if not re.fullmatch(r"(ask:[a-z][a-z0-9-]{0,15}|ledger:[\w.-]{1,60}|finding:[a-z][\w-]{0,50}:F\d{1,3})",
                            str(target)):
            raise ValueError("target is ask:<id>, ledger:<row id> or finding:<review job>:F<n>")
        self.add("waiver", target=target, reason=reason[:500], by=by)
        self.decide(f"waived {target}", reason, by=by)

    # ------------------------------------------------------------ reading
    def waivers(self):
        return {e["target"]: e for e in self.read("evidence.jsonl") if e["kind"] == "waiver"}

    def finding_states(self):
        """{(review job, n): {severity, text, state, history}}; state is open, answered, resolved."""
        found = {}
        for e in self.read("findings.jsonl"):
            key = (e["review"], e["n"])
            if e["event"] == "found":
                item = found.setdefault(key, dict(severity=e["severity"], text=e["text"], state="open", history=[]))
                item.update(severity=e["severity"], text=e["text"])
                if item["state"] == "resolved":   # raised again in a later round
                    item["state"] = "open"
                continue
            item = found.get(key)
            if item is None:
                continue
            item["history"].append(f"{e['event']}: {e.get('text', '')}".strip())
            word = e["event"].split(":", 1)[1]
            if word in ("resolved", "accept"):
                item["state"] = "resolved"
            elif word == "still open":
                item["state"] = "open"
            elif item["state"] == "open":
                item["state"] = "answered"
        return found


def _ask_status(ask, entries, waivers, team):
    """(closed, proof lines, problem) for one ask."""
    key = ask["id"]
    proof, mine = [], [e for e in entries if e.get("ask") == key]
    waiver = waivers.get(f"ask:{key}")
    reviewed = [e for e in mine if e["kind"] == "review-ask"]
    last_review = reviewed[-1] if reviewed else None
    if waiver:
        return True, [f"waived by {waiver['by']}: {waiver['reason']}"], ""
    if last_review and last_review["verdict"] == "not met":
        return False, [], f"the reviewer says it is not met: {last_review['why'] or 'see ' + last_review['file']}"
    if key == "request":   # a team without a spec
        claimed = [e for e in entries if e["kind"] in ("agent-heading", "agent")]
        checks = [e for e in entries if e["kind"] == "check" and e["passed"]]
        passes = [e for e in entries if e["kind"] == "review-verdict" and e["verdict"] == "pass"]
        accepted = [j for j in team["jobs"] if str(j.get("verdict", "")).startswith("accepted")]
        if not claimed:
            return False, [], "no agent report has an Evidence section"
        proof += [f"agent evidence in {e['file']}" for e in claimed[:3]]
        proof += [f"Nova's check passed: {e['file']}" for e in checks[:3]]
        proof += [f"reviewer verdict pass: {e['file']}" for e in passes[:3]]
        proof += [f"review accepted by the owner: {j['id']}" for j in accepted]
        if not (checks or passes or accepted):
            return False, proof, "nothing independent of the building agent confirms it (no passing check or review)"
        return True, proof, ""
    claims = [e for e in mine if e["kind"] == "agent"]
    if ask["proof"] == "manual":
        return False, [f"agent: {e['claim']} ({e['file']})" for e in claims[:2]], \
            "needs the owner to look (proof: manual); confirm with team_waive"
    if not claims:
        return False, [], "no agent wrote an EVIDENCE line for it"
    proof += [f"agent: {e['claim']} ({e['file']})" for e in claims[-2:]]
    met = last_review is not None and last_review["verdict"] == "met"
    if met:
        proof.append(f"reviewer: met, {last_review['why']} ({last_review['file']})".replace(", (", " ("))
    if key == workspec.MNB:
        first = [e for e in mine if e["kind"] == "fails-first"]
        if not first:
            return False, proof, "no FAILS FIRST line: the test was never seen failing on a planted bug"
        proof.append(f"fails first: {first[-1]['claim']} ({first[-1]['file']})")
    if ask["proof"] == "ui":
        runs = [e for e in mine if e["kind"] == "ui"]
        if not runs:
            return False, proof, "no screen check (ui_check) was filed for it"
        last = runs[-1]
        if last["broken"]:
            return False, proof, f"the last screen check found {last['broken']} broken on {', '.join(last['broken_sizes'])} ({last['folder']})"
        proof.append(f"ui_check: {last['sizes']} sizes, 0 broken, {last['weak']} weak ({last['folder']})")
        return True, proof, ""
    if ask["proof"] == "test":
        jobs = {e["job"] for e in claims}
        checks = [e for e in entries if e["kind"] == "check" and e["passed"] and e["job"] in jobs]
        if checks:
            proof.append(f"Nova's check passed: {checks[-1]['file']}")
            return True, proof, ""
        if met:
            return True, proof, ""
        return False, proof, "no project check Nova ran passed for the job that claims it, and no reviewer confirmed it"
    if not met:   # review
        return False, proof, "the reviewer has not confirmed it (ASK line)"
    return True, proof, ""


def finish(folder, team, cfg=None, write=True):
    """Check the folder; when nothing is missing, write REPORT.md, DECISIONS.md and
    finish.json from its files. Returns {ok, problems, weak, report, decisions}."""
    from app import bot_teams   # here, not at the top: bot_teams imports this module
    folder.save("team.json", json.dumps(team, indent=1, ensure_ascii=False, default=str))
    entries = folder.read("evidence.jsonl")
    waivers = folder.waivers()
    spec = team.get("spec")
    problems, weak = [], []
    for job in team["jobs"]:
        if job["state"] != "completed":
            problems.append(f"job {job['id']} is {job['state']}, not completed" + (f": {job['error']}" if job.get("error") else ""))
    rows = []
    for ask in workspec.asks(spec, team["request"]):
        closed, proof, problem = _ask_status(ask, entries, waivers, team)
        rows.append(dict(ask=ask, closed=closed, proof=proof, problem=problem))
        if not closed:
            problems.append(f"ask {ask['id']} has no proof yet: {problem}")
    accepted = {j["id"] for j in team["jobs"] if str(j.get("verdict", "")).startswith("accepted")}
    findings = folder.finding_states()
    for (review, n), item in sorted(findings.items()):
        if item["state"] == "open" and item["severity"] in SERIOUS and review not in accepted \
                and f"finding:{review}:F{n}" not in waivers:
            problems.append(f"finding {review} F{n} [{item['severity']}] is still open: {item['text'][:160]}")
    ledgers = []
    for project in sorted({j["project"] for j in team["jobs"] if j["mode"] != "read_only"}):
        try:
            found = ledger.status(project)
        except (ValueError, OSError) as exc:
            problems.append(f"the verification ledger in {project} could not be read: {exc}")
            continue
        if not found:
            continue
        ledgers.append((project, found))
        for row in found:
            if row["status"] not in ledger.OK and f"ledger:{row['id']}" not in waivers:
                problems.append(f"ledger row {row['id']} in {Path(project).name} is {row['status']}: {row['why']}")
    # Weak points: not refusals, but the report leads with them.
    reviews = [j for j in team["jobs"] if j.get("review_of")]
    if reviews and not any(j.get("model") for j in reviews):
        weak.append("the reviewer ran on the project's default model, not a second one")
    writing = [j for j in team["jobs"] if j["mode"] != "read_only" and not j.get("review_of")]
    if writing and not any(bot_teams.check_commands(cfg or {}, j["project"]) for j in writing):
        weak.append("no project checks are configured (bot_team_checks), so Nova ran no tests herself")
    if not reviews:
        weak.append("nobody but the building agents looked at the work (no review)")
    for e in entries:
        if e["kind"] == "ui" and e["weak"] and not e["broken"]:
            weak.append(f"screen check {e['folder']}: {e['weak']} weak findings on {', '.join(e['weak_sizes']) or 'some sizes'}")
    if not ledgers:
        weak.append("the project has no verification ledger (verify/ledger.tsv)")
    if not spec:
        weak.append("no spec: the whole request was treated as one ask")
    for target, w in waivers.items():
        weak.append(f"{target} was waived by {w['by']}: {w['reason']}")
    result = dict(ok=not problems, problems=problems, weak=weak, folder=str(folder.path))
    if problems or not write:
        folder._append("finish-attempts.jsonl", dict(ok=not problems, problems=problems[:50]))
        return result
    report = _report(folder, team, spec, rows, findings, ledgers, weak, entries)
    decisions = _decisions(folder)
    folder.save("REPORT.md", report)
    folder.save("DECISIONS.md", decisions)
    folder.save("finish.json", json.dumps(dict(result, at=_now(), asks=[dict(id=r["ask"]["id"], proof=r["proof"])
                                                                        for r in rows]), indent=1))
    folder._append("finish-attempts.jsonl", dict(ok=True, problems=[]))
    result.update(report=str(folder.path / "REPORT.md"), decisions=str(folder.path / "DECISIONS.md"))
    return result


def _report(folder, team, spec, rows, findings, ledgers, weak, entries):
    verdict = "Ready" if not weak else "Done, with weak points"
    lines = [f"# {team['title']}: {verdict}", "",
             f"Team `{team['id']}`. Written by Nova's finish step on {_now()} from the files in this folder, "
             "not from any agent's summary.", ""]
    if weak:
        lines += ["## Look first", ""] + [f"- {w}" for w in weak] + [""]
    if spec:
        lines += ["## Goal", "", spec["goal"], "", f"Riskiest part: {spec['risk']}", ""]
        if spec.get("must_not_break"):
            lines += [f"Must not break: {spec['must_not_break']}", ""]
    else:
        lines += ["## Request", "", team["request"][:2000], ""]
    lines += [f"## Asks: {sum(r['closed'] for r in rows)} of {len(rows)} closed", ""]
    for r in rows:
        a = r["ask"]
        lines.append(f"- **{a['id']}** ({a['proof']}): {a['text']}")
        lines += [f"  - {p}" for p in r["proof"]]
    lines += ["", "## Jobs", "", "| job | mode | state | model | branch |", "|---|---|---|---|---|"]
    for j in team["jobs"]:
        lines.append(f"| {j['id']} | {j['mode']} | {j['state']} | {j.get('model') or 'project default'} | {j.get('branch') or '-'} |")
    checks = [e for e in entries if e["kind"] == "check"]
    lines += ["", "## Checks Nova ran", ""]
    lines += [f"- {e['job']}: {'passed' if e['passed'] else 'FAILED'} ({e['file']})" for e in checks] or ["- none"]
    flagged = len(findings)
    counts = {}
    for item in findings.values():
        last = item["history"][-1].split(":", 2)[1] if item["history"] else "no answer"
        counts[last] = counts.get(last, 0) + 1
    lines += ["", f"## Review: {flagged} findings", ""]
    if flagged:
        lines.append("- outcome by last word: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        for (review, n), item in sorted(findings.items()):
            lines.append(f"- {review} F{n} [{item['severity']}] {item['text'][:200]} -> {item['state']}"
                         + (f" ({item['history'][-1][:160]})" if item["history"] else ""))
    ui = [e for e in entries if e["kind"] == "ui"]
    lines += ["", "## Screens", ""]
    lines += [f"- {e['url']}: {e['sizes']} sizes, {e['checked']} elements, {e['broken']} broken, {e['weak']} weak "
              f"({e['folder']})" for e in ui] or ["- no screen checks were filed"]
    lines += ["", "## Verification ledger", ""]
    for project, found in ledgers:
        lines.append(f"- {Path(project).name}: " + ", ".join(f"{r['id']} {r['status']}" for r in found))
    if not ledgers:
        lines.append("- none")
    lines += ["", "Decisions made along the way: DECISIONS.md.", ""]
    return "\n".join(lines)


def _decisions(folder):
    lines = ["# Decisions", "", "Every choice made without asking, in order, from decisions.jsonl.", "",
             "| when | by | decision | why |", "|---|---|---|---|"]
    for d in folder.read("decisions.jsonl"):
        cells = [d["at"], d["by"], d["decision"], d.get("why", "")]
        lines.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
    return "\n".join(lines) + "\n"
