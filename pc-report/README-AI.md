# Installing the Sphere PC reporter (instructions for an AI assistant)

You are on one of the owner's other PCs. This folder installs a small reporter. Once a minute it sends this PC's
whole-machine load (CPU %, memory, NVIDIA GPU load and video memory, free space per drive, uptime) to the
owner's status page at https://status.spherein.space. There it shows under **Other PCs**, and the owner gets a
Discord alert if this PC stops reporting or a drive drops under 10 % free. It only sends numbers and a label: no
process, user, host or network names. Nothing is opened on this PC; it only dials out over HTTPS.

## Files

- `install.cmd`: double-click installer for a person. It asks for admin rights, the label and the key.
- `setup-pc-report.ps1`: the installer itself. Needs an elevated PowerShell.
- `sphere-pc-report.ps1`: the reporter. Setup copies it to `%ProgramData%\sphere-pc-report` and runs it as the
  scheduled task `SpherePcReport` (SYSTEM, at startup).

## What to ask the owner for

1. **A sphere API key**, one per PC. The owner makes it in the portal at https://auth.spherein.space (API keys);
   any scope works, the key only has to be valid. Never create a key yourself.
   - Ask for it in a private or secret input if your tools have one (for example a secret prompt that saves it
     to a file). Do not ask them to paste it into the chat if you can avoid it.
   - Never print, log, echo or commit it, and don't keep a copy anywhere except where setup puts it. Setup
     stores it encrypted for this machine (DPAPI) in a folder only SYSTEM and Administrators can read.
2. **A label** for this PC: what the status page calls it. 1-24 characters: letters, digits, space, dot, dash
   or underscore, starting with a letter or digit. It must differ from every other PC's label, because two PCs
   with the same label overwrite each other. Suggest the PC's model or role (for example "OMEN", "Render box").
   The status page is public, so steer away from real names. If they have no preference, the computer name is
   the default.
3. **Admin rights.** Setup must run elevated. If your shell isn't elevated, ask the owner to approve an
   elevated run, or to double-click `install.cmd` themselves (it prompts for the label and key).

## Unattended install (your shell is elevated)

Put the key in a temporary file. Setup reads it, then deletes the file. Then run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-pc-report.ps1 -Label "<label>" -KeyFile "<path to key file>"
```

Setup registers and starts the task and sends one report. It should print `sent: ok (pc-<label>)`.

## Checking it

- `powershell -ExecutionPolicy Bypass -File .\sphere-pc-report.ps1 -Print` prints the report it would send,
  with no key or network needed. Safe to run any time.
- `Get-ScheduledTask SpherePcReport` should be Running. The log is
  `%ProgramData%\sphere-pc-report\report.log` (one line when the outcome changes).
- The PC should appear under Other PCs on https://status.spherein.space within a minute or two.

## If it fails

- `refused (401)` has two possible causes. Either the key is wrong or revoked (ask for a new one and rerun
  setup), or the main PC's gateway doesn't exempt the report route from its bot check yet. The second is a
  one-time change on the owner's main PC that you can't make from here: tell the owner it needs
  `"status.spherein.space": ["/status/api/pcs/report"]` in the gateway's `anubis.exempt`, and a Nova restart if
  the status page doesn't have the route yet (a 404/405 answer means that).
- `failed (HTTP 503)`: the main PC couldn't check the key just then. The task keeps retrying every minute.
- `failed (WebException)` or similar: there's no network, or status.spherein.space is down.

## Removing it

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-pc-report.ps1 -Remove
```

(Elevated.) This stops and removes the task and deletes `%ProgramData%\sphere-pc-report`, including the stored key.
The PC drops off the status page after 7 days of silence.

## Don't

- Don't change what the reporter sends (the server refuses unknown shapes) or add names, paths or addresses.
- Don't open ports, disable the firewall or install other software for this.
- Don't run it under a personal account's scheduled task instead of SYSTEM. It would stop reporting whenever
  that user signs out.
