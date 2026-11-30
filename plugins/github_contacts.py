"""Bounded public GitHub contact discovery with provenance; no sign-in or sending."""
import asyncio
import base64
import json
import re
from urllib.parse import quote, urlsplit

import httpx
from app import toolkit, web

EMAIL = re.compile(r"(?<![\w.+-])[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9.-]*[A-Z0-9])?\.[A-Z]{2,63}(?![\w-])", re.I)


def _target(value):
    parts = urlsplit(str(value or "").strip())
    if (parts.scheme != "https" or parts.hostname != "github.com" or parts.username or
            parts.password or parts.port not in (None, 443)):
        raise ValueError("Give an https://github.com/USER or https://github.com/OWNER/REPO link.")
    segments = parts.path.strip("/").split("/")
    if not segments or not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,38})", segments[0]):
        raise ValueError("The link does not identify a GitHub account.")
    owner = segments[0]
    repo = segments[1].removesuffix(".git") if len(segments) > 1 else None
    if repo is not None and (repo in (".", "..") or not re.fullmatch(r"[\w.-]{1,100}", repo, re.ASCII)):
        raise ValueError("The link does not identify a GitHub repository.")
    return owner, repo


async def _api(path):
    url = "https://api.github.com/" + path
    status, _, body, _ = await web._get(url, "application/vnd.github+json")
    if status in (403, 429):
        raise ValueError("GitHub rate limit or access restriction; try again later.")
    if status == 404:
        raise ValueError("Public GitHub resource not found (it may be private or absent).")
    if status >= 400:
        raise ValueError(f"GitHub returned HTTP {status}.")
    return json.loads(body)


@toolkit.tool(
    "github_contact_emails",
    "Find emails published on a public GitHub profile or repository: profile email/bio, repository README "
    "and up to 30 recent commits. Returns source links and separates historical commit addresses from "
    "published contact information. Does not send messages or access private data.",
    {"url": ("string", "Public https://github.com/USER or /OWNER/REPO link; deeper links inspect the parent repository"),
     "include_commits": ("boolean", "Optional, true by default. Inspect up to 30 recent commits for author/committer emails")},
    required=["url"], approval="safe", keywords=["github", "contact email", "email addresses"],
    guide="Use github_contact_emails when asked to find contact emails from a supplied GitHub link. "
    "Give source links and distinguish published contact candidates from commit attribution. "
    "Emails may be stale, forged or belong to someone else; never assert verified ownership. "
    "GitHub noreply addresses are not contactable. No result is not proof that no email exists; the search is bounded.",
)
async def github_contact_emails(args, ctx):
    found, notes, checked = {}, [], []
    noreply = set()

    def collect(text, source, kind):
        for email in EMAIL.findall(str(text or "")[:150000]):
            key = email.lower()
            if key.endswith("@users.noreply.github.com") or key.endswith("@noreply.github.com"):
                noreply.add(key)
                continue
            if key not in found and len(found) >= 100:
                continue
            row = found.setdefault(key, {"email": email, "evidence": []})
            evidence = {"source": source, "kind": kind}
            if evidence not in row["evidence"] and len(row["evidence"]) < 8:
                row["evidence"].append(evidence)

    async def fetch(path):
        try:
            data = await _api(path)
            checked.append("https://api.github.com/" + path)
            return data
        except (ValueError, web.WebError, httpx.HTTPError, OSError) as exc:
            notes.append(f"{path}: {str(exc)[:200]}")
            return None

    try:
        owner, repo = _target(args.get("url"))
        root = f"https://github.com/{owner}" + (f"/{repo}" if repo else "")
        async with asyncio.timeout(40):
            profile = await fetch("users/" + quote(owner, safe=""))
            if isinstance(profile, dict):
                for field in ("email", "bio"):
                    collect(profile.get(field), f"https://github.com/{owner}", "public profile " + field)
            if repo:
                api_root = f"repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
                readme = await fetch(api_root + "/readme")
                if isinstance(readme, dict) and readme.get("encoding") == "base64":
                    try:
                        if int(readme.get("size", 0)) > 100000:
                            notes.append("README exceeds 100 KB; skipped.")
                        else:
                            content = base64.b64decode(readme.get("content", "")).decode("utf-8", "replace")
                            collect(content, readme.get("html_url") or root + "#readme", "README contact candidate")
                    except (ValueError, TypeError):
                        notes.append("README content could not be decoded.")
                if args.get("include_commits") is not False:
                    commits = await fetch(api_root + "/commits?per_page=30")
                    if isinstance(commits, list):
                        for item in commits[:30]:
                            if not isinstance(item, dict):
                                continue
                            commit = item.get("commit") or {}
                            source = item.get("html_url") or root
                            for role in ("author", "committer"):
                                person = commit.get(role) or {}
                                collect(person.get("email"), source, "historical commit " + role + " (unverified attribution)")
                notes.append("Inspected parent repository README and up to 30 default-branch commits; no full code/history or contributor crawl.")
            else:
                notes.append("Profile only; repositories and account event history were not searched.")
    except TimeoutError:
        notes.append("40-second time limit reached; partial results only.")
    except ValueError as exc:
        return f"GitHub contact lookup failed: {exc}"
    return (f"{web.UNTRUSTED}\nPublic GitHub email candidates; ownership/deliverability not verified. "
            "Commit addresses can be old, forged or unrelated to current contact preferences. "
            "No emails sent. No matches does not prove no email exists.\n" +
            json.dumps({"emails": list(found.values()), "excluded_noreply_addresses": len(noreply),
                        "checked": checked, "notes": notes}, ensure_ascii=False))
