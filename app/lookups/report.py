"""!report INVESTIGATION_ID: one saved investigation (app/research.py) as a
clean, self-contained HTML page that can be handed to someone, plus a PDF when
Microsoft Edge is installed (printed headless, offline, from the saved file).

Files go to data/reports/<id>.html and .pdf. Her server serves them at
/reports/<id> and /reports/<id>.pdf (on the web port only after GitHub
sign-in, like everything there). `!report` with nothing lists the
investigations."""
import asyncio
import html
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, UTC
from pathlib import Path

from .common import LookupError_, clean, failure, lines_text

USAGE = "Use `!report INVESTIGATION_ID` (16 letters and digits), or `!report` alone to list investigations."
ID = re.compile(r"[a-f0-9]{16}")
KINDS = ("evidence", "note", "question", "entity", "relationship")
TITLES = {"evidence": "Evidence", "note": "Notes", "question": "Open questions", "entity": "Entities",
          "relationship": "Relationships"}
MAX_ITEMS = 1000
PDF_SECONDS = 60
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
EDGE = [Path(os.environ.get(v, "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]

STYLE = """
:root{--bg:#fff;--fg:#1d1f23;--muted:#5d6470;--line:#e2e5ea;--card:#f7f8fa;--accent:#3b5bdb}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--fg:#e8eaed;--muted:#9aa1ab;--line:#2a2e35;--card:#1a1d22;--accent:#8ea4ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:32px 16px 64px}h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 10px;
border-bottom:1px solid var(--line);padding-bottom:6px}.meta{color:var(--muted);font-size:13px}.card{background:var(--card);
border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:10px 0;overflow-wrap:anywhere}.card h3{font-size:15px;margin:0 0 4px}
pre{white-space:pre-wrap;font:12.5px/1.45 ui-monospace,Consolas,monospace;margin:8px 0 0;max-height:none}a{color:var(--accent)}
.tag{display:inline-block;font-size:12px;border:1px solid var(--line);border-radius:99px;padding:0 8px;margin-right:6px;color:var(--muted)}
footer{margin-top:40px;color:var(--muted);font-size:12.5px}@media print{body{background:#fff;color:#000}.card{break-inside:avoid}}
"""


def folder(ctx):
    if ctx is None or getattr(ctx, "data_dir", None) is None:
        raise LookupError_("Reports need Nova's data folder.")
    path = Path(ctx.data_dir) / "reports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def link(ctx, case_id, suffix=""):
    cfg = getattr(ctx, "cfg", None) or {}
    host = str(cfg.get("web_hostname") or "").strip()
    if host:
        return f"https://{host}/reports/{case_id}{suffix}"
    return f"http://127.0.0.1:{cfg.get('port', 8777)}/reports/{case_id}{suffix}"


def when(stamp):
    try:
        return datetime.fromtimestamp(float(stamp), UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        return clean(stamp, 40)


def safe_href(url):
    url = str(url or "").strip()
    return url if re.match(r"https?://[^\s\"'<>]+$", url) else ""


def card(item):
    e = html.escape
    kind = item["kind"]
    title = item.get("title") or item.get("name") or item.get("text") or item.get("question") or item.get("target") or kind
    parts = [f'<div class="card"><h3>{e(clean(title, 300))}</h3><div class="meta">']
    for tag in (item.get("provider"), item.get("confidence"), item.get("status"), item.get("type")):
        if tag:
            parts.append(f'<span class="tag">{e(clean(tag, 40))}</span>')
    parts.append(f'{e(when(item.get("retrieved_at") or item.get("created")))}</div>')
    href = safe_href(item.get("source_url"))
    if href:
        parts.append(f'<div class="meta">Source: <a href="{e(href)}" rel="noreferrer noopener">{e(clean(href, 200))}</a></div>')
    body = item.get("excerpt") or item.get("body") or item.get("text") or item.get("note") or item.get("description")
    if kind == "relationship":
        body = f'{item.get("from", "")} -> {item.get("relation") or item.get("type", "")} -> {item.get("to", "")}\n{body or ""}'
    if body and body != title:
        parts.append(f"<pre>{e(str(body)[:20000])}</pre>")
    parts.append("</div>")
    return "".join(parts)


def render(case, items):
    e = html.escape
    made = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    groups = {kind: [i for i in items if i["kind"] == kind] for kind in KINDS}
    sources = sorted({safe_href(i.get("source_url")) for i in items} - {""})
    out = ["<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
           "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
           f"<meta http-equiv=\"Content-Security-Policy\" content=\"{CSP}\">",
           f"<title>{e(clean(case.get('title') or 'Investigation', 120))}</title><style>{STYLE}</style></head><body><main>",
           f"<h1>{e(clean(case.get('title') or 'Investigation', 200))}</h1>",
           f"<div class=\"meta\">Investigation {e(case['id'])} - status {e(clean(case.get('status') or 'open', 30))} - "
           f"opened {e(when(case.get('created')))} - report made {made}</div>"]
    if case.get("target"):
        out.append(f"<p><strong>Target:</strong> {e(clean(case['target'], 400))}</p>")
    out.append("<p class=\"meta\">" + ", ".join(f"{len(v)} {TITLES[k].lower()}" for k, v in groups.items() if v) + "</p>")
    for kind in KINDS:
        if groups[kind]:
            out.append(f"<h2>{TITLES[kind]}</h2>")
            out += [card(i) for i in groups[kind]]
    if sources:
        out.append("<h2>Sources</h2><ol>")
        out += [f'<li><a href="{e(s)}" rel="noreferrer noopener">{e(clean(s, 200))}</a></li>' for s in sources]
        out.append("</ol>")
    out.append("<footer>Compiled from public sources and the investigator's notes. Findings are leads to verify; "
               "candidate identities are not confirmed unless marked so.</footer></main></body></html>")
    return "\n".join(out)


def edge():
    for path in EDGE:
        if str(path) and path.is_file():
            return path
    found = shutil.which("msedge")
    return Path(found) if found else None


async def make_pdf(page, pdf):
    """Print the saved page to PDF with headless Edge, offline, in a throwaway
    profile. False when Edge is missing or it does not finish."""
    browser = edge()
    if browser is None:
        return False
    with tempfile.TemporaryDirectory(prefix="nova-report-") as profile:
        process = await asyncio.create_subprocess_exec(
            str(browser), "--headless", "--disable-gpu", "--no-first-run", "--no-pdf-header-footer",
            f"--user-data-dir={profile}", f"--print-to-pdf={pdf}", page.resolve().as_uri(),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(process.wait(), PDF_SECONDS)
        except (TimeoutError, asyncio.CancelledError) as stopped:
            # The whole browser, not only the process started here: Edge outlives it otherwise,
            # and the profile folder is about to be deleted under it.
            from ..proc import kill_by_command_line, kill_tree
            await asyncio.shield(asyncio.to_thread(lambda: (kill_tree(process), kill_by_command_line("msedge.exe", profile))))
            if isinstance(stopped, asyncio.CancelledError):
                raise
            return False
    return pdf.is_file() and pdf.stat().st_size > 0


def listing(db):
    cases = db.list("investigation", limit=30)
    if not cases:
        return "There are no saved investigations yet. Nova can create one with her investigation tool."
    lines = ["Investigations (newest first):"]
    for case in cases:
        lines.append(f"- {case['id']} {clean(case.get('title'), 80)} ({clean(case.get('status') or 'open', 20)}, "
                     f"updated {when(case.get('updated'))})")
    lines.append("`!report ID` makes the report for one.")
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        from ..research import store
        out = folder(ctx)
        db = store(ctx)
        case_id = text.strip().lower()
        if not case_id:
            return listing(db)
        if not ID.fullmatch(case_id):
            raise LookupError_(USAGE)
        try:
            case = db.get(case_id, "investigation")
        except ValueError:
            raise LookupError_(f"There is no investigation {case_id}. `!report` lists them.") from None
        items = [i for i in db.list(investigation=case_id, limit=MAX_ITEMS) if i["kind"] in KINDS]
        items.sort(key=lambda i: i.get("created") or 0)
        page = out / f"{case_id}.html"
        page.write_text(render(case, items), encoding="utf-8")
        (out / f"{case_id}.json").write_text(json.dumps({"case": case, "items": items}, ensure_ascii=False, default=str),
                                              encoding="utf-8")
        pdf = out / f"{case_id}.pdf"
        pdf.unlink(missing_ok=True)
        has_pdf = await make_pdf(page, pdf)
        lines = [f"Report for {clean(case.get('title'), 120)} ({case_id}): {len(items)} items.",
                 f"Page: <{link(ctx, case_id)}>",
                 f"PDF: <{link(ctx, case_id, '.pdf')}>" if has_pdf else "PDF: not made (Microsoft Edge was not found or did not finish).",
                 f"Saved on the PC in {out}"]
        return lines_text(lines)
    except Exception as e:
        return failure("The report", e)
