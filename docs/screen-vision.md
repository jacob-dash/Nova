# Sphere screen vision

Nova can use a separate, small vision worker through Sphere's OpenAI-compatible model gateway. Her chat and tool models stay as configured. Screenshots go to the selected Sphere worker, which may be another PC. No extra Ollama, Electron or Whisper installation is needed on Nova's PC.

Find `screen_vision` with `find_tools`. Its actions are:

- `status`: list available models and show the selected vision worker; sends no screenshot.
- `describe`: capture a visible window or monitor and answer `question`.
- `locate`: capture and locate a named `target`, returning checked `computer_click` arguments. It sends no mouse input and draws no overlay.

For captures, supply `window` (title/program, already visible and unobscured) or `monitor` (1 is leftmost, default 1). It does not focus windows automatically. Use the existing window controls first if necessary.

Examples to say to Nova:

> Check the Sphere screen vision worker.
>
> Use Sphere vision to explain the error in the editor window.
>
> Use Sphere vision to locate the Save button in the editor, then click the checked target.

## Configuration

Set this object in the local config and restart Nova once:

```json
"screen_vision": {
  "enabled": true,
  "base_url": "https://mcp.spherein.space/v1",
  "model": "sphere-worker/sphere-vision",
  "bearer_env": "SPHERE_API_KEY"
}
```

Screenshot requests go to `https://mcp.spherein.space/v1/chat/completions`, with the screenshot in an OpenAI-style `image_url` content block beside the text prompt. Sphere's `/mcp` chat tool accepts text only and is not used for screenshot inference.

The live configuration selects the exact `sphere-worker/sphere-vision` ID, with no fallback. The authenticated model list is refreshed for each request. If it is absent, the request fails without selecting another worker. Optional alias and exact-fallback configuration remains supported for other installations. A listed model still needs a real image test; discovery alone cannot prove vision capability.

Use `bearer_env` to name an existing credential's environment variable, or `bearer_file` to reference its existing private file in local configuration. The live installation reuses its saved Sphere bearer file. Files may contain the token alone or an Authorization-style `Bearer ...` value; the prefix is normalized. Credentials are reread for each request and never enter tool arguments or chat. The gateway's loopback local credential is used only with loopback endpoints.

## Target checks

`locate` asks for a normalized 0–1000 point, maps it to the original capture's pixels, and returns a short-lived target ID. The existing `computer_click` tool accepts that ID and uses its stored position instead of remapping model-supplied coordinates. Existing effect and sensitive-window approval checks still apply.

The worker runs in Nova's interactive Windows session. Its existing DPI-aware capture helper returns physical screen bounds. Map each normalized axis with `round(value * (capture_size - 1) / 1000)`, then add the capture's physical desktop origin. Monitor origins can be negative. Resizing the inference image does not change these normalized proportions. Windows scaling is already accounted for by the physical capture dimensions; multiplying again by the display scale would misplace the point. Results include `normalized`, `capture_bounds`, and `desktop_pixels` for inspection.

Targets live in memory for 120 seconds from capture, are single-use, and are bound to the capture region, window handle when applicable, and exact pixels in a patch extending 64 pixels around the target. Changed target pixels, window geometry, display layout, expiry, or cancellation during inference prevent a usable target from being returned/executed. Screenshot dimensions must agree with the physical capture bounds. Nova's session cancellation clears completed targets and advances a generation counter so late responses cannot create new ones. Targets are not written to disk. Concurrent vision requests are serialized.

Exact patch matching is conservative: video, blinking carets, hover effects, or an approval overlay near the target can invalidate it. Changes outside the target patch do not invalidate it. Prefer a static control and locate again after a change. A valid point is still a model prediction; these checks cannot prove the button has the intended meaning. Missing/ambiguous targets and malformed responses produce no target. Recheck the screen after an action before claiming success.

## Verification

Run modules in separate processes:

```text
python -m unittest tests.test_screen_vision
python -m unittest tests.test_tool_catalog
python -m unittest tests.test_taint
python -m unittest tests.test_live_desktop
python -m unittest tests.test_act_first
```

The unit tests use fake HTTP servers and synthetic pixels. `evals/screen-vision.json` supplies a fixture-only CLI evaluation for discovery, read-only description, and checked clicks. No real desktop action is executed by that evaluation.

Use `python -m verify.sphere_vision_dry` for screenshot-only verification. It opens a synthetic window with a visible Save button, calls the normal screenshot workflow, prints the returned normalized pair and mapped desktop coordinates, and independently compares the point with the button's actual widget bounds. Input dispatch primitives are blocked; it sends no cursor movement, click, keystroke or typing. It clears all test targets and closes the window afterwards.

On December 19, 2026, the HTTPS dry test used `sphere-worker/sphere-vision` and returned `[750,760]` in 37.19 seconds. Physical capture bounds were `[89,80,804,647]`, at 144 DPI (150% scaling), on a monitor with origin `[0,0]`. The mapped desktop point `[691,571]` was inside the Save button bounds `[591,525,200,100]`. The input-call count was zero. The test ran in interactive Windows session 1. No target from the test was retained.
