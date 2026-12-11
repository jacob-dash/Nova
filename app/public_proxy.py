"""The only way out for her headless and tool browsers (plugins/browser_control.py,
app/site_reader.py): a small HTTP proxy on loopback that dials public addresses only.

A page's own requests (scripts, fetch, XHR, frames, websockets) were checked by
Playwright route handlers that kept a "public host" verdict while Chromium looked
the name up again by itself, so a name answering public for the check and
127.0.0.1 for Chromium (DNS rebinding) could reach this PC (audit 2026-12-09,
finding 20a). With every browser started through this proxy, Chromium resolves
nothing itself: the proxy resolves each host at the moment of connecting, refuses
when any address is on this PC or the local network (web._public_ip, the rule
every other fetch of hers uses), and dials the address it checked. Loopback
destinations go through it too (the bypass list is "<-loopback>"), and Chromium's
own resolver is switched off (BROWSER_ARGS), so a request that somehow skipped the
proxy finds no address. WebRTC may not send UDP outside the proxy.

HTTPS and websockets come as CONNECT tunnels (TLS stays end to end between the
browser and the site); plain HTTP as absolute-form requests, sent on with
Connection: close so one connection carries one request to one checked host.
"""
import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

from . import web

HEAD_LIMIT = 64 * 1024
HEAD_SECONDS = 30
CONNECT_SECONDS = 10
CHUNK = 64 * 1024
# Chromium flags for every browser started through the proxy (see the docstring).
BROWSER_ARGS = [
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
]
_HOP_HEADERS = {b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive"}


class Refused(Exception):
    pass


async def public_addresses(host, port):
    """The addresses to dial for host, all public, or Refused."""
    host = host.strip("[]").rstrip(".")
    if not host:
        raise Refused("no host")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise Refused(f"cannot resolve {host}") from None
    ips = []
    for info in found:
        ip = web._public_ip(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
        if ip is None:
            raise Refused(f"{host} is on this PC or the local network")
        ips.append(str(ip))
    if not ips:
        raise Refused(f"cannot resolve {host}")
    return list(dict.fromkeys(ips))


async def _dial(host, port):
    last = None
    for ip in await public_addresses(host, port):
        try:
            return await asyncio.wait_for(asyncio.open_connection(ip, port), CONNECT_SECONDS)
        except (OSError, asyncio.TimeoutError) as e:
            last = e
    raise Refused(f"cannot reach {host}") from last


async def _pipe(reader, writer):
    try:
        while True:
            data = await reader.read(CHUNK)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (OSError, asyncio.IncompleteReadError, ConnectionError):
        pass


async def _splice(a_reader, a_writer, b_reader, b_writer):
    """Copy both ways until either side is done, then close both."""
    tasks = [asyncio.create_task(_pipe(a_reader, b_writer)), asyncio.create_task(_pipe(b_reader, a_writer))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        for w in (a_writer, b_writer):
            try:
                w.close()
            except Exception:
                pass


def _split_host_port(authority, default):
    if authority.startswith("["):
        host, _, rest = authority[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    else:
        host, _, port = authority.rpartition(":") if authority.count(":") == 1 else (authority, "", "")
    return host, int(port) if port.isdigit() else default


async def _refuse(writer, why):
    try:
        body = f"Refused by Nova's public-only proxy: {why}\n".encode()
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nConnection: close\r\n"
                     b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def _handle(reader, writer):
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_SECONDS)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError):
        writer.close()
        return
    lines = head.split(b"\r\n")
    try:
        method, target, version = lines[0].decode("latin-1").split(" ", 2)
    except ValueError:
        return await _refuse(writer, "bad request")
    try:
        if method.upper() == "CONNECT":
            host, port = _split_host_port(target, 443)
            up_reader, up_writer = await _dial(host, port)
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            return await _splice(reader, writer, up_reader, up_writer)
        url = urlsplit(target)
        if url.scheme != "http" or not url.hostname or url.username or url.password:
            return await _refuse(writer, "only http:// requests and CONNECT tunnels are carried")
        up_reader, up_writer = await _dial(url.hostname, url.port or 80)
    except Refused as e:
        return await _refuse(writer, str(e))
    except Exception:
        return await _refuse(writer, "bad request")
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    out = [f"{method} {path} {version}".encode("latin-1")]
    for line in lines[1:]:
        if not line:
            continue
        name = line.split(b":", 1)[0].strip().lower()
        if name not in _HOP_HEADERS:
            out.append(line)
    out.append(b"Connection: close")
    up_writer.write(b"\r\n".join(out) + b"\r\n\r\n")
    await _splice(reader, writer, up_reader, up_writer)


class _Proxy:
    def __init__(self):
        self.server = None
        self.loop = None
        self.lock = None

    async def url(self):
        """http://127.0.0.1:<port> of the proxy, started on this event loop when it is not yet."""
        loop = asyncio.get_running_loop()
        if self.loop is not loop or self.server is None:
            self.loop, self.server, self.lock = loop, None, asyncio.Lock()
        async with self.lock:
            if self.server is None:
                self.server = await asyncio.start_server(_handle, "127.0.0.1", 0, limit=HEAD_LIMIT)
        port = self.server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"


_proxy = _Proxy()


async def launch_options():
    """The proxy and args keywords for Playwright's chromium.launch / launch_persistent_context."""
    return {"proxy": {"server": await _proxy.url(), "bypass": "<-loopback>"}, "args": list(BROWSER_ARGS)}
