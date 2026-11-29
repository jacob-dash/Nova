"""Media control for the user's browser, LibreWolf. Nothing here plays anything
itself: it works the browser the same two ways the user's own hotkeys do
(Documents/ChatGPT/Pepsi/media_pause_key.py and ~/librewolf_mute.pyw), only
addressed to LibreWolf by name instead of to whatever Windows picks.

  play / pause   LibreWolf's Windows media session, the route the Pause key takes.
                 Neither the hotkey nor this ever sends the global media key;
                 here LibreWolf's own media session is told to play or pause,
                 so the Stream Wall never gets it by mistake. No window is
                 focused and no key is typed into the page.
  mute / unmute  LibreWolf's entry in the Windows volume mixer, as the Mouse
                 Button 4 helper does (pycaw). Only the browser goes quiet; Nova's voice
                 and everything else keep their sound.

The Stream Wall (the grid of live streams on the right monitor) is muted and
unmuted through its own local control page. The Market Wall has no video and no
sound of its own apart from Nova's voice, so there is nothing to control there.

config.json, all optional: "media_browser_exe" (default "librewolf.exe"),
"media_browser_id" (its Windows media id, found by itself otherwise) and
"stream_wall_url" (default "http://localhost:8791")."""
import asyncio
import json
import re

import httpx

from app import toolkit

CONTROLS = {"play": "TryPlayAsync", "pause": "TryPauseAsync", "toggle": "TryTogglePlayPauseAsync",
            "next": "TrySkipNextAsync", "previous": "TrySkipPreviousAsync"}
SOUND = ("mute", "unmute", "volume_up", "volume_down")
FIREFOX_ID = re.compile(r"[0-9A-F]{16}")   # Firefox-family browsers use their install hash
STREAM_SLOTS = 8

# Finds the browser's media id from its Start menu entry for private windows,
# which is that id plus a suffix.
FIND_ID = (
    "Get-StartApps | Where-Object { $_.AppID -like '*;PrivateBrowsingAUMID' -and $_.Name -like '__NAME__*' } "
    "| ForEach-Object { $_.AppID.Split(';')[0] } | Select-Object -First 1"
)
# Single quotes only: the script is handed to PowerShell on its command line.
SESSIONS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(5000) | Out-Null; $t.Result }
$mgrType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$propType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType = WindowsRuntime]
$mgr = Await ($mgrType::RequestAsync()) $mgrType
$mine = @($mgr.GetSessions() | Where-Object { $_.SourceAppUserModelId -match '__MATCH__' })
$did = $false
__CONTROL__
$found = @()
foreach ($s in $mine) {
  $p = Await ($s.TryGetMediaPropertiesAsync()) $propType
  $found += @{ state = [string]$s.GetPlaybackInfo().PlaybackStatus; title = $p.Title; artist = $p.Artist }
}
ConvertTo-Json -Compress @{ did = [bool]$did; sessions = $found }
"""
_browser_id = None


def _exe(ctx) -> str:
    return str(ctx.cfg.get("media_browser_exe") or "librewolf.exe").lower()


def _name(ctx) -> str:
    return {"librewolf": "LibreWolf", "firefox": "Firefox"}.get(_exe(ctx).removesuffix(".exe"), _exe(ctx).removesuffix(".exe"))


async def _match(ctx) -> str:
    """A pattern for the browser's media sessions (private windows carry a suffix)."""
    global _browser_id
    if _browser_id is None:
        found = str(ctx.cfg.get("media_browser_id") or "").strip()
        if not found:
            found = (await ctx.powershell(FIND_ID.replace("__NAME__", _name(ctx)), 30)).strip()
        _browser_id = found if FIREFOX_ID.fullmatch(found) else ""
    return f"^{_browser_id}" if _browser_id else "^[0-9A-F]{16}($|;)"


def _playing(sessions) -> str:
    lines = []
    for s in sessions:
        what = s.get("title") or "something untitled"
        lines.append(f"{what}{' by ' + s['artist'] if s.get('artist') else ''}, {s['state'].lower()}")
    return "; ".join(lines)


async def _playback(ctx, action) -> str:
    control = ""
    if action in ("pause", "next", "previous"):   # pause every tab that is playing
        control = f"foreach ($s in $mine) {{ if (Await ($s.{CONTROLS[action]}()) ([bool])) {{ $did = $true }} }}; Start-Sleep -Milliseconds 700"
    elif action in CONTROLS:                       # play or toggle only the most recent one
        control = f"if ($mine.Count) {{ $did = Await ($mine[0].{CONTROLS[action]}()) ([bool]); Start-Sleep -Milliseconds 700 }}"
    script = SESSIONS.replace("__MATCH__", await _match(ctx)).replace("__CONTROL__", control)
    out = await ctx.powershell(script, 30)
    try:
        data = json.loads(out[out.index("{"):])
    except ValueError:
        return f"Error: Windows' media controls did not answer. {out[:300]}"
    sessions = data.get("sessions") or []
    sessions = [sessions] if isinstance(sessions, dict) else sessions
    if not sessions:
        return (f"{_name(ctx)} has no video or music open that Windows can control "
                "(the tab has to have started playing at least once).")
    if action == "status":
        return f"In {_name(ctx)}: {_playing(sessions)}."
    if not data.get("did"):
        return f"{_name(ctx)} did not accept '{action}'. As it stands: {_playing(sessions)}."
    return f"Done ({action}). In {_name(ctx)} now: {_playing(sessions)}."


def _sound(ctx, action, amount) -> str:
    """The browser's own volume in the Windows mixer. Runs in a worker thread."""
    import comtypes
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        sessions = [
            s.SimpleAudioVolume for s in AudioUtilities.GetAllSessions()
            if s.Process and s.Process.name().lower() == _exe(ctx)
        ]
        if not sessions:
            return (f"{_name(ctx)} has no entry in the volume mixer right now. "
                    "It gets one once a tab has made sound.")
        if action in ("mute", "unmute"):
            for s in sessions:
                s.SetMute(1 if action == "mute" else 0, None)
        elif action in ("volume_up", "volume_down"):
            step = max(1, min(100, int(amount or 10))) / 100 * (1 if action == "volume_up" else -1)
            for s in sessions:
                s.SetMasterVolume(max(0.0, min(1.0, s.GetMasterVolume() + step)), None)
        muted = any(s.GetMute() for s in sessions)
        level = round(max(s.GetMasterVolume() for s in sessions) * 100)
        return f"{_name(ctx)}'s sound is {'muted' if muted else 'on'}, at {level} percent of the system volume."
    finally:
        comtypes.CoUninitialize()


async def _stream_wall(ctx, action, slot) -> str:
    base = str(ctx.cfg.get("stream_wall_url") or "http://localhost:8791").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            if action in ("mute", "unmute"):
                number = None
                if action == "unmute":
                    number = max(1, min(STREAM_SLOTS, int(slot or 1))) - 1
                sent = await client.post(f"{base}/api/action", json={"do": "audio", "slot": number})
                if sent.status_code != 200:
                    return f"Error: the Stream Wall refused that ({sent.text[:200]})."
            elif action != "status":
                return ("The Stream Wall shows live streams, which cannot be paused or skipped. "
                        "You can mute it, or unmute one stream by its number (1 to 8).")
            state = (await client.get(f"{base}/api/state")).json()
    except (httpx.HTTPError, ValueError):
        return "The Stream Wall is not running, so there is nothing to control there."
    slots = state.get("slots") or []
    heard = state.get("audio")
    if heard is None or not (0 <= heard < len(slots)) or not slots[heard]:
        sound = "The Stream Wall is muted."
    else:
        sound = f"The Stream Wall is playing the sound of stream {heard + 1}: {slots[heard].get('title', '')[:80]}."
    if action != "status":
        return sound
    listing = [f"{i + 1}: {s.get('title', '')[:70]}" for i, s in enumerate(slots) if s]
    return "\n".join([sound, "Streams showing:"] + (listing or ["(none)"]))


@toolkit.tool(
    "media_control",
    "Control the video or music playing in the user's web browser, LibreWolf: "
    "pause it, play it, mute or unmute the browser's sound, or say what is "
    "playing. Also mutes or unmutes the Stream Wall, the grid of live streams "
    "on the right monitor. It does not play anything itself.",
    {
        "action": ("string", "One of: pause, play, toggle, mute, unmute, status (what is playing and whether it is muted), volume_up, volume_down, next, previous"),
        "target": ("string", "Optional. 'browser' (LibreWolf, the default) or 'stream wall'"),
        "amount": ("integer", "Optional, for volume_up and volume_down: how many percent to move the browser's volume, 10 by default"),
        "slot": ("integer", "Optional, for unmuting the stream wall: which stream gets the sound, 1 to 8"),
    },
    required=["action"],
    approval="safe",
    keywords=["video", "videos", "music", "song", "youtube", "mute", "unmute", "muted", "sound",
              "audio", "louder", "quieter", "skip", "librewolf", "browser", "stream wall"],
    guide="When the user asks you to pause, play or resume the video, or to mute "
    "or unmute the sound, do it with media_control. It acts on their browser, "
    "LibreWolf, unless they name the Stream Wall. Mute means the browser's sound "
    "only; you keep your voice. It cannot choose or start a video: use the open "
    "tool for that. The Market Wall has no video or sound to control.",
)
async def media_control(args, ctx):
    action = str(args["action"]).strip().lower().replace(" ", "_")
    target = str(args.get("target") or "browser").strip().lower().replace("_", " ")
    if action not in CONTROLS and action not in SOUND and action != "status":
        return f"Error: unknown action '{action}'. Use one of: status, {', '.join(CONTROLS)}, {', '.join(SOUND)}."
    if "market" in target:
        return ("The Market Wall only shows stock tiles: it has no video, and its only sound is your "
                "own voice. Videos are in LibreWolf (target 'browser') or on the Stream Wall.")
    if "stream" in target:
        return await _stream_wall(ctx, action, args.get("slot"))
    if action in SOUND:
        return await asyncio.to_thread(_sound, ctx, action, args.get("amount"))
    result = await _playback(ctx, action)
    if action == "status":  # what is playing, and whether it can be heard
        result += " " + await asyncio.to_thread(_sound, ctx, "status", None)
    return result
