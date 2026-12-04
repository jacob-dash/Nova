"""Offline checks for !wallet (app/lookups/wallet.py)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.lookups import wallet

BC1 = "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"
GENESIS = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
ETH = "0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045"
BTC_INFO = {"address": BC1, "chain_stats": {"funded_txo_count": 2, "funded_txo_sum": 150000000, "spent_txo_count": 1,
                                            "spent_txo_sum": 50000000, "tx_count": 2},
            "mempool_stats": {"funded_txo_count": 0, "funded_txo_sum": 0, "spent_txo_count": 0, "spent_txo_sum": 0,
                              "tx_count": 0}}
BTC_TXS = [{"txid": "a" * 64, "status": {"confirmed": True, "block_time": 1795554512}},
           {"txid": "b" * 64, "status": {"confirmed": True, "block_time": 1700000000}}]
ETH_INFO = {"coin_balance": "5801590280000000000", "ens_domain_name": "vitalik.eth", "is_contract": False,
            "name": None, "public_tags": [], "hash": ETH}
ETH_COUNTERS = {"transactions_count": "78449", "token_transfers_count": "404299"}
ETH_TXS = {"items": [
    {"hash": "0x" + "c" * 64, "timestamp": "2026-11-29T20:11:35.000000Z", "value": "500000000000000",
     "status": "ok", "from": {"hash": "0x7e2dE15693687bB6303A38cAB9d52eDb5871951f"}, "to": {"hash": ETH},
     "raw_input": "0x48656c6c6f"},
    {"hash": "0x" + "d" * 64, "timestamp": "2026-11-28T10:00:00.000000Z", "value": "0", "status": "error",
     "from": {"hash": ETH.lower()}}]}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class WalletTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(wallet, "get_json", AsyncMock()) as called:
            for text in ("", "hello", GENESIS[:-1] + "b", BC1[:-1] + "p", "0x123", f"{BC1} {ETH}",
                         "bc1QAR0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"):
                self.assertIn("!wallet", asyncio.run(wallet.report(text)), text)
            called.assert_not_called()

    def test_checksums(self):
        self.assertTrue(wallet.base58check_ok(GENESIS))
        self.assertTrue(wallet.base58check_ok("3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLy"))
        self.assertFalse(wallet.base58check_ok("3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLz"))
        self.assertTrue(wallet.bech32_ok(BC1))
        self.assertTrue(wallet.bech32_ok("bc1p5d7rjq7g6rdk2yhzks9smlaqtedr4dekq08ge8ztwac72sfr9rusxg3297"))
        self.assertEqual(wallet.normalize("bitcoin:" + BC1.upper()), ("btc", BC1))

    def test_bitcoin(self):
        with patch.object(wallet, "get_json", AsyncMock(side_effect=[BTC_INFO, BTC_TXS])) as called:
            text = asyncio.run(wallet.report(BC1))
        self.assertEqual(called.call_args_list[0].args[0], f"https://mempool.space/api/address/{BC1}")
        self.assertIn("Balance: 1 BTC", text)
        self.assertIn("Received: 1.5 BTC", text)
        self.assertIn("Sent: 0.5 BTC", text)
        self.assertIn("Transactions: 2", text)
        self.assertIn("First activity: 2023-11-14 22:13 UTC", text)
        self.assertIn("- aaaaaaaaaa...aaaaaa", text)
        self.assertIn(wallet.OWNER, text)
        self.assertIn("mempool.space", text.splitlines()[-1])
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_bitcoin_unused(self):
        empty = {"chain_stats": {}, "mempool_stats": {}}
        with patch.object(wallet, "get_json", AsyncMock(side_effect=[empty, []])):
            text = asyncio.run(wallet.report(GENESIS))
        self.assertIn("never been used", text)
        self.assertIn(wallet.OWNER, text)

    def test_ethereum(self):
        async def fake(url, **kwargs):
            return {"": ETH_INFO, "/counters": ETH_COUNTERS, "/transactions": ETH_TXS}[
                url.removeprefix(wallet.BLOCKSCOUT.format(ETH))]

        with patch.object(wallet, "get_json", fake):
            text = asyncio.run(wallet.report(ETH))
        self.assertIn("Balance: 5.80159028 ETH", text)
        self.assertIn("ENS: vitalik.eth", text)
        self.assertIn("Type: regular account", text)
        self.assertIn("Transactions: 78,449", text)
        self.assertIn("First activity: unknown", text)
        self.assertIn("2026-11-29 in 0.0005 ETH", text)
        self.assertIn("2026-11-28 out 0 ETH (failed)", text)
        self.assertNotIn("48656c", text)
        self.assertIn(wallet.OWNER, text)
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_ethereum_unknown(self):
        with patch.object(wallet, "get_json", AsyncMock(return_value={})):
            text = asyncio.run(wallet.report("0x" + "0" * 39 + "1"))
        self.assertIn("no activity", text)

    def test_service_failure_is_one_line(self):
        with patch.object(wallet, "get_json", AsyncMock(side_effect=TimeoutError())):
            self.assertEqual(asyncio.run(wallet.report(BC1)), "The wallet lookup timed out. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
