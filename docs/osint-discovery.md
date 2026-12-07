# Public-source discovery

Restart Nova and the Discord bridge to load `plugins/osint_discovery.py` and
the new shortcuts. They run the same handlers, without a language model for
explicit Discord commands. Existing owner checks still apply. Results suppress
Discord mentions and include source/coverage notes.

## Commands

- `!emails example.com` → `domain_email_search`: find exact-domain email
  candidates in up to six public search snippets, deduplicated with evidence
  URLs. Uses the existing `ddgs` dependency; no paid account needed. The domain
  goes to the search provider. Does not crawl the target or send mail.
- `!emailinfo user@example.com` or `!emailinfo example.com` →
  `email_domain_info`: public MX, SPF and DMARC records through Cloudflare DNS
  over HTTPS. Only the domain is sent, even when given an email. DNS failure,
  NXDOMAIN and empty answers remain distinguishable. Null MX is noted; neither
  MX nor SPF establishes whether an individual mailbox exists.
- `!identity GITHUB_USERNAME` → `github_identity_links`: up to 30 linked social
  accounts and 30 public GPG keys with key IDs, expiry, published emails and API
  evidence URLs. Sends the username to GitHub's public API. GitHub's `verified`
  email field describes GitHub's assertion, not real-world identity. No
  recursive search or automatic following of discovered accounts.
- `!harvest example.com` or `!harvest example.com crtsh,certspotter` →
  `harvest_domain`: optional local theHarvester. Alias `!theharvester`.
- `!blackbird EMAIL` or `!blackbird USERNAME` → `blackbird_account_search`:
  Blackbird in its own venv. Emails use Blackbird's own sign-up checks (about
  15 sites); usernames use the WhatsMyName list (about 650 sites, a different
  source from Sherlock and maigret). DM only. Its AI features are never used.

Native search, DNS and GitHub tools use the toolkit's `safe` approval level.
theHarvester and Blackbird use `ask`, following Nova's existing
Auto-approve setting. Explicit owner Discord commands run directly. The bridge
allows only one theHarvester command at a time.

Matches are candidates, not proof that accounts, addresses or names belong to
the same person. Search indexes, public keys and commits can be stale or
misattributed. Empty results never establish absence. Provider text is marked
untrusted for Nova.

## Feature review (26 November 2026)

Nova already had Sherlock username matching, certificate-based subdomains,
RDAP registration, IP/network information, GitHub profile/README/recent-commit
email discovery, original-file metadata and public-record search.

- **Sylva:** its documented features include identity branching, expanded
  Sherlock, GitHub identity/PGP discovery, phone providers and other datasets.
  This addition implements a bounded public GitHub linked-account/GPG pivot.
  It does not install or run Sylva, recursively merge identities, or copy its
  password/leak and person-data modules. Existing `!github` and `!sherlock`
  remain available for explicit follow-up.
- **OSINT Industries:** removed on 6 December 2026 (paid credits). holehe,
  Blackbird, Sherlock and maigret cover email and username account searches.
- **theHarvester:** adds an optional multi-source passive runner with a
  100-result per-source request, a 150-second time limit and local reports.
  Default sources are `crtsh,certspotter`. Allowed sources: `crtsh`,
  `certspotter`, `commoncrawl`, `duckduckgo`, `baidu`, `bing`, `hunter`,
  `github-code`, `hackertarget`, `otx`, `rapiddns`, `subdomaincenter`,
  `threatminer`, `urlscan`, `waybackarchive`, `yahoo`; at most eight per run.
  Source availability and credential needs
  depend on the installed version. Unsupported sources fail visibly; active
  scanning options and arbitrary CLI flags are not exposed.
- **Infoga:** the original `m4ll0k/Infoga` repository returned 404 during this
  review. Its public-email gathering use case is covered by native snippet
  discovery plus optional theHarvester, and email-domain DNS checks are native.
  Nova does not install an unverified fork or claim complete Infoga parity.

## Native theHarvester coverage (28 November 2026)

Most of what theHarvester adds is now built in, with no install and no keys:

- `find_subdomains` (`!subdomains`) queries seven free passive datasets at
  once and merges them: crt.sh, CertSpotter, HackerTarget, RapidDNS, urlscan.io
  (existing scans), the Wayback Machine and subdomain.center. Each source has
  a 15-second limit; the reply names every source with its count or the reason
  it was unavailable, and says how many names more than one source agrees on.
  It fails only when all seven fail. OTX, Anubis and ThreatMiner were tried and
  left out: OTX refused anonymous use (HTTP 429), Anubis is behind a Cloudflare
  block and ThreatMiner was down.
- `map_domain_hosts` (`!hosts DOMAIN`, alias `!hostmap`) resolves up to 150 of
  those names (the ones more sources agree on first) through Cloudflare DNS
  over HTTPS. It groups live hosts by their set of addresses, adds Shodan
  InternetDB's past observations per public IP (open ports, tags, CVE count,
  other hostnames; first 40 IPs), marks private addresses published in public
  DNS, and lists names that no longer resolve. A CNAME whose target is gone is
  listed as dangling, with the hosting service named when it matches a known
  takeover-prone suffix (S3, Azure, Heroku, GitHub Pages, Shopify and others).
  A random-name probe detects wildcard DNS so wildcard answers are labelled.
  Optional `hosts` takes a given list instead of discovery; `exposure: false`
  skips InternetDB. The hosts themselves are never contacted, but the domain's
  nameservers see the lookups (the random probe included) arrive from Cloudflare.

Deliberately not built: DNS brute force, virtual-host probing and screenshots
of discovered hosts. They contact the target directly, which Nova's research
tools avoid. Keyed sources (Hunter, SecurityTrails, Censys and similar) remain
available through `harvest_domain` once theHarvester is installed and has
its own keys.

Reference documentation:

- [Sylva repository](https://github.com/ppfeister/sylva)
- [Sylva commands](https://sylva.pfeister.dev/)
- [Blackbird repository](https://github.com/p1ngul1n0/blackbird)
- [theHarvester README](https://github.com/laramies/theHarvester)
- [Original Infoga repository](https://github.com/m4ll0k/Infoga)

## Optional theHarvester installation

theHarvester is **not bundled or installed by Nova's normal setup**. Its current
upstream README requires Python 3.14 and uv, so keep it separate from Nova's
voice/ML environment. Follow upstream's installation guide, for example:

```powershell
git clone https://github.com/laramies/theHarvester.git C:\Tools\theHarvester
uv --directory C:\Tools\theHarvester sync
```

Then merge this field into Nova's local `config.json` (adjust paths to your PC):

```json
{
  "theharvester_command": ["C:\\Tools\\uv.exe", "--directory", "C:\\Tools\\theHarvester", "run", "--no-sync", "theHarvester"]
}
```

Use the actual `uv.exe` path from `Get-Command uv`. Alternatively set an argv
array containing the full path of an installed `theHarvester.exe`. If the field
is omitted, Nova looks for `theHarvester` on PATH. This is trusted PC
configuration; Discord users cannot change the executable or inject flags.
Configure source credentials using theHarvester's own documented settings.

Reports go to `data/theharvester/<random-run-id>/report.*`. They stay on the PC;
the bridge returns the report directory and up to 12 KB of console output.
Timeouts/nonzero exits are labeled incomplete, and Windows timeout cleanup
terminates the process tree. Runs are finite; no schedules or recursive scans
are created. Source quotas may further limit coverage. A successful exit does
not establish that every provider returned complete findings; read the tool's
source outcome lines and saved reports.

## Verification

Offline provider/CLI tests exercise exact-domain filtering, evidence URLs, DNS
status and domain-only submission, API request/authentication/premium settings,
redaction and errors, passive CLI arguments and bounded output, Discord
forwarding, paid-command DM restrictions, concurrency and plugin registration.
They do not spend API credits or run a live theHarvester installation.
