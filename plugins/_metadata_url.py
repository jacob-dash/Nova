"""Bounded original-file downloads for Discord metadata lookups."""
import asyncio
from pathlib import Path
import tempfile
from urllib.parse import unquote, urlsplit

import httpx
from app import web

MAX_BYTES = 25 * 1024 * 1024
SECONDS = 35
SUFFIXES = set(".jpg .jpeg .png .webp .tif .tiff .gif .bmp .ico .mp4 .mov .mkv .avi .webm .wmv .m4v .mp3 .wav .flac .ogg .m4a .docx .xlsx .pptx .docm .xlsm .pptm .odt .ods .odp .pdf".split())
MIME_SUFFIXES = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/tiff": ".tiff", "image/gif": ".gif", "image/bmp": ".bmp",
    "application/pdf": ".pdf", "video/mp4": ".mp4", "video/quicktime": ".mov",
    "video/webm": ".webm", "audio/mpeg": ".mp3", "audio/wav": ".wav",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
}


def _suffix(url, kind, head):
    # Detect images independently of URL extensions and server MIME guesses.
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return ".tiff"
    if head.startswith(b"%PDF-"):
        return ".pdf"
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower()
    return suffix if suffix in SUFFIXES else MIME_SUFFIXES.get(kind)


async def inspect_url(url, inspector, ctx):
    """Fetch only public HTTP(S) originals, inspect locally, always remove the copy."""
    try:
        url = str(url).strip().removeprefix("<").removesuffix(">")
        async with asyncio.timeout(SECONDS):
            with tempfile.TemporaryDirectory(prefix="nova-url-metadata-") as folder:
                target = Path(folder) / "download"
                async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                             timeout=httpx.Timeout(12, connect=8), headers=web.HEADERS) as client:
                    for hop in range(web.MAX_REDIRECTS + 1):
                        await web._check_public(url)
                        async with client.stream("GET", url) as response:
                            if response.status_code in (301, 302, 303, 307, 308):
                                location = response.headers.get("location")
                                if not location or hop == web.MAX_REDIRECTS:
                                    raise ValueError("Missing redirect destination or too many redirects.")
                                url = str(response.url.join(location))
                                continue
                            response.raise_for_status()
                            kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                            if kind in ("text/html", "application/xhtml+xml"):
                                raise ValueError("That link is a webpage. Give a direct image/video/document file URL (copy the image address).")
                            declared = response.headers.get("content-length")
                            if declared and int(declared) > MAX_BYTES:
                                raise ValueError("File exceeds the 25 MB download limit.")
                            size, head = 0, b""
                            with target.open("wb") as output:
                                async for chunk in response.aiter_bytes():
                                    size += len(chunk)
                                    if size > MAX_BYTES:
                                        raise ValueError("File exceeds the 25 MB download limit.")
                                    head = (head + chunk)[:512] if len(head) < 512 else head
                                    output.write(chunk)
                            if head.lstrip().lower().startswith((b"<!doctype html", b"<html")):
                                raise ValueError("Downloaded a webpage; use a direct file URL instead.")
                            suffix = _suffix(str(response.url), kind, head)
                            if not suffix:
                                raise ValueError("Unsupported file format. Give a direct image, video, audio, PDF or Office document URL.")
                            final = str(response.url)
                            break
                original = target.with_suffix(suffix)
                target.rename(original)
                result = await asyncio.to_thread(inspector, {"path": str(original)}, ctx)
                # The local inspector emits JSON; hide the temporary filename in both representations.
                import json
                result = result.replace(json.dumps(str(original))[1:-1], "[downloaded original]").replace(str(original), "[downloaded original]")
                return (f"Source: {final}\nDownloaded original bytes without resizing. Metadata may already be stripped; "
                        "missing data cannot be recovered. Filesystem timestamps describe this download.\n" + result)
    except (ValueError, web.WebError, httpx.HTTPError, OSError, TimeoutError) as exc:
        return f"URL metadata lookup failed: {exc}"
