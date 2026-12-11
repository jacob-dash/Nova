"""Her browsers' public-only proxy (app/public_proxy.py, audit 2026-12-09 20a) and the Fish key file."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from app import public_proxy, voice


async def ask(request):
    url = (await public_proxy.launch_options())["proxy"]["server"]
    reader, writer = await asyncio.open_connection("127.0.0.1", int(url.rsplit(":", 1)[1]))
    writer.write(request)
    await writer.drain()
    line = await asyncio.wait_for(reader.readline(), 10)
    writer.close()
    return line


class ProxyTest(unittest.TestCase):
    def test_this_pc_and_the_network_are_refused(self):
        for host in ("127.0.0.1", "localhost", "10.0.0.1", "192.168.1.1", "[::1]", "169.254.169.254"):
            with self.assertRaises(public_proxy.Refused, msg=host):
                asyncio.run(public_proxy.public_addresses(host, 80))

    def test_refusals_on_the_wire(self):
        for request in (b"CONNECT 127.0.0.1:8777 HTTP/1.1\r\n\r\n",
                        b"GET http://localhost:8777/api/status HTTP/1.1\r\nHost: localhost:8777\r\n\r\n",
                        b"GET ftp://example.com/ HTTP/1.1\r\n\r\n"):
            self.assertTrue(asyncio.run(ask(request)).startswith(b"HTTP/1.1 403"), request)

    def test_launch_options_proxy_loopback_too(self):
        options = asyncio.run(public_proxy.launch_options())
        self.assertEqual(options["proxy"]["bypass"], "<-loopback>")
        self.assertTrue(any(a.startswith("--host-resolver-rules=MAP * ~NOTFOUND") for a in options["args"]))


class FishKeyFileTest(unittest.TestCase):
    def test_key_file_wins_over_the_inline_key(self):
        with tempfile.TemporaryDirectory() as folder:
            plain, line = Path(folder) / "a.key", Path(folder) / "b.env"
            plain.write_text("from-file\n", encoding="utf-8")
            line.write_text("# a comment\nFISH_API_KEY=\"from-env-file\"\n", encoding="utf-8")
            self.assertEqual(voice._fish_key({"fish_key_file": str(plain), "fish_api_key": "inline"}), "from-file")
            self.assertEqual(voice._fish_key({"fish_key_file": str(line)}), "from-env-file")
            self.assertEqual(voice._fish_key({"fish_key_file": str(Path(folder) / "none"), "fish_api_key": "inline"}),
                             "inline")
            self.assertEqual(voice._fish_key({}), "")


if __name__ == "__main__":
    unittest.main()
