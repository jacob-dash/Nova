"""TinEye reverse-image search with bounded, metadata-free uploads."""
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
MANUAL = [{"name": "TinEye", "url": TINEYE}, {"name": "Google Lens", "url": "https://lens.google.com/"}]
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


async def lookup(ctx, *, image_url="", path="", image_data=None, limit=5, manual=False):
    label = "supplied image"
    if manual:
        return source_result("tineye", label, TINEYE, "Open a visual search provider and choose an image there.",
                      MANUAL, "manual")
    if sum((bool(image_url), bool(path), image_data is not None)) != 1:
        raise ValueError("Choose one image URL, local file, or attachment.")
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("The result limit must be between 1 and 10.")
    token = osint.key(ctx, "tineye")
    if not token:
        return source_result("tineye", label, TINEYE, "Set TINEYE_API_KEY or tineye_key_file for automatic search, or open a provider for manual search.",
                      MANUAL, "needs_setup")
    try:
        if image_url:
            _, _, image_data, _ = await public_fetch.fetch(
                image_url, MAX_IMAGE, lambda kind: not kind or kind.startswith("image/") or kind == "application/octet-stream")
        elif path:
            image_data = await asyncio.to_thread(_read_image, path)
        jpeg = await asyncio.to_thread(_jpeg, image_data)
    except (OSError, httpx.HTTPError, TimeoutError, Image.DecompressionBombError):
        return source_result("tineye", label, TINEYE, "Could not read the image. Use a JPEG, PNG, GIF, or WebP within the size limits.",
                      status="error")
    except ValueError as exc:
        return source_result("tineye", label, TINEYE, str(exc)[:300], status="error")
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
