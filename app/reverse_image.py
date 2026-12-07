"""Reverse-image search with bounded, metadata-free uploads: TinEye (paid key)
or SauceNAO (free key, strongest on anime, art and manga)."""
import asyncio
import io
import json
from pathlib import Path

import httpx
from PIL import Image, ImageOps

from . import osint, public_fetch
from .osint import source_result

TINEYE = "https://tineye.com/"
SEARCH = "https://api.tineye.com/rest/search/"
SAUCENAO = "https://saucenao.com/"
SAUCENAO_SEARCH = "https://saucenao.com/search.php"
SAUCENAO_MIN = 50.0   # similarity below this is noise
MANUAL = [{"name": "TinEye", "url": TINEYE}, {"name": "Google Lens", "url": "https://lens.google.com/"},
          {"name": "SauceNAO", "url": SAUCENAO}]
PROVIDERS = ("tineye", "saucenao")
MAX_IMAGE = 8 * 1024 * 1024


def _read_image(value):
    if not value or value.startswith(("\\\\", "//")) or "://" in value:
        raise ValueError("Give a local image file.")
    path = Path(value).expanduser().resolve(strict=True)
    if str(path).startswith(("\\\\", "//")) or not path.is_file():
        raise ValueError("Give a regular local image file.")
    with path.open("rb") as file:
        return file.read(MAX_IMAGE + 1)


def _jpeg(raw):
    if len(raw) > MAX_IMAGE:
        raise ValueError("The image exceeds 8 MiB.")
    with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "GIF", "WEBP")) as original:
        if original.width * original.height > 24_000_000:
            raise ValueError("The image exceeds 24 megapixels.")
        image = ImageOps.exif_transpose(original).convert("RGBA")
    image.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
    clean = Image.new("RGB", image.size, "white")
    clean.paste(image, mask=image.getchannel("A"))
    out = io.BytesIO()
    clean.save(out, "JPEG", quality=92)
    return out.getvalue()


async def _search(api_key, data, limit):
    async with asyncio.timeout(35):
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=20) as client:
            async with client.stream("POST", SEARCH, headers={"x-api-key": api_key},
                                     data={"limit": str(limit), "sort": "score", "order": "desc"},
                                     files={"image_upload": ("image.jpg", data, "image/jpeg")}) as response:
                if response.status_code in (401, 403):
                    raise ValueError("TinEye denied access. Check the API key and search credits.")
                if response.status_code in (402, 429):
                    raise ValueError("TinEye reported a credit or rate limit.")
                if response.status_code != 200:
                    raise ValueError(f"TinEye returned HTTP {response.status_code}.")
                payload = json.loads(await public_fetch.read_body(response, osint.MAX_BYTES))
    if payload.get("code") != 200 or not isinstance(payload.get("results", {}).get("matches"), list):
        raise ValueError("TinEye did not return a valid match list.")
    return payload


async def _saucenao(api_key, data, limit):
    async with asyncio.timeout(35):
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=20) as client:
            # hide=2 leaves out results SauceNAO flags as explicit or suspected explicit.
            async with client.stream("POST", SAUCENAO_SEARCH,
                                     params={"output_type": "2", "api_key": api_key, "numres": str(limit), "db": "999", "hide": "2"},
                                     files={"file": ("image.jpg", data, "image/jpeg")}) as response:
                if response.status_code in (401, 403):
                    raise ValueError("SauceNAO denied access. Check the API key.")
                if response.status_code == 429:
                    raise ValueError("SauceNAO's search limit was reached (4 per 30 seconds, 100 a day on the free key). Try later.")
                if response.status_code != 200:
                    raise ValueError(f"SauceNAO returned HTTP {response.status_code}.")
                payload = json.loads(await public_fetch.read_body(response, osint.MAX_BYTES))
    header = payload.get("header") or {}
    if header.get("status") != 0 and not payload.get("results"):
        raise ValueError("SauceNAO could not search this image" + (" (its search limit may be used up)." if (header.get("status") or 0) < 0 else "."))
    if not isinstance(payload.get("results") or [], list):
        raise ValueError("SauceNAO did not return a valid match list.")
    return payload


def _saucenao_matches(payload, limit):
    matches = []
    for entry in payload.get("results") or []:
        head, data = entry.get("header") or {}, entry.get("data") or {}
        try:
            score = float(head.get("similarity"))
        except (TypeError, ValueError):
            continue
        if head.get("hidden") or score < SAUCENAO_MIN:
            continue
        creator = data.get("creator") or data.get("member_name") or data.get("author_name") or data.get("artist") or ""
        if isinstance(creator, list):
            creator = ", ".join(str(c) for c in creator[:3])
        matches.append({"index": str(head.get("index_name") or "").split(" - ")[0][:80], "score": score,
                        "title": str(data.get("title") or data.get("source") or data.get("material") or data.get("eng_name") or "")[:200],
                        "creator": str(creator)[:120],
                        "pages": [{"url": url} for raw in (data.get("ext_urls") or [])[:4]
                                  if (url := public_fetch.source_link(raw))]})
        if len(matches) >= limit:
            break
    return matches


async def lookup(ctx, *, image_url="", path="", image_data=None, limit=5, manual=False, provider=""):
    label = "supplied image"
    if manual:
        return source_result("tineye", label, TINEYE, "Open a visual search provider and choose an image there.",
                      MANUAL, "manual")
    if sum((bool(image_url), bool(path), image_data is not None)) != 1:
        raise ValueError("Choose one image URL, local file, or attachment.")
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("The result limit must be between 1 and 10.")
    provider = str(provider or "").strip().lower()
    if provider and provider not in PROVIDERS:
        raise ValueError("provider must be tineye or saucenao.")
    keys = {p: osint.key(ctx, p) for p in PROVIDERS}
    # TinEye when its paid key is set, else SauceNAO; an explicit choice wins.
    provider = provider or ("tineye" if keys["tineye"] or not keys["saucenao"] else "saucenao")
    home = TINEYE if provider == "tineye" else SAUCENAO
    token = keys[provider]
    if not token:
        return source_result(provider, label, home, f"Set {provider.upper()}_API_KEY or %LOCALAPPDATA%\\waifu\\{provider}.key for automatic search, "
                             "or open a provider for manual search.", MANUAL, "needs_setup")
    try:
        if image_url:
            _, _, image_data, _ = await public_fetch.fetch(
                image_url, MAX_IMAGE, lambda kind: not kind or kind.startswith("image/") or kind == "application/octet-stream")
        elif path:
            image_data = await asyncio.to_thread(_read_image, path)
        jpeg = await asyncio.to_thread(_jpeg, image_data)
    except (OSError, httpx.HTTPError, TimeoutError, Image.DecompressionBombError):
        return source_result(provider, label, home, "Could not read the image. Use a JPEG, PNG, GIF, or WebP within the size limits.",
                      status="error")
    except ValueError as exc:
        return source_result(provider, label, home, str(exc)[:300], status="error")
    if provider == "saucenao":
        try:
            matches = _saucenao_matches(await _saucenao(token, jpeg, limit), limit)
        except (httpx.HTTPError, TimeoutError, TypeError, AttributeError, json.JSONDecodeError):
            return source_result(provider, label, home, "SauceNAO could not be reached or returned an unreadable response.", status="error")
        except ValueError as exc:
            return source_result(provider, label, home, str(exc)[:300], status="error")
        return {**source_result(provider, label, home,
                                "SauceNAO indexes anime, manga, art sites (Pixiv, DeviantArt, Danbooru and others) and some film; it is weak on "
                                f"ordinary photos. Score is similarity in percent; matches under {SAUCENAO_MIN:.0f} are left out, as are results it flags explicit.",
                                matches, "ok" if matches else "not_found"), "confidence": "candidate"}
    try:
        payload = await _search(token, jpeg, limit)
        matches = []
        for entry in payload["results"]["matches"][:limit]:
            matches.append({"domain": str(entry.get("domain") or "")[:240], "score": entry.get("score"),
                            "image_url": public_fetch.source_link(entry.get("image_url")),
                            "pages": [{"url": url, "crawl_date": str(row.get("crawl_date") or "")[:30]}
                                      for row in (entry.get("backlinks") or [])[:4]
                                      if (url := public_fetch.source_link(row.get("backlink")))]})
    except (httpx.HTTPError, TimeoutError, TypeError, AttributeError, json.JSONDecodeError):
        return source_result("tineye", label, TINEYE, "TinEye could not be reached or returned an unreadable response.",
                      status="error")
    except ValueError as exc:
        return source_result("tineye", label, TINEYE, str(exc)[:300], status="error")
    return {**source_result("tineye", label, TINEYE, "Crawl dates record when TinEye found the image. Matches can help trace reuse; the original may be absent from the index.",
                     matches, "ok" if matches else "not_found"), "confidence": "candidate"}
