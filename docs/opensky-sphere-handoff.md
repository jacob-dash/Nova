# OpenSky-style local vision for Sphere

Prepared December 19, 2026. This is a handoff to the operator/agent managing `mcp.spherein.space`. It describes upstream behavior and proposes a Sphere integration. The host has not been inspected and no software has been installed there.

## Request

Add a self-hosted screenshot-understanding and UI-targeting capability to Sphere, borrowing the approach from [saadkamal/opensky](https://github.com/saadkamal/opensky). Start with **Ollama and `qwen3-vl:2b-instruct`**, reuse existing inference and desktop-control infrastructure where possible, and install only missing components. Begin with screenshot questions and target localization; add actions after the coordinate and cancellation checks work.

The reviewed upstream revision is [`84115c51439e8a81d809c53bdbe83d024b00e413`](https://github.com/saadkamal/opensky/tree/84115c51439e8a81d809c53bdbe83d024b00e413), app version 0.9.4. Pin a reviewed revision if importing code. OpenSky is MIT licensed; preserve its copyright and license notice in copied code. Model licenses are separate.

## How OpenSky actually uses a local model

OpenSky is a desktop application with a model client and OS control drivers. The model receives a screenshot plus a text request and returns either an answer, a coordinate, or a structured action proposal. Application code validates that proposal and performs the desktop operation.

The important paths are:

1. **Direct commands.** Recognized commands such as `scroll down` run locally without a vision request. Optional Whisper converts speech to text first.
2. **Local control lookup.** Supported desktop accessibility controls can resolve a named target directly. OpenSky also contains an OCR path for unambiguous text labels. These mechanisms avoid some model requests.
3. **Vision fallback.** For `point to the Save button`, OpenSky sends the image with: “Point to the center of the … in this screenshot. Return only one [x,y] pair, normalized from 0 to 1000 with origin at the top left. No explanation or markdown.” It validates the pair and produces a label. A pointing request does not become a click.
4. **Action loop.** For an actual task, the model proposes structured steps such as click, type, press, open, or scroll. OpenSky validates them, applies its approval/input checks, executes, captures an updated screen, and asks again as needed. The reviewed local client limits its loop to 20 iterations.

The small vision model does not need to be Sphere's main conversational model. A useful design is to keep the existing agent for planning and use the local VLM only for questions such as “where is this control?”

### Two inference protocols, plus a bundled option

- OpenSky's dedicated Ollama client uses native `POST /api/chat`, with base64 image data in `messages[].images`. It checks `/api/show` for vision capability and rejects remote/cloud model metadata. Pointing uses temperature 0, thinking disabled, and an 80-token output budget.
- Its Studio client uses OpenAI-compatible `POST /v1/chat/completions`, with images in `image_url` content blocks. The generic “Connect your own server” option also supports compatible servers; model discovery uses `/v1/models` and a small image test.
- On Mac and Windows, the built-in local setup can run a bundled `llama-server` instead of requiring Ollama. It downloads Qwen3-VL 2B Instruct Q4_K_M weights and the separate F16 vision projector, about 1.9 GB total. Copying this route requires both files, not just the language-model GGUF.

For Sphere, Ollama is the easiest initial operational choice. Do not install Ollama, Studio, and llama.cpp together just to reproduce this feature.

## What the quoted benchmark means

The author's Qwen3-VL 2B run returned a point inside each of seven controls, with a median wait of 1.14 seconds. Each model received a warm-up followed by the seven prepared screenshots. The machine was an Apple M3 Max with 48 GB unified memory.

The clock included server/model checks, inference, and response validation. It excluded screen capture, image conversion, drawing, speech transcription, and actual clicking. Seven hits do not establish reliable performance across arbitrary applications or longer workflows. Measure Sphere's end-to-end performance separately.

Qwen3-VL 2B is the sensible first candidate because it was the fastest successful model in that small test. The larger Qwen variants did not improve its seven-target score. Gemma 3 4B missed six targets. The reported Qwen4 result used MonstarX Studio with MLX on Apple silicon; it is not evidence for that speed on a Linux VPS. Start small and test the actual deployment hardware before upgrading.

## Deployment architecture for Sphere

Use this division of responsibilities:

```text
Existing Sphere agent / MCP client
                 |
       Sphere MCP tools and job routing
          /                       \
Local inference service      Desktop worker
Ollama + Qwen3-VL            capture / controls / input
          ^                       |
          +--- screenshot --------+
```

The desktop worker must run in the graphical session of the computer being controlled. A VPS with only SSH access has no access to a separate Windows desktop. Hosting the model on the VPS does not give it screen capture or mouse control on that PC. For browser-only jobs, an existing browser automation worker may already provide everything needed.

If inference runs on the desktop machine, screenshots can stay there. If inference runs on the Sphere host, screenshots travel to that host. Both can be self-hosted, but only the first keeps images entirely on the desktop computer.

An MCP endpoint and an OpenAI-compatible inference endpoint are different services. Do not assume that `https://mcp.spherein.space/v1` already exists. Inspect current routes before adding any. Prefer internal/private access from the Sphere backend to inference. If an external OpenAI-compatible endpoint is needed, give it an explicitly configured authenticated route; do not expose raw Ollama publicly.

## Inventory before installing

Determine the host OS, CPU architecture, RAM, free disk, accelerator availability, existing container/service setup, model servers, and current MCP tools. On Linux, useful read-only checks include:

```sh
uname -a
free -h
df -h
command -v ollama
command -v nvidia-smi
command -v node
command -v docker
curl -fsS http://127.0.0.1:11434/api/tags
curl -fsS http://127.0.0.1:11434/v1/models
```

Run the available checks individually; missing commands or an unreachable loopback port are inventory findings. Run `nvidia-smi` if present and inspect other configured accelerators as appropriate. Check service/container configuration before deciding a server is absent: it may use another address or port. Do not dump environment variables or configuration secrets into the report.

If an existing server already supports vision input for a suitable local model, reuse it after a real image test. A model name or a successful `/v1/models` response alone does not prove image support.

## Install only what is missing

1. **Inference:** install the current official [Ollama](https://ollama.com/download) build for the host OS only if no suitable server exists. Use the appropriate GPU runtime if available. Keep the listener internal; disable cloud features for a local-only deployment. Register it with the host's existing service manager or container system.
2. **Model:** inspect installed models, then run the following only if the chosen model is missing:

   ```sh
   ollama pull qwen3-vl:2b-instruct
   ollama show qwen3-vl:2b-instruct
   ollama ps
   ```

   Pulling downloads weights; the first inference loads them. Check actual resident memory and CPU/GPU placement during a request. Allow room for weights, image processing, context/KV cache, and other Sphere services. Upstream's bundled desktop route checks for 8 GB system memory and 3 GB disk; that is not a measured Ollama VRAM requirement or a latency guarantee.
3. **Adapter:** extend Sphere's existing MCP server in its existing language. An Ollama HTTP client is sufficient for inference; Electron and the full OpenSky application are unnecessary for a screenshot tool.
4. **Desktop worker:** reuse existing screen capture and input tools first. Otherwise add the appropriate OS driver to a worker running in the user's graphical session. On Windows, account for display scaling and session access. On Linux, select an implementation for the actual X11/Wayland compositor and permissions.
5. **Voice, optional later:** add Whisper only if voice input is wanted. OpenSky uses whisper.cpp with `/health` and multipart `POST /inference`; its standalone default port is 8178. Text targeting does not require Whisper, TTS, or an audio-capable model.

Do not install MonstarX Studio or a larger model initially. Revisit them only if actual Sphere evaluations identify a reason.

## Minimal inference smoke test

On the inference machine, create `request.json` from a harmless screenshot, replacing `BASE64_PNG_BYTES` with its real base64 bytes, without a data-URL prefix:

```json
{
  "model": "qwen3-vl:2b-instruct",
  "stream": false,
  "think": false,
  "messages": [
    {
      "role": "user",
      "content": "Point to the center of the Save button in this screenshot. Return only one [x,y] pair, normalized from 0 to 1000 with origin at the top left. No explanation or markdown.",
      "images": ["BASE64_PNG_BYTES"]
    }
  ],
  "options": { "temperature": 0, "num_predict": 80 }
}
```

```sh
curl -fsS http://127.0.0.1:11434/api/chat \
  -H 'Content-Type: application/json' \
  --data-binary @request.json
```

The response's `message.content` should contain a pair such as `[512,304]`. Parse it strictly and reject malformed responses or values outside 0–1000. This tests localization only; it must not send desktop input. Avoid printing the encoded screenshot into operational logs.

For an OpenAI-compatible adapter, use `/v1/chat/completions`, replace `images` with an `image_url` content block whose URL is `data:image/png;base64,...`, and read `choices[0].message.content`. Capability-test the exact server/model combination; image support and tool-calling support are separate requirements.

## Proposed MCP surface

These are proposed Sphere tools, not existing OpenSky MCP tool names:

- `vision_status()` — report backend health, installed model/capability, and worker availability without initiating an action.
- `desktop_capture(worker_id)` — return an opaque screenshot ID, capture time, dimensions, display ID, origin, and scale/coordinate transform.
- `vision_locate(screenshot_id, target)` — return a normalized point, mapped worker coordinates, model ID, and elapsed time. No input side effects. Return a clear failure when the result cannot be validated; do not invent a confidence score from coordinate output.
- `vision_describe(screenshot_id, question)` — answer a screen question without executing anything.
- `desktop_act(worker_id, screenshot_id, action)` — validate and execute an explicit action through the existing worker and approval mechanism.
- `desktop_cancel(job_id)` — cancel inference and prevent pending actions from executing.

Prefer screenshot IDs over arbitrary server-side file paths. Keep image access scoped to the requesting session. Serialize actions per worker and cap inference concurrency initially at one to avoid overlapping desktop changes and memory pressure.

### Coordinate handling

For an uncropped image of width W and height H, convert a normalized point with `x = round(x_norm * (W - 1) / 1000)` and the corresponding formula for y. Then apply the capture-to-worker transform, including crop offset, monitor origin, display scaling, and rotation if relevant. This is a proposed Sphere mapping; preserve the selected worker's coordinate conventions.

Bind each action to the screenshot and target window that produced it. Reject stale captures or revalidate the target before input if the window, resolution, or display has changed. Keep accessibility-based control activation when available. Treat model coordinates as proposals, not proof that the intended button was identified.

Copy OpenSky's useful execution properties: allowlisted actions, strict parameter validation, bounded loops, explicit stop, and cancellation tokens checked again after asynchronous work. Approval policy belongs in Sphere/worker code, not in model-generated fields. A late response from a cancelled job must never trigger a click. Obtain a fresh observation after a state-changing action and verify the intended outcome before reporting success.

## Faster path: try upstream first

For a human-operated trial, install the upstream desktop app on the target machine and connect it to local Ollama at `http://localhost:11434/v1` using “Connect your own server.” On Mac/Windows, the built-in local setup is another option with no separate Ollama installation.

For a source/CLI experiment, upstream supports:

```sh
git clone https://github.com/saadkamal/opensky.git
cd opensky
git checkout 84115c51439e8a81d809c53bdbe83d024b00e413
npm ci
node bin/opensky-cli.js --provider ollama --model qwen3-vl:2b-instruct --json "what is on screen?"
```

Use a supported Node version; upstream declares >=22.13.0 and documents Node 24 for its engineering reproduction commands. Run desktop operations in a graphical session with the required native tools/permissions. Do not run an Electron application on a bare VPS just to serve model inference.

The CLI is not a turnkey unattended MCP controller: approval-requiring batches are rejected without a controlling terminal, Windows lacks its `/dev/tty` approval path, and model typing/keypress batches currently lack focused-window support on Windows and macOS. Preserve these limitations when evaluating it. A dedicated Sphere adapter using existing workers is the better route for service integration. The dedicated upstream Ollama client also fixes its host to loopback; use the generic custom-server path or a deliberate adapter for remote inference.

## Acceptance and return report

Validate with representative screenshots from the actual target applications, including small controls, repeated labels, multiple display scales, and missing targets. Begin with marks/returned coordinates. Record cold load separately from warm latency, median and p95 request time, capture/transfer/inference/action time, target hit rate, and memory use. Do not use the seven upstream screenshots as the entire acceptance suite.

Verify that malformed output produces no input, a changed target invalidates a pending action, cancellation suppresses late responses, and model failure does not silently fall back to a cloud provider. Confirm an ordinary screenshot request works after restarting the configured services.

Return an inventory of what already existed, what was installed, the selected model and resolved version/digest where available, internal endpoint, service start/stop instructions, measured resource use and latency, and any desktop-worker limitations. Clearly distinguish components configured from components actually tested.

## Source references

- [Local installation and server options](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/docs/local.md)
- [Benchmark hardware, methods, and limitations](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/docs/latency.md)
- [Local vision protocol and action loop](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/app/local-vision.js)
- [Local endpoints and model capability checks](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/app/local-services.js)
- [Accessibility control mapping](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/app/controls/map.js)
- [Bundled llama.cpp model and projector](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/app/on-device.js)
- [CLI usage and current restrictions](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/docs/cli.md)
- [MIT license](https://github.com/saadkamal/opensky/blob/84115c51439e8a81d809c53bdbe83d024b00e413/LICENSE)
