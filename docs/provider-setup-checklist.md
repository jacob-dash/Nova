# Nova API key checklist

Use this list to track credentials to get and configure for Nova.

## Research integrations

- [ ] **OSINT Industries** (`OSINT_INDUSTRIES_API_KEY`) — account lookups by email, phone number, or username. Requires API access and credits. [Setup](osint-discovery.md#osint-industries-configuration)
- [ ] **VirusTotal** (`VIRUSTOTAL_API_KEY`) — look up existing domain, IP, URL, and file-hash reports.
- [ ] **Have I Been Pwned** (`HIBP_API_KEY`) — email breach lookups and recurring watches. Requires an eligible subscription.
- [ ] **OpenCorporates** (`OPENCORPORATES_API_KEY`) — automated company and registration-number lookups. GLEIF and manual registry links are available now.
- [ ] **TinEye** (`TINEYE_API_KEY`) — automated reverse image search. Requires search credits. Manual search links are available now.

[Research provider setup](research.md)

## Optional credentials

- [ ] **CourtListener** (`COURTLISTENER_API_TOKEN`) — direct CourtListener and RECAP searches. Public court links are available now.
- [ ] **Thinkst Canary** (`CANARY_CONSOLE` and `CANARY_API_KEY`) — connect a Canary console. Manual token registration is available now.
- [ ] **urlscan** (`URLSCAN_API_KEY`) — authenticated quotas for public scan search, which already works without a key.
- [ ] **Discord bot** (`DISCORD_BOT_TOKEN`) — enable bot-account text chat in the bridge. The separate call token is already configured.
- [ ] **OpenRouter** (`OPENROUTER_API_KEY`) — needed if switching to OpenRouter. Nova currently uses the Claude CLI.

Fish Audio and Anthropic credentials are already present. An OpenAI key file is also present; nothing uses it for speech or images now (the OpenAI voice was removed), only the optional OpenAI chat provider would read it.
