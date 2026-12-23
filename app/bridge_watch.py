"""Whether phone alerts can reach the owner at all.

Every alert leaves through the Discord bridge, which is a separate program: nova-bridge (the
full one) or, where that is missing, discord/bridge.mjs run by Node, which has no polls. On
2026-12-19 the full one vanished and the backup ran for days with nobody told. BridgeWatch
gives app/phone_alerts.py two things:

    observe()   one line when the backup has been running for a while, one when the full
                bridge is back
    blocked()   True while alerts cannot get out: one has waited in the outbox for STUCK
                seconds, or no bridge has run that long. The outside heartbeat is held
                meanwhile, so the outside watcher speaks up when this PC cannot.

A bridge switched off on purpose blocks the heartbeat too: alerts really do reach nobody."""
import os
from pathlib import Path

from . import discord_outbox

LOOK_EVERY = 60      # seconds between looks at which bridge runs
SETTLED = 120        # the backup must have run this long before it is news
STUCK = 300          # an alert waiting, or no bridge running, this long: nothing gets out


def lock_file() -> Path:
    """Written by the running bridge, whichever it is: its process id."""
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "waifu" / "discord-bridge" / "bridge.pid"


def process_name(pid: int) -> str | None:
    """The program behind one process id, or None when there is none. One process, not a walk."""
    import psutil
    try:
        return psutil.Process(pid).name()
    except psutil.NoSuchProcess:
        return None


def running_kind(lock=None, name_of=process_name) -> str:
    """"full", "fallback", "none", or "unknown" when it cannot be told."""
    try:
        name = (name_of(int(Path(lock or lock_file()).read_text(encoding="utf-8").strip())) or "").lower()
    except FileNotFoundError:
        return "none"
    except Exception:   # half-written, or the process may not be read
        return "unknown"
    return "full" if name.startswith("nova-bridge") else "fallback" if name.startswith("node") else "none"


class BridgeWatch:
    def __init__(self, data_dir, kind=running_kind):
        self.data_dir, self._kind = data_dir, kind
        self.kind, self.since, self.looked = "unknown", 0.0, None
        self.told = False      # the backup was reported; kept across restarts by the Alerter

    def observe(self, now) -> list[str]:
        if self.looked is not None and now - self.looked < LOOK_EVERY:
            return []
        self.looked = now
        kind = self._kind()
        if kind != self.kind:
            self.kind, self.since = kind, now
        if kind == "fallback" and not self.told and now - self.since >= SETTLED:
            self.told = True
            return ["**Nova is on her backup Discord bridge.** The full one is missing or will not start. "
                    "Messages still arrive; polls do not, so questions come as messages to reply to."]
        if kind == "full" and self.told:
            self.told = False
            return ["**The full Discord bridge is back.** Polls work again."]
        return []

    def oldest_waiting(self, now) -> float:
        """How long the oldest unposted message has waited, in seconds (0 with none)."""
        stamps = []
        for file in discord_outbox.folder(self.data_dir).glob("msg-*.json"):
            try:
                stamps.append(int(file.stem[4:]) / 1e6)   # milliseconds, then a three-digit counter
            except ValueError:
                continue
        return max(0.0, now - min(stamps)) if stamps else 0.0

    def blocked(self, now) -> bool:
        return (self.kind == "none" and now - self.since >= STUCK) or self.oldest_waiting(now) >= STUCK
