# Nova research and security tooling

These tools are available through Nova and the Discord bridge. They are separate from the read-only application dashboard.

Lookups here that only read (`inspect_url_private`, `dnssec_observe`,
`risk_advisories`, `osint_catalog`, searches and lists) follow Nova's act-first
rule: she runs them and reports, without asking or offering. Anything that
creates, imports, syncs or contacts a third party on your behalf still waits for
your word. See "Acting without asking" in [companion.md](companion.md).

## Nova tools

| Tool | Function |
| --- | --- |
| `app_bookmark` | Add, list or archive persistent application links |
| `inspect_url_private` | Unwrap common embedded URL parameters locally, without DNS/HTTP |
| `expand_url_remote` | Follow redirects through Nova's own Tor (tor.exe from Tor Browser, port 9152) or a `url_expansion_proxy` override; checks the exit is Tor first, no direct fallback |
| `dnssec_observe` | A, DS and DNSKEY records with Google's resolver authentication flags |
| `security_workbench` | Base64 and URL encoding/decoding, SHA-256, text diff and pasted header review |
| `import_burp_report` | Deduplicated Burp issues XML import; ignores request/response bodies |
| `canary_manage` | Register tokens, record received alerts, create HTTP/DNS tokens or sync console trigger counts |
| `risk_register` | Assets, controls and findings with owner, framework reference, due date, status and likelihood × impact |
| `risk_advisories` | Search CISA KEV entries by vendor/product/CVE |
| `dork_queries` | Domain-scoped public Google query links |
| `osint_catalog` | Search the live awesome-osint catalog without installing tools |
| `discord_public_search` | Search publicly indexed references to an ID/display name |
| `discord_archive` | Import user-provided Discord JSON and search locally, with exact numeric user IDs |
| `signal_observations` | Save public radio observation references or fetch NOAA space-weather bulletins |

New persisted items live in the existing local `data/research.db`, separate from
Nova's personal memory. Import batches are capped at 25,000 characters. Burp
imports accept an `<issues>` XML export (up to 100 issues); external XML entities
are blocked. Discord imports accept an array of messages or an object with a
`messages` array (up to 500 per batch). Each message supports `id`, `author.id`,
`author.name`/`author.nickname`, `content` and `timestamp`. Re-imports deduplicate.

## Optional connections

Configure these outside the UI, either as environment variables or the equivalent
lowercase `config.json` keys, then restart Nova:

```text
URL_EXPANSION_PROXY=https://your-proxy-host:port
CANARY_CONSOLE=https://your-console.canary.tools
CANARY_API_KEY=<your-console-API-key>
```

The proxy is required for remote redirect expansion. There is no direct fallback,
including on error. The existing Discord `!expand` shortcut now uses this proxy
when configured and otherwise inspects locally; it never uses direct expansion.
Target hostnames are resolved by the proxy, without a local
target-DNS preflight. Private IP literals and obvious local names are rejected at
each redirect; the proxy must enforce its own destination/DNS restrictions.
The proxy sees your IP and requested URLs. Target requests use its egress;
this is not an anonymity guarantee. HEAD-only inspection may be incomplete on
sites that require GET, JavaScript, cookies or authentication. The existing
`expand_url` tool still contacts links from Nova's network; use the new tool for
the proxy workflow, or local inspection for no outbound requests at all.

Canary API creation/sync targets the documented **Thinkst Canary console** API,
not the free canarytokens.org form. Without a console, generate a free token at
<https://canarytokens.org/nest/generate>, register its URL in Nova and record
received alert details. API sync reads triggered counts; it is not a webhook
receiver. Token URLs are stored without visiting them and omitted from monitoring responses. Console API keys and returned management keys are not stored
in research records or returned by readiness checks. Tokens are not deployed
automatically. [Official API](https://docs.canary.tools/canarytokens/actions.html).

## Discord shortcuts

All new shortcuts are DM-only and available after restarting the Discord bridge:

```text
!privateurl URL
!expandproxy URL
!dnssec example.com
!dorks example.com public reports
!discordsearch DISPLAY_NAME_OR_ID
!discordarchive EXACT_ID_OR_SEARCH_TEXT
!workbench base64_decode aGVsbG8=
!risks
!kev PRODUCT_OR_CVE
!canaries
!signals
!signals weather
!ops
!ops risk_register {"action":"finding","title":"Review dependencies","likelihood":3,"impact":4}
!ops canary_manage {"action":"sync"}
```

`!ops TOOL JSON` supports all operations tools above (except the three original
research_safety tools, which have their own shortcuts). It is an explicit user
action, including for creation/import/sync. Payloads remain literal arguments,
with no shell interpolation. Existing disabled tool settings are honored.

## Capability boundaries

The workbench adds useful Burp-style utilities and report import; it does not
implement Burp's interception proxy or vulnerability scanner. DNSSEC results are
resolver observations, not independent cryptographic validation. AD=false alone
does not prove broken DNSSEC. Google receives the DNS query and caller IP.

FaceCheck.ID remains a manual reference. Nova does not upload faces or match
people. Discord search accesses indexed public web pages or your supplied local
archives, without private-server scraping. Names and search matches do not prove
identity. Search providers receive submitted queries.

Risk scores are user assessments. Framework labels are references, not compliance
certifications. CISA product matches require version/applicability review; federal
remediation dates are not universal obligations. See the [CISA catalog](https://www.cisa.gov/known-exploited-vulnerabilities-catalog).
Signal tools store public observation notes and retrieve NOAA bulletins, without
intercepting communications, locating transmitters or controlling receivers.
