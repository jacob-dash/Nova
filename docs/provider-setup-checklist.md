# Nova API key checklist

Use this list to track credentials to get and configure for Nova.

## Research integrations

Every key can also be a file holding just the key: `%LOCALAPPDATA%\waifu\NAME.key` (for example `shodan.key`).

- [x] **VirusTotal** (`VIRUSTOTAL_API_KEY`) — look up existing domain, IP, URL, and file-hash reports.
- [x] **Shodan** (`SHODAN_API_KEY`) — stored open ports and banners for an IP, passive DNS for a domain.
- [x] **Intelligence X** (`INTELX_API_KEY`) — leak, paste and darknet index entries (metadata only).
- [x] **AbuseIPDB** (`ABUSEIPDB_API_KEY`) — abuse reports in `!ipreputation`.
- [x] **URLhaus** (`URLHAUS_API_KEY`) — malware URL checks in `!urlsafety`.
- [x] **SauceNAO** (`SAUCENAO_API_KEY`) — free reverse image search (100 a day), best for anime, manga and art. Used when TinEye has no key.
- [x] **Google Safe Browsing** (`SAFEBROWSING_API_KEY` or `safebrowsing.key`) — free key from Google Cloud; adds Safe Browsing to `!urlsafety`.
- [x] **SpiderFoot** (no key) — `setup.ps1` installs it locally; passive `osint_lookup` provider `spiderfoot` (crt.sh and whois by default).

Free replacements, no key needed: `!ipreputation` uses **SANS ISC DShield** instead of GreyNoise; breach checks use **XposedOrNot** (`!breaches`, provider `xposedornot`); company
lookups use **GLEIF** and **SEC EDGAR** (`!company NAME --provider edgar`); account searches use holehe (`!accounts`),
Blackbird (`!blackbird`), Sherlock and maigret. OSINT Industries was removed.

Paid, still supported if a key is ever added: **Have I Been Pwned** (`HIBP_API_KEY`, provider `hibp`),
**OpenCorporates** (`OPENCORPORATES_API_KEY`, `--provider opencorporates`), **TinEye** (`TINEYE_API_KEY`, used before SauceNAO when set).

[Research provider setup](research.md)

## Optional credentials

- [x] **CourtListener** (`COURTLISTENER_API_TOKEN`, or `courtlistener.key`) — direct CourtListener and RECAP searches. Public court links are available now.
- [ ] **Thinkst Canary** (`CANARY_CONSOLE` and `CANARY_API_KEY`) — connect a Canary console. Manual token registration is available now.
- [ ] **urlscan** (`URLSCAN_API_KEY`) — authenticated quotas for public scan search, which already works without a key.
- [ ] **Discord bot** (`DISCORD_BOT_TOKEN`) — enable bot-account text chat in the bridge. The separate call token is already configured.
- [ ] **OpenRouter** (`OPENROUTER_API_KEY`) — needed if switching to OpenRouter. Nova currently uses the Claude CLI.

Fish Audio and Anthropic credentials are already present. An OpenAI key file is also present; nothing uses it for speech or images now (the OpenAI voice was removed), only the optional OpenAI chat provider would read it.
