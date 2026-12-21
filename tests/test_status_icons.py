"""Every public site on status.spherein.space has its own icon (web/status/icons/<service id>).

A row member without one shows a blank square. Cover public sites, infrastructure and
the CI canary; dynamically enrolled PCs use a shared computer icon.
"""
import unittest
from unittest.mock import patch

from app import statuspage

PUBLIC_SITES = ("homepage", "auth", "api", "newsmap", "doujinvault", "nova", "captcha", "flights",
                "west", "anime", "manga", "music", "zenith", "orbi", "partychat", "donut", "recon",
                "relays", "vpn", "crm", "translate", "jobs", "mcp", "mapart", "decepticon", "gitea",
                "logger", "cluster", "postgres", "valkey", "tunnel", "hostlink", "registry", "anubis")


class StatusIcons(unittest.TestCase):
    def test_every_public_site_has_an_icon(self):
        missing = [ident for ident in PUBLIC_SITES if ident not in statuspage.ICONS]
        self.assertEqual(missing, [])

    def test_pc_rows_use_the_shared_icon(self):
        with patch.object(statuspage.pcs, "board") as board:
            board.return_value.public = True
            result = statuspage.clean({"apps": [{"id": "pc-example", "name": "Example", "status": "up"}]})
        self.assertEqual(result["apps"][0]["icon"], "status/pc.svg")
        self.assertIn("/status/pc.svg", statuspage.PAGES)


if __name__ == "__main__":
    unittest.main()
