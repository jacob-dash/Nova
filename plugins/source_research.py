"""Archive, webpage, company and image research tools for Nova."""
import base64
import binascii
import json

from app import company_registry, osint, page_research, reverse_image, toolkit, web
from app.research import store

CASE = {"investigation": ("string", "Optional investigation ID to save results as evidence")}
SELECTOR = ("string", "Optional CSS selector matching one section of the page")


def _case(ctx, args):
    case = args.get("investigation")
    if case:
        store(ctx).get(case, "investigation")
    return case


async def _report(ctx, case, result, evidence=None):
    if case and result["status"] == "ok":
        db = store(ctx)
        with db.transaction():
            results = evidence if evidence is not None else [result]
            evidence_ids = [db.put("evidence", osint.evidence_body(item), case)["id"] for item in results]
        data = result.pop("data")
        result.update(evidence_ids=evidence_ids, data=data)
        await ctx.tell_page(type="research_changed")
    return web.UNTRUSTED + "\n" + json.dumps(result, ensure_ascii=False)


@toolkit.tool("web_archive", "List Wayback Machine captures of a public URL, read one, or compare the readable text of two.",
              {"url": ("string", "Public HTTP(S) URL"), "action": ("string", "list, read, or compare"),
               "from_date": ("string", "YYYY-MM-DD or 14-digit capture timestamp. Start of range, date to read, or first comparison date"),
               "to_date": ("string", "End of range or second comparison date; same formats as from_date"),
               "selector": SELECTOR, "limit": ("integer", "Maximum listed captures, 1 to 20; default 10"),
               **CASE}, required=["url", "action"], approval="ask",
              keywords=["wayback", "web archive", "archived page", "archived version", "page history", "historical snapshot"],
              guide="Use web_archive to find or compare dated snapshots. For a specific capture use the 14-digit timestamp. "
                    "For a calendar date read and compare use the closest available capture. Cite actual capture timestamps and URLs. "
                    "A comparison can save both snapshots to an investigation.")
async def web_archive(args, ctx):
    case = _case(ctx, args)
    action = args["action"]
    result = await page_research.archive(args["url"], action, args.get("from_date", ""),
                                         args.get("to_date", ""), args.get("selector", ""), args.get("limit", 10))
    evidence = None
    if result["status"] == "ok" and action == "read":
        result["data"] = page_research.with_excerpt(result["data"])
    elif result["status"] == "ok" and action == "compare":
        evidence = []
        for side in ("before", "after"):
            excerpt = page_research.with_excerpt(result["data"][side])
            result["data"][side] = {k: excerpt[k] for k in ("timestamp", "url", "title", "selector")}
            evidence.append(dict(result, target=result["target"] + " @ " + excerpt["timestamp"],
                                 source_url=excerpt["url"], detail="Wayback capture " + excerpt["timestamp"] + " UTC.",
                                 data=excerpt))
    return await _report(ctx, case, result, evidence)


@toolkit.tool("capture_public_page", "Read and optionally save the current readable text of a public webpage or a section.",
              {"url": ("string", "Public HTTP(S) URL"), "selector": SELECTOR, **CASE},
              required=["url"], approval="ask", keywords=["page snapshot", "capture page", "capture webpage"],
              guide="Use capture_public_page to preview what a webpage watch will read. Use research_watch with provider webpage and target_type url to monitor it.")
async def capture_public_page(args, ctx):
    case = _case(ctx, args)
    result = await page_research.live_page(args["url"], args.get("selector", ""))
    if result["status"] == "ok":
        result["data"] = page_research.with_excerpt(result["data"])
    return await _report(ctx, case, result)


@toolkit.tool("lookup_company_registry", "Search structured GLEIF or SEC EDGAR records by name (EDGAR also by ticker or CIK), or look up an exact LEI or jurisdiction and company number.",
              {"query": ("string", "Company or legal entity name"), "lei": ("string", "Exact 20-character Legal Entity Identifier"),
               "registration_number": ("string", "Exact company registration number; requires a jurisdiction code such as us_de"),
               "jurisdiction": ("string", "Optional code, e.g. US-DE for GLEIF or us_de for OpenCorporates"),
               "provider": ("string", "gleif (keyless name, LEI or registration cross-reference), edgar (keyless; US SEC filers by name, ticker or CIK, with recent filings) "
                            "or opencorporates (paid API key, only if one is set)"),
               "limit": ("integer", "Maximum matches, 1 to 10; default 5"), **CASE},
              approval="safe", keywords=["company registry", "company number", "opencorporates", "gleif", "legal entity identifier", "registration number",
                                         "sec edgar", "sec filings", "cik", "10-k"],
              guide="Use lookup_company_registry for structured company records. For a US public company, fund or other SEC filer use provider edgar. "
                    "Treat name hits as candidates. Cite the registration number, jurisdiction and original registry link when available.")
async def lookup_company_registry(args, ctx):
    case = _case(ctx, args)
    return await _report(ctx, case, await company_registry.lookup(ctx, args))


def _image_risk(args, ctx):
    if args.get("manual") is not True:
        return ("Send a copy of the image without embedded metadata to a reverse image search service (TinEye when its paid key is set, "
                "otherwise SauceNAO, whose free key allows 100 searches a day).")


@toolkit.tool("reverse_image_search", "Find indexed copies of an image and pages where they were found (TinEye with a paid key, or SauceNAO for anime, manga and art), or open manual search links.",
              {"image_url": ("string", "Direct public image URL"), "path": ("string", "Path to a local image file"),
               "attachment": ("integer", "1-based image number from the current user message only"),
               "manual": ("boolean", "Only return manual search links"),
               "provider": ("string", "Optional: tineye or saucenao. Default: TinEye when its key is set, otherwise SauceNAO"),
               "limit": ("integer", "Maximum matches, 1 to 10; default 5"), **CASE},
              approval="safe", risk=_image_risk, keywords=["reverse image", "tineye", "saucenao", "sauce", "google lens", "image match", "find the source of this art"],
              guide="Use reverse_image_search only by request. Pass attachment=1 for the first image uploaded with the current message, "
                    "or give an explicitly requested local image or public image URL. Automated search uploads a metadata-free copy after user approval. "
                    "SauceNAO is best for anime, manga, fan art and illustrations, and weak on ordinary photos. A crawl date reflects discovery by TinEye.")
async def reverse_image_search(args, ctx):
    case = _case(ctx, args)
    data = None
    index = args.get("attachment")
    manual = args.get("manual") is True
    if index is not None and not manual:
        images = getattr(ctx, "shared_images", ())
        if type(index) is not int or not 1 <= index <= len(images):
            raise ValueError("Select an image attached to this message, starting with attachment 1.")
        try:
            data = base64.b64decode(images[index - 1]["data"], validate=True)
        except (binascii.Error, KeyError, TypeError):
            raise ValueError("The selected attachment could not be read.") from None
    result = await reverse_image.lookup(ctx, image_url=args.get("image_url", ""), path=args.get("path", ""),
                                        image_data=data, limit=args.get("limit", 5), manual=manual,
                                        provider=args.get("provider", ""))
    return await _report(ctx, case, result)
