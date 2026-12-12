"""Screens at many sizes: load one page of an app being built in a headless
Chromium at each size, take a picture, and look for what a person would notice
first: text that spills out of its box or off the screen, a page that scrolls
sideways, buttons and links too small to tap, unreadably small text, broken or
blurry pictures, and errors in the browser console.

Only pages on this PC are opened: http(s) on 127.0.0.1, localhost or [::1],
or a local file. Every request the page makes to anywhere else is refused and
counted (a dev page that loads a font from a CDN shows up as "blocked outside
requests"), so a check never sends anything off the PC.

Findings are "broken" (someone would call it a bug) or "weak" (worth a look).
The rules, with their thresholds, are in CHECKS below and in the page script.

    python -m app.ui_check http://127.0.0.1:5173/ [--sizes phone,laptop] [--team ID --ask ID] [--out DIR]

With --team, the result and pictures go into that team's evidence folder
(data/evidence/<team>/ui/...) and count as the proof for --ask (see
app/evidence.py). Exit code: 0 when nothing is broken, 1 when something is, 2
when the page could not be checked."""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent

# (name, width, height, phone-like). Phone-like sizes get touch, a mobile
# viewport and a device pixel ratio of 2, so blurry pictures show.
SIZES = [
    ("phone-small", 320, 568, True), ("phone", 375, 667, True), ("phone-tall", 390, 844, True),
    ("android", 412, 915, True), ("phone-landscape", 844, 390, True), ("tablet", 768, 1024, True),
    ("tablet-landscape", 1024, 768, True), ("laptop-small", 1280, 720, False), ("laptop", 1366, 768, False),
    ("desktop", 1440, 900, False), ("full-hd", 1920, 1080, False), ("wide", 2560, 1440, False),
]
SIZE_NAMES = [s[0] for s in SIZES]
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
PAGE_SECONDS = 30
MAX_PER_KIND = 12      # findings of one kind kept per size (the count is still exact)

CHECKS = {
    "sideways-scroll": "the page is wider than the screen, so it scrolls sideways (broken)",
    "zoomed-out": "a phone browser had to zoom out to fit the page (broken)",
    "spilled-text": "text runs past the edge of its box and is cut off or overlaps (broken)",
    "off-screen": "a visible element sticks out past the right edge of the screen (broken)",
    "tiny-target": "a button, link or field smaller than 24 x 24 CSS pixels (WCAG 2.5.8) (broken)",
    "small-target": "on a touch screen, a target smaller than 44 x 44 CSS pixels (WCAG 2.5.5) (weak)",
    "tiny-text": "visible text under 12 CSS pixels (weak)",
    "broken-image": "a picture that did not load (broken)",
    "blurry-image": "a picture shown much larger than its own pixels allow (weak)",
    "console-error": "an error in the browser console or an uncaught script error (broken)",
    "failed-request": "a request to the app itself that failed or answered 4xx/5xx (broken)",
    "blank": "nothing visible on the page (broken)",
    "no-viewport-tag": "no <meta name=viewport>, so phones show a zoomed-out desktop page (weak)",
    "blocked-outside": "the page tried to load something from outside this PC, which was refused (weak)",
}

# Runs in the page. Returns {checked, findings: [{kind, level, text, where}]}.
PAGE_SCRIPT = r"""
([touch, width]) => {
  // The screen's own width, not innerWidth: a phone browser zooms out to fit a page that is too
  // wide, and then innerWidth is the page's width and nothing would look wrong.
  const out = [], vw = width, doc = document.documentElement;
  if (window.innerWidth > width + 1) out.push({kind: 'zoomed-out', level: 'broken', text: '', where: 'page',
      detail: `the browser zoomed out to show a ${window.innerWidth}px page on a ${width}px screen`});
  const dpr = window.devicePixelRatio || 1;
  const visible = (el, r) => {
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.05;
  };
  const label = (el) => {
    let t = (el.getAttribute('aria-label') || el.innerText || el.value || el.alt || el.title || '').trim();
    t = t.replace(/\s+/g, ' ').slice(0, 60);
    const id = el.id ? '#' + el.id : '';
    const cls = (typeof el.className === 'string' && el.className.trim())
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    return {text: t, where: el.tagName.toLowerCase() + id + cls};
  };
  const add = (kind, level, el, extra) => { const l = label(el); out.push({kind, level, text: l.text, where: l.where, detail: extra || ''}); };
  if (doc.scrollWidth > vw + 1) out.push({kind: 'sideways-scroll', level: 'broken', text: '', where: 'page',
                                          detail: `page is ${doc.scrollWidth}px wide on a ${vw}px screen`});
  let checked = 0;
  const all = document.body ? document.body.querySelectorAll('*') : [];
  for (const el of all) {
    if (['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'svg', 'path', 'BR'].includes(el.tagName)) continue;
    const r = el.getBoundingClientRect();
    if (!visible(el, r)) continue;
    checked++;
    const s = getComputedStyle(el);
    const ownText = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    // Text that does not fit: wider content than box, not a scroll area, and not an intended ellipsis.
    if (ownText && el.scrollWidth > el.clientWidth + 4 && el.clientWidth > 0
        && !['auto', 'scroll'].includes(s.overflowX) && s.textOverflow !== 'ellipsis' && s.display !== 'inline') {
      add('spilled-text', 'broken', el, `content ${el.scrollWidth}px in a ${el.clientWidth}px box`);
    }
    if (r.right > vw + 1 && r.left < vw && s.position !== 'fixed' && ownText) {
      add('off-screen', 'broken', el, `right edge at ${Math.round(r.right)}px of ${vw}px`);
    }
    if (ownText && parseFloat(s.fontSize) < 12) add('tiny-text', 'weak', el, `${s.fontSize}`);
    const target = el.matches('a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], [onclick], summary');
    if (target) {
      // WCAG exception: a link inside a line of text is sized by the text.
      const inline = el.tagName === 'A' && el.parentElement && [...el.parentElement.childNodes]
        .some(n => n.nodeType === 3 && n.textContent.trim());
      if (!inline) {
        if (r.width < 24 || r.height < 24) add('tiny-target', 'broken', el, `${Math.round(r.width)} x ${Math.round(r.height)}px`);
        else if (touch && (r.width < 44 || r.height < 44)) add('small-target', 'weak', el, `${Math.round(r.width)} x ${Math.round(r.height)}px`);
      }
    }
    if (el.tagName === 'IMG') {
      if (el.complete && el.naturalWidth === 0) add('broken-image', 'broken', el, el.currentSrc || el.src || '');
      else if (el.naturalWidth && r.width * dpr > el.naturalWidth * 1.5)
        add('blurry-image', 'weak', el, `${el.naturalWidth}px picture shown at ${Math.round(r.width * dpr)} device px`);
    }
  }
  const words = (document.body ? document.body.innerText : '').trim();
  if (!words && !document.querySelector('img, canvas, video, svg'))
    out.push({kind: 'blank', level: 'broken', text: '', where: 'page', detail: 'nothing visible on the page'});
  if (touch && !document.querySelector('meta[name=viewport]'))
    out.push({kind: 'no-viewport-tag', level: 'weak', text: '', where: 'head', detail: 'phones will show a zoomed-out desktop page'});
  return {checked, findings: out};
}
"""


def local_target(url):
    """The URL if it is a page on this PC (loopback http(s) or a local file); raises otherwise."""
    url = str(url or "").strip()
    if not url:
        raise ValueError("Give the page's address, such as http://127.0.0.1:5173/")
    if "://" not in url:
        path = Path(url).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"No such file: {path}")
        return path.as_uri()
    parts = urlsplit(url)
    if parts.scheme == "file":
        return url
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in LOCAL_HOSTS:
        raise ValueError("ui_check opens only pages on this PC: http(s) on 127.0.0.1, localhost or [::1], or a "
                         "local file. Run the app locally and check that address.")
    return url


def pick_sizes(names=None):
    if not names:
        return list(SIZES)
    if isinstance(names, str):
        names = [n for n in names.replace(" ", ",").split(",") if n]
    known = {s[0]: s for s in SIZES}
    found = []
    for name in names:
        if name in ("phones", "touch"):
            found += [s for s in SIZES if s[3]]
        elif name == "desktops":
            found += [s for s in SIZES if not s[3]]
        elif name in known:
            found.append(known[name])
        else:
            raise ValueError(f"Unknown size '{name}'. Sizes: {', '.join(SIZE_NAMES)}, or phones, desktops")
    return list(dict.fromkeys(found))


def _gate(origin, blocked):
    """A route handler that lets local requests through and refuses (and notes) the rest."""
    async def gate(route, request=None):
        if _is_local(route.request.url, origin):
            await route.continue_()
        else:
            blocked.add(urlsplit(route.request.url).hostname or route.request.url[:80])
            await route.abort("blockedbyclient")
    return gate


def _is_local(request_url, origin):
    parts = urlsplit(request_url)
    if parts.scheme in ("data", "blob", "about"):
        return True
    if parts.scheme == "file":
        return origin == "file"
    return parts.scheme in ("http", "https", "ws", "wss") and (parts.hostname or "").lower() in LOCAL_HOSTS


async def check(url, sizes=None, out_dir=None, seconds=PAGE_SECONDS, wait_ms=500):
    """Check url at each size. Pictures go to out_dir (when given) as <size>.png.
    Returns {url, sizes: [{name, width, height, broken, weak, checked, findings, picture}], broken, weak,
    checked, blocked_outside, at}."""
    url = local_target(url)
    sizes = pick_sizes(sizes)
    try:
        from playwright.async_api import Error as BrowserError, async_playwright
    except ImportError:
        raise RuntimeError("Playwright is not installed in this Python, so no screens can be checked.") from None
    origin = "file" if url.startswith("file:") else "http"
    out = Path(out_dir) if out_dir else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    result = dict(url=url, sizes=[], broken=0, weak=0, checked=0, blocked_outside=0,
                  at=time.strftime("%Y-%m-%dT%H:%M:%S"), checks=CHECKS)
    driver = await async_playwright().start()
    browser = None
    try:
        browser = await driver.chromium.launch(headless=True)
        for name, width, height, touch in sizes:
            events = {"console": [], "failed": [], "blocked": set()}
            context = await browser.new_context(viewport={"width": width, "height": height}, is_mobile=touch,
                                                has_touch=touch, device_scale_factor=2 if touch else 1,
                                                accept_downloads=False, service_workers="block")
            context.set_default_timeout(seconds * 1000)

            await context.route("**/*", _gate(origin, events["blocked"]))
            page = await context.new_page()
            page.on("console", lambda m, e=events: e["console"].append(m.text[:300]) if m.type == "error" else None)
            page.on("pageerror", lambda err, e=events: e["console"].append(f"uncaught: {str(err)[:300]}"))
            page.on("requestfailed", lambda r, e=events: e["failed"].append(
                f"{r.url[:160]} ({r.failure or 'failed'})") if _is_local(r.url, origin) else None)
            page.on("response", lambda r, e=events: e["failed"].append(f"{r.url[:160]} answered {r.status}")
                    if r.status >= 400 and _is_local(r.url, origin) else None)
            row = dict(name=name, width=width, height=height, touch=touch, broken=0, weak=0, checked=0,
                       findings=[], picture="")
            try:
                await page.goto(url, wait_until="load", timeout=seconds * 1000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=min(seconds * 1000, 8000))
                except BrowserError:
                    pass
                if wait_ms:
                    await page.wait_for_timeout(wait_ms)
                found = await page.evaluate(PAGE_SCRIPT, [touch, width])
                findings = found["findings"]
                findings += [dict(kind="console-error", level="broken", text=t, where="console", detail="")
                             for t in events["console"]]
                findings += [dict(kind="failed-request", level="broken", text=t, where="network", detail="")
                             for t in events["failed"] if "blockedbyclient" not in t.lower()]
                if events["blocked"]:
                    findings.append(dict(kind="blocked-outside", level="weak", text=", ".join(sorted(events["blocked"]))[:300],
                                         where="network", detail=f"{len(events['blocked'])} outside host(s)"))
                row["checked"] = found["checked"]
                if out:
                    picture = out / f"{name}.png"
                    tall = await page.evaluate("document.documentElement.scrollHeight")
                    await page.screenshot(path=str(picture), full_page=tall <= 6000)
                    row["picture"] = picture.name
            except BrowserError as exc:
                findings = [dict(kind="console-error", level="broken", text=f"the page did not load: {str(exc).splitlines()[0][:200]}",
                                 where="page", detail="")]
            finally:
                await context.close()
            kept, per_kind = [], {}
            for item in findings:
                per_kind[item["kind"]] = per_kind.get(item["kind"], 0) + 1
                if per_kind[item["kind"]] <= MAX_PER_KIND:
                    kept.append(item)
            row["findings"] = kept
            row["counts"] = per_kind
            row["broken"] = sum(1 for f in findings if f["level"] == "broken")
            row["weak"] = sum(1 for f in findings if f["level"] == "weak")
            result["sizes"].append(row)
            result["broken"] += row["broken"]
            result["weak"] += row["weak"]
            result["checked"] += row["checked"]
            result["blocked_outside"] += len(events["blocked"])
    finally:
        try:
            if browser is not None:
                await browser.close()
        finally:
            await driver.stop()
    result["broken_sizes"] = [r["name"] for r in result["sizes"] if r["broken"]]
    result["weak_sizes"] = [r["name"] for r in result["sizes"] if r["weak"] and not r["broken"]]
    if out:
        (out / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def summary(result, limit=3000):
    """A short text account of a check, broken first."""
    lines = [f"{result['url']}: {len(result['sizes'])} sizes, {result['checked']} elements checked, "
             f"{len(result['broken_sizes'])} sizes broken, {len(result['weak_sizes'])} weak "
             f"({result['broken']} broken and {result['weak']} weak findings)."]
    for row in result["sizes"]:
        if not row["findings"]:
            continue
        counts = ", ".join(f"{k} {v}" for k, v in sorted(row["counts"].items()))
        lines.append(f"- {row['name']} {row['width']}x{row['height']}: {counts}")
        for item in [f for f in row["findings"] if f["level"] == "broken"][:3]:
            lines.append(f"    {item['kind']}: {item['where']} {item['text'][:50]!r} {item['detail']}".rstrip())
    text = "\n".join(lines)
    return text if len(text) <= limit else text[:limit - 20] + "\n... (cut)"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.ui_check", description=__doc__.split("\n\n")[0])
    parser.add_argument("url")
    parser.add_argument("--sizes", default="", help=f"comma list of {', '.join(SIZE_NAMES)}, phones, desktops")
    parser.add_argument("--team", default="", help="file the result as evidence for this Nova team")
    parser.add_argument("--ask", default="", help="the spec ask this check proves (with --team)")
    parser.add_argument("--out", default="", help="folder for the pictures and result.json (without --team)")
    parser.add_argument("--data", default=str(ROOT / "data"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.team:
            from app import evidence
            folder = evidence.Folder(args.data, args.team, create=False)
            result = folder.ui_check(url=args.url, sizes=args.sizes or None, ask=args.ask, by="cli",
                                     run=lambda **kw: asyncio.run(check(**kw)))
        else:
            result = asyncio.run(check(args.url, args.sizes or None, args.out or None))
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"ui_check: {exc}", file=sys.stderr)
        return 2
    print(summary(result))
    return 1 if result["broken"] else 0


if __name__ == "__main__":
    sys.exit(main())
