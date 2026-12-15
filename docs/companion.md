# Companion workspace

Open **Companion** in the upper left of Nova's page. Nothing in this panel
starts a model request until you explicitly ask Nova for a spoken recap or run
a routine. The panel refreshes persisted state every eight seconds.

## Acting without asking

Nova does read-only work straight away and reports the result: web search,
reading a page, `t3_show`, status, logs, finding or reading files. She does not
ask permission for it or end a reply with an offer. She asks first only before
something that deletes, buys, sends, restarts, deploys or changes settings, or
when the request is unclear (a voice transcript can be garbled; she confirms it
in one short question).

| You say | Before | Now |
| --- | --- | --- |
| "Is the build done?" | "Want me to check T3 Code?" | Reads the thread, tells you |
| "What changed in the new Python?" | "I can look that up if you like." | Searches, reads, gives the gist |
| "Why is the site slow?" | "Say the word and I'll check the logs." | Checks status and logs, names the cause, asks before a restart |
| "Clear out the old drafts." | (unchanged) | Finds them, then asks which before deleting |

The rule is the `## Act first` section of her instructions (`system_prompt` in
`app/server.py`); `tests/test_act_first.py` and the two `act_first_*` cases in
`evals/scenarios.json` cover it.

## Continuity and notebook

**Where were we?** shows saved ongoing topics, interrupted actions, the rolling
conversation summary and recent messages. **Talk me through where we left off**
asks Nova for a short recap. After a page has been away for thirty minutes, the
Companion button offers to catch up. Nova can save an unfinished plan with
`ongoing_topic` and mark it done when resolved; you can also mark topics done
in the panel. Historic actions are never automatically replayed.

**Notebook** searches durable facts, adds memories, corrects their text, pins
them and forgets them. Pins appear first both here and in Nova's model context.
Fact ids and old conversation history are preserved. Editing or deleting a
fact does not rewrite the full historical conversation log or its older summary.

## Quiet company

Switch on **Quiet company** to keep the avatar present while holding unsolicited
speech, touch chatter and idle chatter. Typed or spoken requests still get an
answer. Reminders and watch completions remain pending and are delivered once
quiet ends and Nova can speak; background task results remain on the shelf.

**Respect Windows busy / fullscreen** is enabled by default. It respects the
Windows notification state for busy sessions, games and presentations, and
checks Windows microphone-use records for common call applications and browsers.
This is best effort: a browser using the microphone can also trigger quiet, and
not every application exposes its activity. Use the manual switch when needed.
`quiet_call_apps` in config can override the executable-name list. Nova's own
always-on Python microphone listener is excluded.

## Task shelf and watches

The shelf combines foreground actions (including approval waits), saved background
plans and companion watches. Expand results and exact arguments to inspect them.
Restarted foreground actions are marked interrupted rather than rerun. Use the
normal action cards to allow or deny a waiting action, or Stop to cancel it.
Background plans have Cancel/Resume controls routed through the conversation.

Add a watch from the shelf or ask, for example:

- “Watch this build's PID 12345 until it exits, for up to an hour.”
- “Tell me if C:\\work\\build.log changes in the next thirty minutes.”
- “Watch https://example.org/releases for changes for the next day.”

Watches stop at the first detected change, expiry, cancellation, or five consecutive
check failures. Durations are 1 minute to 7 days; checks run every 15 to 3600 seconds.
They survive restart, preserve their original baseline, and do not execute anything
returned by a page. Page watches use the existing public-address and redirect checks;
they compare readable text and do not support authenticated or JavaScript-only pages.
File watches compare size/modification time; process watches compare PID and creation
time to detect both exit and PID reuse. These are specific change checks, not arbitrary
screen understanding. Results and errors are retained on the shelf.

## Routines

Ask Nova to do a sequence, then “Save those steps as evening setup.” Or use
**Routines → Teach a routine** to review and save the last successful sequence.
You can edit its exact JSON steps before saving, inspect saved steps, run or
delete a routine. No actions execute when saving.

Every replayed step is checked against currently available tools and arguments,
then follows the same auto-approve setting, per-tool overrides and risk checks
as a normal conversation. Denial, cancellation or failure stops the sequence.
Nested routines and background plans are not allowed inside routines. Routines
are exact sequences, with no hidden variable substitution or model-generated
commands at replay time. Review paths and destructive steps before use.

## Shared screen pointer

Ask “Look at my screen and highlight the button you mean.” Nova takes a fresh
screenshot, then `point_at_screen` draws a temporary click-through outline on the
selected monitor. It never clicks or moves the mouse. Monitor numbers match the
screenshots, ordered left to right, and rectangle coordinates use fractions of
that monitor's width and height. Out-of-bounds regions and screenshots older than
two minutes are rejected. Outlines last 1–15 seconds and clear automatically.

## On-screen note

Ask “Pop up a note saying the build is done” or “put that on my screen for a
minute.” `screen_popup` shows a floating panel at the top centre of the primary
monitor, over whatever is open: text, an optional heading and an optional time
(1–600 seconds; left out, long enough to read it, 6–30 seconds). It is not a
message box: no title bar, no button, no taskbar entry, and it never takes the
keyboard, so typing carries on where it was. A click on it, or its time running
out, clears it; a new note replaces the one showing. Every note carries her name,
so it cannot pass for a Windows or browser message. Text is cut at 600 characters
and 12 lines. It runs without asking and needs no screenshot first.

`python -m unittest tests.test_screen_overlay` checks the request, the placement
and the picture without a screen; with `NOVA_OVERLAY_LIVE=1` it also puts real
notes on the primary monitor for a few seconds and checks focus, click and timeout.

## Pictures without an image bill

`generate_image`, Discord `!image`, and Discord `!draw` make pictures on the
owner's subscriptions. The PNG is saved in `%LOCALAPPDATA%\waifu\images` and
attached using the existing delivery path. There is no separate image API key
or paid fallback: if a provider is signed out or limited, the request fails
with an explanation.

```json
{
  "image_provider": "codex",
  "image_hourly_limit": 30
}
```

**`codex` (default):** real raster images (photos, art, scenes, text in the
picture) from the Codex CLI's built-in image tool, on the ChatGPT plan. Nova
runs `codex exec` headless with no shell, plugins or MCP servers, so the
description can't make it do anything else, then copies the PNG out of
`~/.codex/generated_images/<thread>` and deletes that folder. About 30-60 s
a picture, 5 minutes at most.

- Codex must be signed in with ChatGPT once: `codex login` (T3 Code's copy in
  `~/.t3/tools/codex/<version>/bin/codex.exe` is used unless `codex_path` is set).
- T3 Code's own Codex threads can't make images: T3 hands Codex a token for
  `api.openai.com` (its token-sharing provider), and Codex only offers the image
  tool on a real ChatGPT sign-in. That is why this runs Codex directly.
- `image_codex_model` picks the model; empty means Codex's configured default.

**`claude-svg`:** the Claude Code subscription writes an SVG, rendered locally
to PNG with `resvg-py`. Good for vector drawings, logos and diagrams; no
photorealism. `image_claude_model` optionally overrides the model; otherwise
the configured Claude tool model is used. Shape selects square, portrait or landscape PNG.
Legacy quality flags are accepted for Discord compatibility and do not select
an additional paid tier. Install dependencies with Nova's setup script; the new
renderer is included in `requirements.txt`. SVG scripts, styles, entities,
external images/resources and unsupported elements are rejected before rendering.

The OpenAI voice backup has been removed. Fish Audio remains the voice
service, and a local voice on the CPU speaks whenever it cannot (see Voice in
the README). Existing OpenAI key files are left untouched and are not used
for images or for speech.

Companion topics, activity, routines, watches and quiet settings live in
`data/companion.db`. Facts and conversation history remain in `data/memory.db`.
