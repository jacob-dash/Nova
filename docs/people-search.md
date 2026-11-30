# People and telephone search

Nova loads `plugins/people_search.py` at startup. The AI tools are
`people_search_sources`, `search_people`, `phone_information`, and `search_phone`.
The Discord bridge calls the same plugin directly, without a language-model call.
Existing owner-only Discord command routing applies in DMs and readable channels.

## Commands

| Command | Behavior |
| --- | --- |
| `!people NAME [--source all] [--limit 3]` | Search indexed pages on the three people sources |
| `!idcrawl NAME` | IDCrawl indexed matches |
| `!registryfinder NAME` | Registry Finder gift-registry matches |
| `!findmypast NAME` | Findmypast indexed genealogy/historical records |
| `!peoplesources` | Source directory, access notes and phone-service links |
| `!phone +442079460018` | Validate locally, then search public web mentions |
| `!phone (202) 555-0123 --region US` | Search a national number with explicit country |
| `!phoneinfo +442079460018` | Local numbering metadata only, with no network lookup |

`--source` accepts `all`, `idcrawl`, `registryfinder`, or `findmypast`.
`--limit` accepts 1–6 results per people source, or total results for `!phone`.
Source-specific shortcuts accept `--limit`. Phone commands accept `--region`
with an ISO country code such as `US` or `GB`; this is required when the number
does not start with `+countrycode`. Extensions and multiple numbers are rejected.
Names can include apostrophes; double quotes group words. Unknown/repeated
options produce a usage message. Aliases: `!peoplesearch`, `!telephone`.

AI examples: “Search IDCrawl for Ada Lovelace”, “Search Findmypast for Ada
Lovelace London 1850”, “Validate +442079460018”, or “Find public web mentions
of this phone number, using GB for national format.”

## Setup

The `phonenumbers` dependency is included in `requirements.txt`; run `setup.ps1`
for a fresh/updated installation. It has also been installed in this machine's
existing Nova virtual environment. Restart Nova and the Discord bridge after
updating. No API keys are required for these features.

## Sources and practical limits

The source list was checked against [OSINT Framework](https://osintframework.com/)
and its [source tree](https://osintframework.com/arf.json) on 2026-11-26:

- People Search Engines → General People Search: IDCrawl and Findmypast.
- People Search Engines → Registries: Registry Finder links to
  `https://registryfinder.com:443/`, a gift/wedding/baby registry service.
- Telephone Numbers: Numbering Plans, Twilio Lookup, Truecaller, Phone Validator,
  and Whitepages Reverse Phone are included as manual service links.

People searches use Nova's existing web search engine with source domain filters,
then independently filter returned URLs to those domains. They do not query a
provider's internal search API. Results include source IDs, URLs, snippets,
retrieval time and per-source failures. Logins, subscriptions, CAPTCHAs and paid
records remain manual. The phone-service directory does not call those services,
buy data, contact a handset or retrieve voicemail.

Phone validation uses local libphonenumber metadata. It reports formatting,
number-plan validity, country/region, line type, numbering area, original carrier
when known, and numbering time zones. These describe the numbering plan and do
not prove an active subscription, present carrier, current physical location or
ownership. Numbers can be reassigned, ported or spoofed. Public web searches use
quoted international and national formats and may miss other formatting.

Snippets are unverified leads, not verified identities. Empty results do not
prove absence. Search errors are labeled separately from empty matches, and
external content is marked untrusted for the AI. `!phoneinfo` stays local;
people searches and `!phone` send their query to the configured web search engine.

## Verification

Run `python -m unittest discover -s tests -p test_people_search.py -v` using
Nova's virtual environment and `node --test tests/discord_commands.test.mjs`.
The tests replace external search calls and check source filtering, duplicate
URLs, missing results, partial failures, number validation, command forwarding,
argument preservation and Discord formatting. They do not certify provider uptime
or full database coverage.
