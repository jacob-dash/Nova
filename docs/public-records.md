# Nova public-record tooling

Restart Nova after installing these files. The three commands load automatically
from `plugins/public_records.py` and appear under Settings → Tools. They are
read-only `safe` tools; they never purchase records, log into a portal, or submit
a records request. Existing `httpx` and `ddgs` dependencies are sufficient.

## Ask Nova

- “Search public court records nationwide for Brown v. Board of Education.”
- “Search RECAP for the case number 1:23-cv-01234.”
- “Find Pennsylvania court records for this case number: …”
- “Find the official property record search for Allegheny County, Pennsylvania.”
- “Find SEC filings for Microsoft.”
- “Read the first record and tell me its court, case number and filing date.”
- “Which official court sources do you have for every state?”

Use a case number or citation where possible. Name searches can match different
people. A filing is evidence of what was filed, not proof of its allegations or
of a conviction. Check disposition and identity in the original record.

## Commands

### Discord shortcuts

Restart the Discord bridge after updating. These commands work for the owner in
DMs and channels the bridge can read, and appear in `!help`. They run the same
public-record tools directly, without the language model:

```text
!records Brown v Board of Education 1954
!records Brown v Board of Education 1954 --source govinfo-courts
!records CASE NUMBER --source recap
!records Microsoft --source sec
!records parcel search --category property --state PA --county "Allegheny"
!courts
!courts New York
!recordsources --category business --state PA
!recordread https://www.govinfo.gov/app/details/USREPORTS-347/USREPORTS-347-483
!recordread URL --start 6000
!records --help
```

`!record` aliases `!records`; `!recordsources` aliases `!courts`; `!readrecord`
aliases `!recordread`. `!courts` defaults to court records, shows nationwide
sources and all available state codes, and accepts a state name directly.
Use `--category` to discover other kinds of records. Quoted multiword option
values use double quotes; apostrophes within names are preserved.

`!records` accepts `--category`, `--state`, `--county`, `--source` and `--limit`
(1–6 per source). The source determines the category when `--category` is
omitted, so `--source sec` automatically selects business records. Options may
appear before or after the query; `--` marks the start of literal query text.
Unknown, duplicate or incomplete options return usage guidance rather than
being silently discarded. County requires a state. Source IDs shown by the
directory, including `local-directory`, can be used in a search.

Search replies include up to ten results, provenance, retrieval time and a
separate source-coverage section. Unavailable and manual-only portals retain
their links. Replies escape source formatting, suppress mentions, and split
into messages within Discord's limit. Long page reads provide the exact next
`!recordread` command. Only one direct public-record search runs at a time;
the bridge shows typing while waiting. No Discord result history or numeric
result references are kept: copy a result URL into `!recordread`.

### Nova tool calls

| Command | Arguments | Result |
| --- | --- | --- |
| `public_record_sources` | Optional `category`, `state`, `county`, `source` | Source IDs, official entry points, access requirements and coverage |
| `search_public_records` | Required `query`; optional fields above and `limit` (1–6 per source, default 3) | Deduplicated URLs and snippets, source outcomes and UTC retrieval time |
| `read_public_record` | Required `url`; optional `start` offset | Page text with final source URL, retrieval time, untrusted-content notice and continuation information |

Categories: `court` (default), `business`, `property`, `campaign`, `government`.
State accepts full names and two-letter codes, plus DC. Omit it for nationwide.
County requires a state. State/county terms refine searches as text; they do
**not** guarantee that every result belongs to that jurisdiction. Confirm the
court or agency in the original record.

Example tool calls:

```json
{"query":"Brown v Board of Education 1954","source":"govinfo-courts"}
{"query":"Microsoft","category":"business","source":"sec"}
{"query":"parcel deed search","category":"property","state":"PA","county":"Allegheny"}
{"category":"court","state":"NY"}
```

## Nationwide coverage

There is an official court entry point for every U.S. state and D.C. This is
**nationwide source routing**, not a claim to search every court's database.
Some entries are a state's judiciary or supreme court homepage: use its court
directory to locate the relevant trial/county court and records custodian.

Default nationwide court research searches CourtListener opinions, RECAP,
GovInfo court publications and Justia case law, and includes PACER's manual
search route. State searches use CourtListener, RECAP, the state's official
court domain, and discovery of local government sources. Select a specific
source to narrow the search. GovInfo and Justia are available by source ID even
in a state-scoped query.

- **CourtListener (`courtlistener`)**: nonprofit opinion archive. Indexed search
  results must point to opinion pages.
- **RECAP (`recap`)**: nonprofit archive of available federal dockets/filings.
  Indexed results must point to docket or RECAP document pages. Archive coverage
  is incomplete; a missing docket or document may still exist in PACER.
- **GovInfo courts (`govinfo-courts`)**: official selected federal court opinions
  and U.S. Reports. Not a complete case index.
- **Justia (`justia`)**: third-party case law; verify against the issuing court.
- **PACER (`pacer`)**: official federal case locator; manual login, possible
  fees. Nova only returns the portal link.
- **State courts (`courts-al` … `courts-wy`, including `courts-dc`)**:
  official entry points and searches of indexed pages on those domains.
- **Business (`sec`)**: SEC EDGAR indexed filings, plus discovery of official
  state entity-search portals. SEC does not cover every business.
- **Property**: discovery of government assessor/recorder portals using the
  specified county and state. Nova does not query every parcel database.
- **Campaign (`fec`)**: indexed FEC pages plus state/local disclosure portal
  discovery. FEC covers federal elections.
- **Government (`govinfo`, `archives`, `foia`)**: indexed publications/catalog
  entries, FOIA agency-directory link, and local agency discovery.

Discovery results are limited to `.gov` and `.us` hosts. That deliberately
misses official vendor-hosted portals and some government sites with other
suffixes; follow links from an official agency to identify the correct portal.
It is a discovery filter, not proof that every returned page is authoritative.

## What results mean

Each source reports `results`, `no_indexed_results`, `no_archive_results`,
`unavailable` or `manual_search_required`. The overall status is `results`,
`partial_results`, `no_results`, `incomplete_search`, or `invalid_request`.
`no_results` means this particular search returned nothing; it never establishes
that no public records exist. Manual and failed sources remain visible even
when other sources succeed. No records are persistently cached by this plugin;
Nova's normal conversation history still stores tool output as usual.

Free web search indexes can be incomplete, delayed or temporarily unavailable.
Search snippets are explicitly labeled as unread. Read the original page
before summarizing a case. Interactive portals, CAPTCHA, sealed/restricted
records, PDFs and scanned documents need manual viewing; this reader currently
extracts text pages only. Long pages can be continued with `start`, using the
offset returned in the page text. Existing public-internet address, redirect,
size and time limits from `app/web.py` apply.

## Optional CourtListener API

For structured CourtListener/RECAP results, configure `COURTLISTENER_API_TOKEN`
in the environment of the process launching Nova, then restart Nova. Use your
own CourtListener account's API token; do not put it in chat, source files or
the repository. No token is needed for the default web-index mode.

The plugin uses the documented v4 Search API (`type=o` opinions, `type=r`
RECAP), with a fixed HTTPS endpoint and no authenticated redirects. It returns
court, court ID, docket number and filing date when present. It reads a bounded
first page, reports whether more results exist, and provides a prefilled search
URL for further results. It does not fetch all pages or run a background crawl.
API access failures fall back to indexed search and remain visible in source
metadata. Tokens are never included in tool output. Search queries are sent to
the search provider or CourtListener; CourtListener's query-logging policy is
described in its API documentation.

## Source review and verification

Reviewed 2026-11-26, using OSINT Framework as a discovery catalog and selecting
government sources and clearly labeled legal archives instead of importing its
entire mixed-quality Public Records branch:

- https://osintframework.com/
- https://github.com/lockfale/OSINT-Framework/blob/master/public/arf.json
- https://www.usa.gov/courts
- https://pacer.uscourts.gov/find-case
- https://wiki.free.law/c/courtlistener/help/api/rest/v4/search
- https://wiki.free.law/c/courtlistener/help/data-coverage

All 51 state/DC entry URLs were checked. Several sites returned bot blocks,
connection failures or server errors; these remain manual routes rather than
being described as accessible databases. Vermont and Wyoming links were
updated to their observed current government destinations. Washington's root
returned an error page, so its official entry point may need manual navigation.
Link availability does not establish case coverage.

Live smoke check: `govinfo-courts` located Brown v. Board of Education,
347 U.S. 483 (1954), and `read_public_record` read the matching GovInfo content
details page. The CourtListener web-index query returned no indexed hits for
that smoke query, demonstrating the need for explicit coverage gaps and other
sources. Authenticated API behavior is tested with mock responses; it has not
been validated with a live token.

Run focused checks with Nova's Python environment:

```powershell
& "$env:LOCALAPPDATA\waifu\venv\Scripts\python.exe" -m unittest discover -s tests -p test_public_records.py -v
```

The suite covers jurisdiction validation, source registration, host filtering,
deduplication, opinion/docket separation, discovery scope, incomplete searches,
API parsing, authorization failure, credential redaction, redirect behavior and
reader continuation/failure handling.

Discord integration checks:

```powershell
& "$env:LOCALAPPDATA\waifu\venv\Scripts\python.exe" -m unittest discover -s tests -p test_discord_records.py -v
node --test tests/discord_commands.test.mjs
node --check discord/bridge.mjs
```

These check command aliases, full-query forwarding, quoted values, option
validation, readable partial/empty results, directory summaries, reader
continuation, and help splitting without connecting to or posting in Discord.
