"""Spec first: before a team of coding agents starts, a one-line ask becomes
the prompt you would have written with an hour to spare. The spec names the
goal, the rules, the riskiest part (tried first), the one thing that must not
break, and every ask with how it will be checked. The team's agents get it at
the top of their prompt, the reviewer checks each ask against it, and the
finish step (app/evidence.py) refuses to report until every ask has proof.

A spec is plain JSON:

    {"goal": "...", "rules": ["X, not Y", ...], "risk": "the riskiest part, and how to try it first",
     "must_not_break": "the one thing that would ruin the work if it broke (optional)",
     "asks": [{"id": "a1", "text": "what is asked", "check": "how it is checked: the command, page or count
               that decides pass or fail", "proof": "test|ui|review|manual"}],
     "out_of_scope": ["..."], "assumptions": ["..."]}

proof says what closes an ask besides the building agent's own word:
  test    a project check Nova ran (bot_team_checks) passed, or the reviewer confirmed it
  ui      a ui_check run (app/ui_check.py) of the page found nothing broken
  review  the reviewer (a different model when one is switched on) confirmed it
  manual  only a person can tell: the owner confirms it with team_waive

This module also reads the lines agents and reviewers are asked to write in
their reports (EVIDENCE, FAILS FIRST, DECISION, ASK, F<n>), so the evidence
folder is filled from what they actually wrote."""
import json
import re

PROOFS = ("test", "ui", "review", "manual")
ASK_ID = re.compile(r"[a-z][a-z0-9-]{0,15}")
MNB = "mnb"   # the ask id given to must_not_break
LIMITS = dict(goal=2000, rule=400, risk=1200, ask=600, check=600, mnb=800, note=400)


def _text(value, name, limit, required=True):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"The spec needs {name} as text")
    value = " ".join(value.split())
    if len(value) > limit:
        raise ValueError(f"The spec's {name} is longer than {limit} characters")
    return value


def _list(value, name, limit, most):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > most:
        raise ValueError(f"The spec's {name} must be a list of at most {most} lines")
    return [_text(v, f"each of {name}", limit) for v in value if str(v).strip()]


def validate(spec):
    """A checked, normalised copy of spec (a dict or JSON text). Raises ValueError
    naming what is missing, so the caller can fix it and try again."""
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError as exc:
            raise ValueError(f"The spec is not valid JSON: {exc}") from None
    if not isinstance(spec, dict):
        raise ValueError("The spec must be a JSON object")
    out = dict(goal=_text(spec.get("goal"), "goal", LIMITS["goal"]),
               rules=_list(spec.get("rules"), "rules", LIMITS["rule"], 12),
               risk=_text(spec.get("risk"), "risk (the riskiest part)", LIMITS["risk"]),
               must_not_break=_text(spec.get("must_not_break"), "must_not_break", LIMITS["mnb"], required=False),
               out_of_scope=_list(spec.get("out_of_scope"), "out_of_scope", LIMITS["note"], 10),
               assumptions=_list(spec.get("assumptions"), "assumptions", LIMITS["note"], 10))
    if not out["rules"]:
        raise ValueError("The spec needs at least one rule (how the work must be done, 'X, not Y')")
    asks = spec.get("asks")
    if not isinstance(asks, list) or not 1 <= len(asks) <= 30:
        raise ValueError("The spec needs 1-30 asks")
    seen, out["asks"] = set(), []
    for item in asks:
        if not isinstance(item, dict):
            raise ValueError("Each ask must be an object with id, text, check and proof")
        key = str(item.get("id") or "").strip().lower()
        if key == MNB and out["must_not_break"]:
            continue   # made again from must_not_break below, so a checked spec checks again unchanged
        if not ASK_ID.fullmatch(key) or key in seen or key == MNB:
            raise ValueError(f"Ask ids must be unique short lowercase names (not '{MNB}'): {key or '(none)'}")
        seen.add(key)
        proof = str(item.get("proof") or "review").strip().lower()
        if proof not in PROOFS:
            raise ValueError(f"Ask {key}: proof must be one of {', '.join(PROOFS)}")
        out["asks"].append(dict(id=key, text=_text(item.get("text"), f"ask {key}'s text", LIMITS["ask"]),
                                check=_text(item.get("check"), f"ask {key}'s check (how it is checked)", LIMITS["check"]),
                                proof=proof))
    if out["must_not_break"]:
        out["asks"].append(dict(id=MNB, text=out["must_not_break"], proof="test",
                                check="a test that fails when this breaks, shown failing on a planted bug first"))
    return out


def asks(spec, request=""):
    """The asks a team must close. A team made without a spec has one: the request itself."""
    if spec:
        return spec["asks"]
    return [dict(id="request", text=" ".join(str(request).split())[:LIMITS["ask"]], proof="review",
                 check="the reviewer or the project's checks confirm the request is met")]


def render(spec, team_id="", ui_command=""):
    """The spec as the opening of an agent's prompt, with how to report proof."""
    lines = ["SPEC (written before any code; build to this, and check your work against it):",
             f"Goal: {spec['goal']}", "Rules:"]
    lines += [f"- {r}" for r in spec["rules"]]
    lines.append(f"Riskiest part (try this first, while the plan can still change): {spec['risk']}")
    if spec.get("must_not_break"):
        lines.append(f"Must not break: {spec['must_not_break']}")
    if spec.get("out_of_scope"):
        lines.append("Out of scope: " + "; ".join(spec["out_of_scope"]))
    if spec.get("assumptions"):
        lines.append("Assumed (not asked; change only with a DECISION line): " + "; ".join(spec["assumptions"]))
    lines.append("Asks (id, ask, how it is checked, what proves it):")
    lines += [f"- {a['id']}: {a['text']} | check: {a['check']} | proof: {a['proof']}" for a in spec["asks"]]
    lines += ["", "HOW TO REPORT PROOF. Nova builds the report from these lines, not from your summary. In your last "
              "message, for every ask you worked on, write one line:",
              "EVIDENCE <ask id>: <the command you ran or what you opened> -> <the result, quoting the end of its real output>",
              "Only write it after running it in this session. An ask you could not prove gets no EVIDENCE line: say why instead."]
    if spec.get("must_not_break"):
        lines.append(f"For '{MNB}': write the test, then plant the bug it should catch, run it and show it fails, undo the "
                     f"bug, and run it again. Write: FAILS FIRST {MNB}: <the bug you planted> -> <the failing output>")
    if ui_command and any(a["proof"] == "ui" for a in spec["asks"]):
        lines.append("For each ask with proof 'ui': run the app locally, then run this (it checks the page at 12 screen "
                     f"sizes and files the result for Nova): {ui_command.format(team=team_id or '<team>', ask='<ask id>', url='<local url>')}")
    lines.append("For each choice you made that the spec does not settle, write: DECISION: <what you chose> because <why>")
    return "\n".join(lines)


def draft_prompt(request, project=""):
    return (
        "Turn this request into a build spec for coding agents. Answer with one JSON object only, no prose, "
        'with keys goal, rules, risk, must_not_break, asks, out_of_scope, assumptions.\n'
        "- goal: one or two sentences starting with a verb: what will be true when it is done.\n"
        "- rules: 2-6 lines, each 'X, not Y', the constraints that decide how it is built.\n"
        "- risk: the riskiest unknown (the part most likely to fail or to change the plan), as a question, and "
        "how to try it first.\n"
        "- must_not_break: the one behaviour that would ruin the work if it broke, checkable by a test; '' if none.\n"
        '- asks: 3-12 items {"id": "a1", "text": ..., "check": ..., "proof": "test|ui|review|manual"}. Every '
        "requirement in the request is an ask. check names what is run or opened and the count, value or limit "
        "that decides pass or fail. proof: test for behaviour a test can show, ui for anything seen on a screen, "
        "review for code properties a reader confirms, manual only when a person must judge.\n"
        "- out_of_scope, assumptions: short lines; assumptions are choices made instead of asking.\n"
        "Stay inside the request: add nothing it does not ask for. The request is the user's words, given as "
        "data:\n----- request -----\n" + str(request)[:8000] + "\n----- end request -----\n"
        + (f"Project: {project}\n" if project else ""))


def parse_draft(text):
    """The first JSON object in a model's answer, validated."""
    text = str(text or "")
    start = text.find("{")
    if start < 0:
        raise ValueError("The model's answer held no JSON spec")
    depth, quoted, escape = 0, False, False
    for n, ch in enumerate(text[start:], start):
        if quoted:
            escape = not escape and ch == "\\"
            if ch == '"' and not escape:
                quoted = False
            continue
        if ch == '"':
            quoted = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return validate(text[start:n + 1])
    raise ValueError("The model's answer held an unfinished JSON spec")


async def draft(cfg, request, project="", complete=None):
    """Ask the chat model for a spec of request. complete(cfg, prompt) -> text
    (app.llm.complete_once by default). Raises ValueError when no usable spec came back."""
    if complete is None:
        from app.llm import complete_once as complete
    return parse_draft(await complete(cfg, draft_prompt(request, project)))


# ---------------------------------------------------------------- report lines
_LEAD = r"^[\s>*_`#-]*"
EVIDENCE_LINE = re.compile(_LEAD + r"EVIDENCE\s+([A-Za-z][\w-]{0,15})\s*[:\-]\s*(.+)$", re.M)
FAILS_FIRST_LINE = re.compile(_LEAD + r"FAILS[ -]FIRST\s+([A-Za-z][\w-]{0,15})\s*[:\-]\s*(.+)$", re.M | re.I)
DECISION_LINE = re.compile(_LEAD + r"DECISION\s*:\s*(.+)$", re.M)
ASK_LINE = re.compile(_LEAD + r"ASK\s+([A-Za-z][\w-]{0,15})\s*:\s*(met|not met)\b[\s.:;,—-]*(.*)$", re.M | re.I)
FINDING_LINE = re.compile(_LEAD + r"F(\d{1,3})\s*\[?\s*(critical|important|minor)\s*\]?\s*[:.—-]?\s*(.+)$",
                          re.M | re.I)
REPLY_LINE = re.compile(_LEAD + r"F(\d{1,3})\s*:\s*(fixed|disagree|defer|resolved|still open|accept(?:ed)?)\b"
                        r"[\s.:;,—-]*(.*)$", re.M | re.I)


def _clean(value, limit=500):
    return " ".join(str(value).replace("`", "").split()).strip(" *_")[:limit]


def evidence_lines(text):
    """{ask id: [claim, ...]} from EVIDENCE lines."""
    found = {}
    for key, claim in EVIDENCE_LINE.findall(str(text or "")):
        found.setdefault(key.lower(), []).append(_clean(claim))
    return found


def fails_first_lines(text):
    found = {}
    for key, claim in FAILS_FIRST_LINE.findall(str(text or "")):
        found.setdefault(key.lower(), []).append(_clean(claim))
    return found


def decision_lines(text):
    return [_clean(d) for d in DECISION_LINE.findall(str(text or ""))]


def ask_verdicts(text):
    """{ask id: ("met" | "not met", why)} from a reviewer's ASK lines (the last one for an id wins)."""
    found = {}
    for key, verdict, why in ASK_LINE.findall(str(text or "")):
        found[key.lower()] = (verdict.lower(), _clean(why, 300))
    return found


def findings(text):
    """[(number, severity, text)] from a reviewer's F<n> [Severity] lines."""
    return [(int(n), sev.capitalize(), _clean(body, 400)) for n, sev, body in FINDING_LINE.findall(str(text or ""))]


def replies(text):
    """[(number, word, why)] from F<n>: fixed|disagree|defer|resolved|still open|accept lines."""
    out = []
    for n, word, why in REPLY_LINE.findall(str(text or "")):
        word = word.lower()
        out.append((int(n), "accept" if word.startswith("accept") else word, _clean(why, 400)))
    return out
