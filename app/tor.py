"""A private Tor SOCKS proxy for Nova, started from the Tor Browser install.

Nova runs its own tor.exe on its own port and data folder, so it works whether
or not Tor Browser is open. The process is detached: one instance is shared by
Nova and the Discord lookups (separate processes) and reused across calls.
"""
import asyncio
import os
import socket
import subprocess
import time
from pathlib import Path

DEFAULT_PORT = 9152  # 9050 is often taken (Razer here); 9150 belongs to Tor Browser.
BOOT_TIMEOUT = 90


def port(cfg):
    return int(os.environ.get("TOR_SOCKS_PORT") or cfg.get("tor_socks_port") or DEFAULT_PORT)


def data_dir():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "waifu" / "tor"


def find_tor(cfg):
    configured = os.environ.get("TOR_EXE") or cfg.get("tor_exe")
    home = Path.home()
    candidates = [Path(configured).expanduser()] if configured else []
    for desktop in (home / "OneDrive" / "Desktop", home / "Desktop"):
        candidates.append(desktop / "Tor Browser" / "Browser" / "TorBrowser" / "Tor" / "tor.exe")
    return next((c for c in candidates if c.is_file()), None)


def listening(p):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", p)) == 0


def bootstrapped(log):
    try:
        return "Bootstrapped 100%" in log.read_text(encoding="utf-8", errors="replace")[-20000:]
    except OSError:
        return False


async def ensure(cfg):
    """Return a socks5h:// URL for a ready Tor proxy, starting tor.exe if needed.

    socks5h makes Tor resolve hostnames, so the target's DNS never leaves this PC.
    Raises RuntimeError when Tor cannot be started; callers must not fall back.
    """
    p = port(cfg)
    url = f"socks5h://127.0.0.1:{p}"
    folder = data_dir()
    log = folder / "notice.log"
    if listening(p) and (bootstrapped(log) or not log.exists()):
        return url  # ours (or a Tor the user pointed us at via tor_socks_port)
    if not listening(p):
        exe = find_tor(cfg)
        if not exe:
            raise RuntimeError("tor.exe not found. Install Tor Browser on the Desktop or set tor_exe in config.json.")
        folder.mkdir(parents=True, exist_ok=True)
        log.write_text("", encoding="utf-8")
        geo = exe.parent.parent / "Data" / "Tor"
        args = [str(exe), "--SocksPort", f"127.0.0.1:{p}", "--DataDirectory", str(folder / "data"),
                "--Log", f"notice file {log}", "--ClientOnly", "1", "--SocksPolicy", "accept 127.0.0.1"]
        if (geo / "geoip").is_file():
            args += ["--GeoIPFile", str(geo / "geoip"), "--GeoIPv6File", str(geo / "geoip6")]
        flags = 0x00000008 | 0x00000200 | 0x08000000  # detached, new group, no window
        subprocess.Popen(args, cwd=str(exe.parent), creationflags=flags if os.name == "nt" else 0,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
    deadline = time.monotonic() + BOOT_TIMEOUT
    while time.monotonic() < deadline:
        if listening(p) and bootstrapped(log):
            return url
        await asyncio.sleep(0.5)
    raise RuntimeError("Tor did not finish connecting in time. No request was sent.")
