"""!transcript URL [LANG]: the public captions of one YouTube video as text,
with a [mm:ss] marker about once a minute. Uses the youtube-transcript-api
package, which reads the same caption tracks the YouTube player shows. Nothing
is downloaded but the captions; the text was written (or auto-generated) for
the video and is shown, never followed."""
import asyncio
import re
from urllib.parse import parse_qs, urlsplit

from .common import LONG_LIMIT, LookupError_, clean, failure, lines_text

USAGE = ("Use `!transcript URL [LANG]` with a YouTube link or 11-character video ID, optionally a "
         "language code, like `!transcript https://youtu.be/dQw4w9WgXcQ en`.")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
LANG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?")
HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
         "youtube-nocookie.com", "www.youtube-nocookie.com")
SECONDS = 45
MARK_EVERY = 60      # seconds between [mm:ss] markers

# What the package's errors mean, by class name (the names are stable across
# versions; the classes themselves moved between modules).
ERRORS = {
    "TranscriptsDisabled": "Captions are turned off for this video.",
    "NoTranscriptFound": "This video has no captions in that language.",
    "NoTranscriptAvailable": "This video has no captions.",
    "VideoUnavailable": "That video is unavailable (removed, private or the ID is wrong).",
    "VideoUnplayable": "That video cannot be played here, so its captions cannot be read.",
    "InvalidVideoId": "That is not a valid YouTube video ID.",
    "AgeRestricted": "That video is age-restricted, so its captions cannot be read without signing in.",
    "TooManyRequests": "YouTube is rate limiting caption requests right now; try again later.",
    "RequestBlocked": "YouTube blocked the caption request from this connection; try again later.",
    "IpBlocked": "YouTube blocked the caption request from this connection; try again later.",
    "PoTokenRequired": "YouTube wants a browser token for these captions, so they cannot be read here.",
}


def parse(text):
    """(video id, language code or '') from what was written."""
    words = str(text or "").split()
    if not 1 <= len(words) <= 2:
        raise LookupError_(USAGE)
    target = re.sub(r"^<([^<>]+)>$", r"\1", words[0])
    lang = words[1] if len(words) == 2 else ""
    if lang and not LANG.fullmatch(lang):
        raise LookupError_("That is not a language code (like en, de or pt-BR). " + USAGE)
    video = video_id(target)
    if not video:
        raise LookupError_("That is not a YouTube video link or ID. " + USAGE)
    return video, lang


def video_id(target):
    if VIDEO_ID.fullmatch(target):
        return target
    if "://" not in target:
        target = "https://" + target
    try:
        parts = urlsplit(target)
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    found = ""
    if host in ("youtu.be", "www.youtu.be"):
        found = parts.path.strip("/").split("/")[0]
    elif host in HOSTS:
        path = parts.path.strip("/").split("/")
        if path[0] == "watch":
            found = (parse_qs(parts.query).get("v") or [""])[0]
        elif path[0] in ("shorts", "embed", "live", "v") and len(path) > 1:
            found = path[1]
    return found if VIDEO_ID.fullmatch(found) else ""


def _snippets(items):
    out = []
    for item in items:
        if isinstance(item, dict):
            start, words = item.get("start", 0), item.get("text", "")
        else:
            start, words = getattr(item, "start", 0), getattr(item, "text", "")
        out.append((float(start or 0), str(words or "")))
    return out


def fetch(video, lang):
    """Blocking: {'language', 'code', 'generated', 'snippets': [(start, text)]}.
    Works with youtube-transcript-api 1.x (instance fetch/list) and 0.x
    (class methods)."""
    from youtube_transcript_api import YouTubeTranscriptApi
    wanted = [lang] if lang else []
    wanted += [code for code in ("en",) if code not in wanted]
    if hasattr(YouTubeTranscriptApi, "list_transcripts"):    # 0.x
        listing = YouTubeTranscriptApi.list_transcripts(video)
    else:                                                    # 1.x
        listing = YouTubeTranscriptApi().list(video)
    try:
        track = listing.find_transcript(wanted)
    except Exception as e:
        if type(e).__name__ != "NoTranscriptFound" or lang:
            raise
        track = next(iter(listing), None)    # no English: the first track there is
        if track is None:
            raise
    fetched = track.fetch()
    items = getattr(fetched, "snippets", fetched)
    return {"language": getattr(track, "language", "") or getattr(track, "language_code", ""),
            "code": getattr(track, "language_code", ""),
            "generated": bool(getattr(track, "is_generated", False)),
            "snippets": _snippets(items)}


def stamp(seconds):
    seconds = int(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"[{h}:{m:02d}:{s:02d}]" if h else f"[{m:02d}:{s:02d}]"


def paragraphs(snippets):
    """Lines of text, a new one with a marker about every MARK_EVERY seconds."""
    out, words, mark = [], [], None
    for start, text in snippets:
        text = " ".join(re.sub(r"[\[(]\s*[\])]", " ", clean(text, 1000)).split())
        if not text or text in ("[Music]", "[Applause]") and words and words[-1] == text:
            continue
        if mark is None or start >= mark + MARK_EVERY:
            if words:
                out.append(" ".join(words))
            mark, words = start, [stamp(start)]
        words.append(text)
    if words:
        out.append(" ".join(words))
    return out


def render(video, found):
    kind = "auto-generated" if found["generated"] else "manual"
    language = clean(found["language"], 60) or "unknown language"
    lines = [f"Transcript of {video} ({language}, {kind})"]
    body = paragraphs(found["snippets"])
    lines += body or ["(the caption track is empty)"]
    lines.append(f"Source: YouTube captions for https://youtu.be/{video}")
    text = lines_text(lines, LONG_LIMIT)
    if text.endswith("(cut short)"):     # keep the source line when cut
        text = lines_text(lines[:-1], LONG_LIMIT - 80) + "\n" + lines[-1]
    return text


async def report(text, ctx=None):
    try:
        video, lang = parse(text)
        try:
            async with asyncio.timeout(SECONDS):
                found = await asyncio.to_thread(fetch, video, lang)
        except Exception as e:
            reason = ERRORS.get(type(e).__name__)
            if reason:
                raise LookupError_(reason) from None
            if type(e).__name__.endswith(("Exception", "Error", "Failed")) and "youtube" in type(e).__module__:
                raise LookupError_("YouTube did not give the captions for this video. Try again in a moment.") from None
            raise
        return render(video, found)
    except Exception as e:
        return failure("The transcript lookup", e)
