# Browser, desktop, knowledge, tasks and MCP

Run `powershell -File .\setup-tools.ps1` once, then restart Nova. This installs
Playwright/Chromium, Windows UI Automation and the MCP SDK into Nova's existing
environment. Plugins load at startup and appear in the settings tool list.
Knowledge and background tasks use existing base dependencies; missing optional
packages do not prevent Nova from starting. Disable any plugin with `disabled_tools`.

## Interactive websites

Ask “Open Nova's browser and find the registration form on …”. `browser_control`
supports open/tabs/inspect/screenshot/navigate/click/fill/press/close. Inspect reads
the accessibility tree. Click/fill/press require an exact accessible role and name;
ambiguous targets fail rather than picking the first match. Inspect after actions
to check results. Actions are single steps, not an unrestricted JavaScript runner.

The browser is visible, with its own persistent profile in
`%LOCALAPPDATA%\waifu\browser-profile`. It does not attach to your personal browser.
Log in manually in this window; password field filling is refused. Downloads are
disabled. Navigation and page contents can contact external services. Screenshots
are returned through Nova's existing image path. Website contents are untrusted.
Click/fill/press/navigate have mandatory approval tripwires; other calls follow the
existing Auto-approve setting. Closing Nova closes this browser, retaining logins.

## Windows controls

Ask “Use accessibility to inspect Notepad.” `windows_accessibility` first lists
window handles (`action=windows`), then `inspect` returns names, control types and
control ids. `invoke`, `fill` and `select` operate on those ids. Each action checks
the window/control runtime identity, refuses password/hidden/disabled controls,
and invalidates the snapshot. Inspect again after every action. Looking
(`windows`, `inspect`) runs while auto-approve is on. Acting asks where a click
would: in a window that can buy, send or run commands, or on a control whose name
says it deletes, buys, sends or changes settings. Apps that expose no useful UI Automation controls still
need Nova's existing screenshots and mouse tools.

## Personal knowledge

Ask “Index C:\\Notes for document search”, then “Find where we discussed the
observatory idea.” `knowledge_manage` supports index/sources/remove/clear
(remove and clear always ask);
`knowledge_search` searches indexed passages and existing conversation history.
Results carry paths, chunk numbers and excerpts. Extraction supports text,
Markdown, CSV/TSV, logs, PDF text and DOCX; scanned PDFs need OCR elsewhere.

Indexing is explicit: up to 200 files and 10,000 visited entries per request,
10 MiB per file, 200,000 extracted characters per file. Dependency folders,
credential-style filenames and paths escaping the selected folder are skipped.
Choose folders carefully: ordinary documents can still contain private text.
Indexing updates existing sources, and `remove` deletes their chunks/vectors.
Files deleted or moved on disk remain searchable until explicitly removed.
The index is `data/knowledge.db`; conversations stay in the existing memory DB.

For semantic retrieval, install/pull an embedding model in local Ollama and set:

```json
{
  "knowledge_embedding_model": "nomic-embed-text",
  "knowledge_embedding_url": "http://127.0.0.1:11434"
}
```

Ask for semantic search explicitly. Embeddings use loopback only, without proxy
environment variables or redirects. Document vectors are cached; conversation
vectors are not persisted, so forgetting conversations does not leave a second
vector copy. Keyword retrieval spans the index/history; semantic retrieval is
bounded to 256 recent document chunks and 128 recent messages. A model failure
retains keyword results and reports degraded coverage. No model is downloaded
automatically. `clear` also clears cached vectors after a model dimension change.

## Persistent background plans

Ask “In the background, search the web for … and read this URL …”.
`background_task` accepts `submit` with a title and an exact JSON tool plan:

```json
[
  {"tool": "web_search", "args": {"query": "Example Observatory opening"}},
  {"tool": "read_web_page", "args": {"url": "https://example.org/report"}}
]
```

Supported tools: web_search, read_web_page, list_directory, knowledge_search,
usage_report. Plans contain 1–20 independent read-only calls; results do not
automatically become arguments for later steps. Submission/resume always asks
through a risk tripwire. Browser actions, shell commands and writes stay in
interactive chat. Jobs run one at a time with a 180-second step timeout and save
every completed step in `data/tasks.db`. Foreground conversation cancellation
does not cancel the worker. `cancel` explicitly stops a job. A job interrupted
by shutdown becomes `interrupted` and requires `resume`; completed steps are
skipped. Queued work not yet started runs after restart.

Use list/show to see progress. Show with `step` and optional character `offset`
reads each saved result without losing later steps to the chat output limit.
Local requests get a page notification when finished; requests from Discord keep
their results for status lookup and do not disclose them in a local notification.
Tool exceptions and standard error results fail the job; prose results from
third-party tools may still describe partial results and must be read carefully.

## MCP connections

Only servers configured by you in `mcp_servers` can be reached. Example:

```json
{
  "mcp_servers": {
    "local_tools": {
      "transport": "stdio",
      "command": "C:\\Tools\\server\\python.exe",
      "args": ["C:\\Tools\\server\\main.py"],
      "env_vars": ["EXAMPLE_API_TOKEN"]
    },
    "remote_tools": {
      "transport": "http",
      "url": "https://example.org/mcp",
      "bearer_env": "EXAMPLE_MCP_TOKEN"
    }
  }
}
```

Set credentials in environment variables inherited by Nova, never tool arguments.
Stdio launches the configured executable on discovery/call. HTTP uses streamable
HTTP; legacy SSE-only servers are not supported. Each request has a fresh session,
so servers requiring session-persistent resources may need a dedicated adapter.
`mcp_discover` lists server names, fetches one tool page, filters by query and
returns schemas when queried by exact tool name. Use cursor/offset continuations
for long lists/schemas. Only the two wrapper tools are attached to model prompts.
`mcp_call` takes a server, exact tool name and arguments_json; every invocation
has a mandatory approval tripwire, regardless of the server's safety annotations.
Outputs are untrusted text; binary resource/image payloads are omitted.

## Evaluations

`evals/scenarios.json` defines document finding, preference recall and recovery
from a failed page read. Extend it with prompts, tool-result fixtures, ordered
expected tools, answer fragments and call budgets.

```powershell
# Calls the configured tools model; may incur API cost. All tool actions are mocked.
& "$env:LOCALAPPDATA\waifu\venv\Scripts\python.exe" -m app.evaluate --live
# Score previously saved JSON traces without model calls:
& "$env:LOCALAPPDATA\waifu\venv\Scripts\python.exe" -m app.evaluate --trace traces.json
```

A trace is an array of objects with id, calls (`name`/`args`), answer,
latency_seconds and usage records. Reports save individual checks, tool traces,
latency, token counts and provider-reported/estimated cost to
`data/evaluations/latest.json`. Unknown pricing stays unknown. The live runner
uses the tools model directly and forces Claude API mode to avoid disturbing the
companion's active CLI conversation. These are tool-use evaluations with mocked
results, not measurements of real website/app reliability. No paid evaluation is
run during installation or regression tests.
