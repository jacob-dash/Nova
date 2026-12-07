# Nova research workspace

Restart Nova and visit
`http://127.0.0.1:8777/research.html`. Restart the Discord bridge for its shortcuts.
The regular Nova setup installs the workspace dependencies, including CSS selector support for webpage research.

## Getting started

1. Create an investigation, such as “Example domain”, with `example.com` as its subject.
2. Open **Research a target**, choose `domain`, and start the job. Default domain
   sources are RDAP, certificate names, email DNS, VirusTotal and urlscan.
3. Keep talking to Nova while it runs. Source progress, failures and evidence
   appear in Research. A missing key produces `needs_setup`, not an empty success.
4. Add notes, unanswered questions and evidence. Evidence needs a source URL.
   Entities remain separate; relationships require explicit entity ids and a
   supporting evidence id. Confirmed claims also require supporting evidence.
5. Add a recurring watch to compare future observations with a successful
   baseline. Its alerts show added/removed values or before/after fields.

Try saying:

- “Create an investigation into example.com and research it in the background.”
- “Add this source and excerpt to that investigation as a candidate finding.”
- “What questions are still open in this investigation?”
- “Search saved research for the registrar we found.”
- “Watch that domain's certificate names every 24 hours.”
- “Cancel research job …” or “Resume that job.”
- “Give me a daily briefing.”
- “Schedule a briefing at 09:00 every day, including my calendar.”

The tools are `osint_status`, `osint_lookup`, `investigation`,
`investigation_item`, `search_research`, `start_research`, `research_job`,
`research_watch`, `daily_briefing` and `briefing_schedule`.

## Service setup

Put keys in environment variables inherited by Nova, or a local text file
containing only the key and reference it in `config.json`. Keys are never
returned by service status or saved as evidence. A directly configured
`<provider>_api_key` also works, but environment variables/key files keep them out
of project configuration. Do not commit key files.

| Service | Configuration | What Nova does |
| --- | --- | --- |
| VirusTotal | `VIRUSTOTAL_API_KEY` or `virustotal_key_file` | GET existing domain/IP/URL/file-hash reports; never submit URLs or upload files |
| urlscan | Optional `URLSCAN_API_KEY` or `urlscan_key_file` | Search existing scans and return report/screenshot references; never submit a scan |
| Shodan InternetDB | None | Public IP observations: ports, hostnames, CPEs and vulnerability references; Nova does no host scanning |
| Shodan | `SHODAN_API_KEY` or `shodan_key_file` | Public IP: stored open ports, service banners, TLS names and CVE guesses from Shodan's own scans. Domain: passive DNS records (one query credit each). Nova never scans |
| Intelligence X | `INTELX_API_KEY` or `intelx_key_file`; `intelx_api_url` is `https://free.intelx.io` (free key) or `https://2.intelx.io` (paid) | Searches leak, paste, darknet and web archives for an email, domain, IP or URL and returns record names, dates, buckets and report links only. Leaked files are never downloaded or previewed |
| XposedOrNot | None | Free breach check for an email address: breach names, dates and exposed data types; no breach contents/passwords. The default for email |
| Have I Been Pwned | `HIBP_API_KEY` or `hibp_key_file`, with a suitable subscription | Optional paid alternative to XposedOrNot (provider `hibp`) |
| SpiderFoot | None: `setup.ps1` installs it in `%LOCALAPPDATA%\waifu\spiderfoot` | Runs the local install with an explicit passive module allowlist (crt.sh and whois by default) |
| Wayback Machine | None | List, read and compare archived captures |
| GLEIF | None | Legal entity name, LEI and mapped company registration lookups |
| SEC EDGAR | None | US SEC filers by name, ticker or CIK: identity, industry, state of incorporation, former names and the latest filings |
| OpenCorporates | `OPENCORPORATES_API_KEY` or `opencorporates_key_file` | Optional paid company search and exact jurisdiction/registration number lookup |
| TinEye | `TINEYE_API_KEY` or `tineye_key_file` | Automated reverse image search with paid search credits; used first when set |
| SauceNAO | `SAUCENAO_API_KEY` or `saucenao.key` (free, 100 searches a day) | Reverse image search for anime, manga and art; used when TinEye has no key. Explicit results are hidden |

XposedOrNot and HIBP checks transmit the supplied email address. Conversational checks ask
explicitly even when auto-approve is on. Creating a HIBP watch authorizes its
recurring checks; pause it to stop them. UI forms and Discord `!breaches` name
this disclosure before the action. Intelligence X searches likewise send the
selector to intelx.io and always ask first. A Shodan watch on an IP alerts
when ports, products, names or CVE guesses change, not when Shodan merely
rescans. Service licensing and quotas still apply;
VirusTotal's public API has noncommercial-use restrictions.

`setup.ps1` clones SpiderFoot into `%LOCALAPPDATA%\waifu\spiderfoot` with its
own venv (`spiderfoot-venv`), and Nova finds it there with no config. Its
`lxml<5` pin has no Python 3.13 wheel, so setup relaxes that one pin to lxml 5.
To use another install, set `spiderfoot_script` and `spiderfoot_python`.
`spiderfoot_modules` picks the modules (default `["sfp_crt", "sfp_whois"]`):

```json
{ "spiderfoot_modules": ["sfp_crt", "sfp_whois", "sfp_shodan", "sfp_virustotal"] }
```

The allowed module names are `sfp_crt`, `sfp_whois`, `sfp_shodan` and
`sfp_virustotal`. The last two need API keys in SpiderFoot's own settings
database (`~\.spiderfoot\spiderfoot.db`, option `api_key` of each module), not
Nova's key files, and they spend the same quotas as Nova's own Shodan and
VirusTotal lookups. Runs are limited to domains/public IPs, 180 seconds and 2 MB
of returned output. Nova does not start a SpiderFoot web server.

## Page, company and image research

### Page history and webpage changes

Ask Nova “Compare the Wayback captures of https://example.com/ near January 1,
2020 and January 1, 2022. Save both in my investigation.” The `web_archive`
tool lists captures in a date range, reads one capture or compares two. A calendar
date selects the closest available capture. A 14-digit timestamp selects that
exact capture. Comparison results link both snapshots and report the actual UTC
timestamps. Saving a comparison creates a separate evidence card for each snapshot.

Ask Nova “Watch https://example.com/pricing every 24 hours and tell me when
`#pricing` changes.” In Research, open **Watch for changes**, choose **Webpage
text**, and optionally add a CSS selector. The selector must match one section.
Use `capture_public_page` to check what Nova can read before setting a watch.
The webpage source compares readable text in the downloaded HTML or plain text.
Pages that require login or JavaScript can have limited coverage. A failed check
keeps the last successful baseline. Change alerts include a text diff and evidence
IDs for both checks. Nova runs watches while the main bot is running.
Use the Companion task shelf for a temporary watch that stops at the first change.

The `webpage` and `wayback` providers can also be selected for a one-off
background URL research job. Use `webpage` with the optional `selector` to
save a current excerpt, or `wayback` to save a list of recent captures.

### Company and image lookup

`lookup_company_registry` defaults to GLEIF for names and LEIs. For an exact
registration number, give both the number and a jurisdiction such as `us_de`.
Nova uses OpenCorporates when its key is configured and otherwise searches
GLEIF's OpenCorporates cross-references for LEI-covered entities. For US public
companies, funds and other SEC filers, use provider `edgar` with a name, ticker
or CIK. Select a provider explicitly when needed. GLEIF distinguishes a company's status from
the status of its LEI.

Ask for reverse image search in the same Nova message as an attachment, or
provide a direct public image URL or local image path. `reverse_image_search`
asks for approval before sending a resized, metadata-free copy to TinEye when
its key is set, otherwise to SauceNAO (best for anime, manga and art). TinEye
returns indexed pages and crawl dates; SauceNAO returns source posts with a
similarity percent. TinEye, Google Lens and SauceNAO manual links need no key.

## Jobs and watches

Jobs persist each completed source in `data/research.db`. On restart, unfinished
work is requeued; completed sources are not repeated. Cancellation stops waiting
for the active source. Sherlock uses its own shared queue and retains a report
if a running lookup finishes after cancellation. Resume retries failed/setup
sources while retaining successful steps. There is one active research job and
at most 50 pending jobs. A source failure leaves a `partial` job.

Available job types: `domain`, `ip`, `url`, `hash`, `username`, `email`, `records`.
Use the optional comma-separated providers field to choose a subset or add
SpiderFoot. Username jobs reuse Sherlock's worker, not a second CLI process.
Disabled tools and per-call `always` approval overrides cannot be silently
invoked as job sources.

Watches run only while Nova is running. Default interval: 24 hours, minimum:
1 hour. Overdue watches check once after startup rather than replay every missed
interval. The first successful response establishes a baseline; failed or
partial responses leave it intact. An absent report remains distinct from an
unavailable service. A change alert is a change in the dataset, not proof that
the underlying real-world event just happened.

Watch sources include webpage text (`webpage`), certificate names (`subdomains`),
VirusTotal, urlscan, InternetDB, HIBP and indexed public records (`records`). Record watches have the same
coverage gaps as Nova's public-record searches: they are not guaranteed docket
subscriptions and cannot access manual/login-only portals. Read original records
to confirm jurisdiction, case identity, dates and disposition.

Alerts and daily briefings remain saved when no page is open. Spoken delivery
waits for a free conversation turn. The briefing schedule uses this PC's local
time, delivers at most once per date, and catches up after its time on startup.
Turning the schedule off prevents new briefings; an already prepared briefing
remains in the workspace. Sources include NewsMap (with original links), Market
Wall, reminders, research alerts/jobs, and explicitly selected calendar data.
Offline/disabled sources are labelled. Sources configured to always require
individual approval are omitted with instructions to query them directly.

## Search and export

Conversation history now uses SQLite FTS5 with an automatic index of existing
messages; Python builds without FTS5 retain the keyword fallback. Research has
its own full-text index. Search accepts plain words, not raw SQL/FTS syntax.
JSON exports retain the investigation and all evidence, notes and source fields.

Optional semantic search runs through **local Ollama only**. Pull an embedding
model, for example `ollama pull nomic-embed-text`, then configure:

```json
{
  "research_embedding_model": "nomic-embed-text",
  "research_embedding_url": "http://127.0.0.1:11434"
}
```

Select **Include local semantic search**, or ask Nova to search semantically.
Embeddings are cached locally and compare up to 200 recent saved research items.
Full-text results remain available if Ollama is offline. Semantic similarity is
a retrieval aid, not evidence that two entities are the same.

## Discord

The Wayback, page capture, page watch, company and reverse image commands run in
the owner's DM. Use `!investigations` to find an investigation ID.

- `!vt DOMAIN|IP|URL|HASH`: existing VirusTotal report.
- `!urlscan DOMAIN|IP|URL`: existing scans with report links.
- `!wayback URL [FROM [TO]]`: list captures. Use `!wayback read URL DATE` or
  `!wayback compare URL FROM TO` to read or compare. Dates use `YYYY-MM-DD`
  or exact 14-digit timestamps. Add `--case ID` to save evidence.
- `!pagecapture URL [--selector "#pricing"] [--case ID]`: read the current page.
- `!pagewatch create CASE_ID URL [--hours 24] [--selector "#pricing"]`: start a
  recurring watch in an existing investigation. Use `!pagewatch list` to find
  IDs, then `!pagewatch changes WATCH_ID` for recent diffs. The `show`, `pause`,
  `resume` and `check` actions also take a watch ID. `check` activates a watch
  and makes it due as soon as Nova's worker can run it.
- `!company NAME [--jurisdiction US-DE]`, `!company --lei LEI`, or
  `!company --number NUMBER --jurisdiction us_de`. Add
  `--provider edgar` for US SEC filers (name, ticker or CIK) and `--case ID` to save.
- `!reverse` returns manual search links. Use `!reverse --submit IMAGE_URL`
  or attach one image to `!reverse --submit` to authorize an upload (TinEye
  with its key, otherwise SauceNAO; `--provider saucenao|tineye` picks one).
  Add `--case ID` to save any matches.
- `!exposure PUBLIC_IP`: InternetDB observations.
- `!breaches EMAIL`: XposedOrNot breach check; DM only, sends the address to XposedOrNot.
- `!investigations`: saved investigation ids/titles; DM only.
- `!research QUERY`: search saved findings; DM only.
- `!researchjob [ID]`: research job status; DM only.
- `!briefing`: prepare current news/market/reminder/research information; DM only.

Use normal conversation with Nova for creating jobs, editing investigations,
setting other watch types and scheduling briefings.

## Storage and limitations

`data/research.db` (including SQLite WAL/SHM files while open) stores research,
watch targets, evidence and optional embeddings. Back it up with Nova stopped,
or use JSON export. It is separate from `data/memory.db`, which holds companion
memory. Neither database is encrypted by this feature. Metadata and external
content are treated as untrusted data; rendered text is escaped and source links
allow only HTTP(S). No query result is a guarantee of safety, identity or absence.
