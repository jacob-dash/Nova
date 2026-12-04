"""!gravatar EMAIL: the public Gravatar profile tied to an email address.
Gravatar is asked by the SHA-256 hash of the trimmed, lowercased address, so
the address itself never leaves this machine. An optional key "gravatar"
(common.key) is sent as a Bearer token for a higher rate limit."""
import hashlib
import re

from .common import LookupError_, clean, failure, get_json, key, lines_text, one_word, rows

PROFILE = "https://api.gravatar.com/v3/profiles/{}"
USAGE = "Use `!gravatar EMAIL` with one email address, like `!gravatar someone@example.com`."
EMAIL = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+")
SHOWN_ACCOUNTS = 10


def normalize(text):
    email = one_word(text, USAGE).strip().lower()
    if email.startswith("mailto:"):
        email = email[7:]
    if not EMAIL.fullmatch(email):
        raise LookupError_("That is not an email address. " + USAGE)
    return email


def digest(email):
    return hashlib.sha256(email.encode("utf-8")).hexdigest()


def render(hashed, data):
    job = " at ".join(p for p in (clean(data.get("job_title")), clean(data.get("company"))) if p)
    lines = [f"Gravatar profile: {clean(data.get('display_name')) or '(no display name)'}"]
    lines += rows([("Profile", data.get("profile_url")), ("Avatar", data.get("avatar_url")),
                   ("Location", data.get("location")), ("Job", job), ("Pronouns", data.get("pronouns")),
                   ("About", data.get("description"))])
    accounts = [a for a in data.get("verified_accounts") or [] if isinstance(a, dict) and not a.get("is_hidden")]
    if accounts:
        lines.append(f"Verified accounts ({len(accounts)}):")
        for a in accounts[:SHOWN_ACCOUNTS]:
            service = clean(a.get("service_label") or a.get("service_type")) or "account"
            lines.append(f"- {service}: {clean(a.get('url'), 200) or '(no link)'}")
    links = [l for l in data.get("links") or [] if isinstance(l, dict)]
    if links:
        lines.append("Links:")
        for l in links[:SHOWN_ACCOUNTS]:
            lines.append(f"- {clean(l.get('label')) or 'link'}: {clean(l.get('url'), 200)}")
    lines.append(f"Hash (SHA-256): {hashed}")
    lines.append("Source: Gravatar public profile API, asked by hash only. A profile is what its owner chose to publish.")
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        hashed = digest(normalize(text))
        token = key(getattr(ctx, "cfg", None) if ctx else {}, "gravatar")
        headers = {"Authorization": f"Bearer {token}"} if token else None
        data = await get_json(PROFILE.format(hashed), headers=headers)
        if not isinstance(data, dict):
            return lines_text([f"No public Gravatar profile for that email (hash {hashed}).",
                               "Source: Gravatar public profile API, asked by hash only."])
        return render(hashed, data)
    except Exception as e:
        return failure("The Gravatar lookup", e)
