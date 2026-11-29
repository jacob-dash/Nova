"""Offline regression checks for network, metadata and GitHub add-ons."""
import base64
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from plugins import file_metadata as metadata, github_contacts as github, network_info as network


class InformationTests(unittest.IsolatedAsyncioTestCase):
    async def test_nonpublic_ips_never_leave_machine(self):
        with patch.object(network.web, "_get", AsyncMock()) as get:
            for ip in ("127.0.0.1", "192.168.1.1", "::1", "::ffff:192.168.1.1", "224.0.0.1"):
                result = await network.ip_information({"ip": ip}, None)
                self.assertIn("no external lookup", result)
            get.assert_not_awaited()

    async def test_ip_location_and_invalid_input(self):
        record = {"success": True, "ip": "8.8.8.8", "city": "Example", "connection": {"asn": 15169}}
        with patch.object(network.web, "_get", AsyncMock(return_value=(200, "application/json", json.dumps(record), "https://ipwho.is/8.8.8.8"))):
            result = await network.ip_information({"ip": "8.8.8.8"}, None)
            self.assertIn("15169", result)
            self.assertIn("Approximate", result)
        self.assertIn("failed", await network.ip_information({"ip": "example.com"}, None))

    async def test_wireless_uses_fixed_read_only_commands(self):
        ctx = SimpleNamespace(powershell=AsyncMock(return_value="SSID: sample"))
        with patch.object(network.sys, "platform", "win32"):
            await network.wireless_network_info({"nearby": True}, ctx)
            command = ctx.powershell.call_args.args[0]
            self.assertEqual(command, "netsh wlan show interfaces\nnetsh wlan show networks mode=bssid")
            await network.webcam_information({}, ctx)
            self.assertIn("Win32_PnPSignedDriver", ctx.powershell.call_args.args[0])

    def test_github_targets(self):
        self.assertEqual(github._target("https://github.com/example/project.git/blob/main/a"), ("example", "project"))
        for url in ("http://github.com/user", "https://github.com.evil.test/user", "https://user@github.com/user", "https://github.com/u/.."):
            with self.assertRaises(ValueError):
                github._target(url)

    async def test_github_emails_have_sources_and_noreply_is_excluded(self):
        async def api(path):
            if path.startswith("users/"):
                return {"email": "contact@example.com"}
            if path.endswith("/readme"):
                return {"encoding": "base64", "content": base64.b64encode(b"Email contact@example.com or team@example.org").decode(), "html_url": "https://github.com/u/r/blob/main/README.md"}
            return [{"html_url": "https://github.com/u/r/commit/abc", "commit": {
                "author": {"email": "historical@example.com"},
                "committer": {"email": "123+u@users.noreply.github.com"}}}]
        with patch.object(github, "_api", api):
            result = await github.github_contact_emails({"url": "https://github.com/u/r"}, None)
        data = json.loads(result.split("\n")[-1])
        self.assertEqual(len(data["emails"]), 3)
        self.assertEqual(data["excluded_noreply_addresses"], 1)
        self.assertEqual(len(data["emails"][0]["evidence"]), 2)
        self.assertIn("unverified attribution", result)
        self.assertIn("/commit/abc", result)

    async def test_github_partial_failure_is_explicit(self):
        with patch.object(github, "_api", AsyncMock(side_effect=[{"email": "hi@example.com"}, ValueError("rate limit"), ValueError("rate limit")])):
            result = await github.github_contact_emails({"url": "https://github.com/u/r"}, None)
        self.assertIn("hi@example.com", result)
        self.assertIn("rate limit", result)

    def test_local_image_and_document_properties(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "photo.jpg"
            exif = Image.Exif()
            exif[315] = "Sample Author"
            Image.new("RGB", (23, 17)).save(image, exif=exif)
            result = metadata.inspect_file_metadata({"path": str(image)}, None)
            self.assertIn("Sample Author", result)
            self.assertIn('"width": 23', result)
            doc = Path(folder) / "sample.docx"
            with zipfile.ZipFile(doc, "w") as archive:
                archive.writestr("docProps/core.xml", '<core xmlns:dc="urn:dc"><dc:creator>Document Author</dc:creator></core>')
                archive.writestr("docProps/custom.xml", '<Properties><property name="Project"><value>Sample</value></property></Properties>')
            result = metadata.inspect_file_metadata({"path": str(doc)}, None)
            self.assertIn("Document Author", result)
            self.assertIn("Project", result)
            self.assertNotIn('"error"', result)

    def test_document_rejects_entity_and_large_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            doc = Path(folder) / "bad.docx"
            for body in ('<!DOCTYPE x [<!ENTITY x "unsafe">]><x>&x;</x>', "x" * (metadata.XML_LIMIT + 1)):
                with zipfile.ZipFile(doc, "w") as archive:
                    archive.writestr("docProps/core.xml", body)
                self.assertIn('"error"', metadata.inspect_file_metadata({"path": str(doc)}, None))

    def test_video_and_pdf_properties(self):
        import av
        from PIL import Image
        import wave
        from pypdf import PdfWriter
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "sample.mp4"
            with av.open(str(video), "w") as container:
                stream = container.add_stream("mpeg4", rate=24)
                stream.width, stream.height = 32, 24
                stream.pix_fmt = "yuv420p"
                for packet in stream.encode(av.VideoFrame.from_image(Image.new("RGB", (32, 24)))):
                    container.mux(packet)
                for packet in stream.encode():
                    container.mux(packet)
            result = metadata.inspect_file_metadata({"path": str(video)}, None)
            self.assertIn('"width": 32', result)
            self.assertIn('"codec": "mpeg4"', result)
            audio = Path(folder) / "sample.wav"
            with wave.open(str(audio), "wb") as stream:
                stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                stream.writeframes(b"\0\0" * 8000)
            result = metadata.inspect_file_metadata({"path": str(audio)}, None)
            self.assertIn('"duration_seconds": 1.0', result)
            self.assertIn("pcm_s16le", result)
            pdf = Path(folder) / "sample.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            writer.add_metadata({"/Author": "PDF Author"})
            with pdf.open("wb") as stream:
                writer.write(stream)
            self.assertIn("PDF Author", metadata.inspect_file_metadata({"path": str(pdf)}, None))

    def test_missing_remote_and_corrupt_files(self):
        for path in ("https://example.com/photo.jpg", "\\\\server\\share\\photo.jpg", ""):
            self.assertIn('"error"', metadata.inspect_file_metadata({"path": path}, None))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.jpg"
            path.write_text("not a picture")
            self.assertIn('"error"', metadata.inspect_file_metadata({"path": str(path)}, None))


if __name__ == "__main__":
    unittest.main()
