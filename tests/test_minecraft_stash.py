"""The stash plugin against a stand-in for a ZenithProxy instance's stash API."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from plugins import minecraft_stash as st

# positions nobody would type by chance, so a leak is easy to see
CENTER, CHEST = [48213, 71, -39457], [48219, 71, -39460]


def item(slot, id_, count=1, **extra):
    return {"slot": slot, "id": id_, "count": count, **extra}


def kit_box(slot, shuffle=False):
    contents = [item(0, "netherite_sword", ench=[["sharpness", 5]]), item(1, "totem_of_undying"), item(2, "golden_apple", 64)]
    if shuffle:
        contents = [{**c, "slot": 26 - c["slot"]} for c in reversed(contents)]
    return {"slot": slot, "id": "red_shulker_box", "count": 1, "name": "PvP Kit", "contents": contents}


def snapshot():
    return {
        "name": "gringe", "account": "StashBot", "enabled": True, "world": "2b2t.org/overworld",
        "center": CENTER, "radius": 32, "chest": CHEST,
        "chest_room": {"used": 11, "total": 54, "seen": 0},
        "teller": {"state": "fetching", "order": 7, "left": 1, "target": [48230, 71, -39470]},
        "containers": [
            {"x": 48230, "y": 71, "z": -39470, "kind": "chest", "slots": [
                kit_box(0), kit_box(1, shuffle=True),
                {"slot": 2, "id": "white_shulker_box", "count": 1, "contents": [item(i, "totem_of_undying") for i in range(5)]},
                {"slot": 3, "id": "black_shulker_box", "count": 1, "name": "Gaps", "contents": [item(0, "enchanted_golden_apple", 64)]},
                item(4, "dirt", 64),
            ]},
        ],
        "orders": [{"id": 7, "unit": "shulkers", "query": {"by": "slot", "x": 48230, "y": 71, "z": -39470, "slot": 3},
                    "count": 1, "via": "panel", "by": "jacob", "state": "fetching", "delivered": 0,
                    "note": "fetching from 48230 71 -39470"}],
        "ledger": [{"id": 6, "query": {"by": "words", "words": ["totem"]}, "count": 2, "via": "command", "by": "console",
                    "state": "done", "delivered": 2, "note": "put 2 shulker boxes in the withdrawal chest"}],
    }


class Instance:
    """Answers like an instance's management API; remembers the POSTs."""

    def __init__(self, token="tok", stash=True, can_return=True, answer=None):
        self.token, self.stash, self.can_return = token, stash, can_return
        self.answer = answer or {"ok": True, "id": 8}
        self.posts = []

    def __call__(self, request):
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401)
        path = request.url.path
        if not self.stash or (path.endswith("/return") and not self.can_return):
            return httpx.Response(404)
        if request.method == "GET" and path == "/api/v1/stash":
            return httpx.Response(200, json=snapshot())
        self.posts.append((path, json.loads(request.content or b"{}")))
        return httpx.Response(200, json=self.answer)


class MinecraftStash(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "instances.json"
        self.ctx = SimpleNamespace(cfg={"zenith_instances": str(self.file)})
        self.routes = {}
        self.seen_hosts = []
        real = httpx.AsyncClient

        def client(**kw):
            def handle(request):
                self.seen_hosts.append(request.url.host)
                port = request.url.port
                if port not in self.routes:
                    raise httpx.ConnectError("refused")
                return self.routes[port](request)
            return real(transport=httpx.MockTransport(handle), **kw)
        patcher = mock.patch.object(st.httpx, "AsyncClient", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def instances(self, *items):
        self.file.write_text(json.dumps(list(items)))

    def one(self, **kw):
        inst = Instance(**kw)
        self.routes[28001] = inst
        self.instances({"id": "a1", "name": "stashy", "kind": "managed", "port": 28001, "token": "tok"})
        return inst

    def assertNoPosition(self, text):
        for n in ("48213", "39457", "48219", "39460", "48230", "39470"):
            self.assertNotIn(n, text)

    async def test_overview_hides_positions(self):
        self.one()
        self.routes[28002] = Instance(stash=False)
        self.instances({"id": "a1", "name": "stashy", "port": 28001, "token": "tok"},
                       {"id": "b2", "name": "nostash", "port": 28002, "token": "tok"},
                       {"id": "c3", "name": "down", "port": 28003, "token": "tok"})
        text = await st.minecraft_stash({}, self.ctx)
        self.assertIn("gringe (stashy): open", text)
        self.assertIn("bot fetching on order #7", text)
        self.assertIn("4 shulker boxes in 1 containers, 1 kits; 1 order open", text)
        self.assertIn("withdrawal chest 11/54 slots used (43 free", text)
        self.assertIn("one particular box", text)
        self.assertIn("(position hidden)", text)
        self.assertIn("down: not reachable", text)
        self.assertNotIn("nostash", text)
        self.assertNoPosition(text)

    async def test_stock_and_kits(self):
        self.one()
        stock = await st.minecraft_stash({"view": "stock", "item": "totem_of_undying"}, self.ctx)
        self.assertIn("3 shulker boxes hold totem of undying, 7 of it inside them.", stock)
        words = await st.minecraft_stash({"view": "stock", "item": "golden apple"}, self.ctx)
        # words: golden apple and enchanted golden apple both count, as in Zenith
        self.assertIn("3 shulker boxes hold golden apple, 192 of it", words)
        self.assertIn("no shulker box holds trident", await st.minecraft_stash({"view": "stock", "item": "trident"}, self.ctx))
        kits = await st.minecraft_stash({"view": "kits"}, self.ctx)
        self.assertIn("1 kits (boxes with copies), 2 one-of-a-kind boxes.", kits)
        self.assertRegex(kits, r"kit-[0-9a-f]{8} x2: PvP Kit")
        for text in (stock, words, kits):
            self.assertNoPosition(text)

    async def test_withdraw_kit_by_code(self):
        inst = self.one()
        kits = await st.minecraft_stash({"view": "kits"}, self.ctx)
        code = re.search(r"kit-[0-9a-f]{8}", kits).group()
        text = await st.minecraft_stash_order({"action": "withdraw", "kit": code, "count": 2}, self.ctx)
        self.assertIn("order #8 placed, 2 boxes of kit PvP Kit", text)
        self.assertNoPosition(text)
        self.assertEqual(inst.posts, [("/api/v1/stash/withdraw", {"item": "like:@48230,71,-39470:0", "count": 2, "by": "nova"})])
        self.assertIn("has 2 of kit", await st.minecraft_stash_order({"action": "withdraw", "kit": code, "count": 3}, self.ctx))
        self.assertIn("no kit kit-00000000", await st.minecraft_stash_order({"action": "withdraw", "kit": "kit-00000000"}, self.ctx))

    async def test_withdraw_by_item_and_limits(self):
        inst = self.one()
        self.assertIn("order #8 placed", await st.minecraft_stash_order({"action": "withdraw", "item": "totem", "count": 1000}, self.ctx))
        self.assertEqual(inst.posts[-1][1], {"item": "totem", "count": 1000, "by": "nova"})
        for bad in (0, 1001, "3", True):
            self.assertIn("1 to 1000", await st.minecraft_stash_order({"action": "withdraw", "item": "totem", "count": bad}, self.ctx))
        for bad in ("@1,2,3:4", "like:@1,2,3:4"):
            self.assertIn("kit code", await st.minecraft_stash_order({"action": "withdraw", "item": bad}, self.ctx))
        self.assertEqual(len(inst.posts), 1)

    async def test_refusal_hides_positions(self):
        self.one(answer={"ok": False, "error": "that box at 48230 71 -39470 is already ordered"})
        text = await st.minecraft_stash_order({"action": "withdraw", "item": "totem"}, self.ctx)
        self.assertIn("refused: that box at (position hidden) is already ordered", text)

    async def test_cancel_return_and_old_build(self):
        inst = self.one(can_return=False)
        self.assertIn("order #7 cancelled", await st.minecraft_stash_order({"action": "cancel", "order": 7}, self.ctx))
        self.assertEqual(inst.posts[-1], ("/api/v1/stash/cancel", {"id": 7, "by": "nova"}))
        self.assertIn("needs the order's number", await st.minecraft_stash_order({"action": "cancel"}, self.ctx))
        self.assertIn("cannot return the withdrawal chest yet", await st.minecraft_stash_order({"action": "return"}, self.ctx))
        inst.can_return = True
        self.assertIn("emptying the withdrawal chest", await st.minecraft_stash_order({"action": "return"}, self.ctx))

    async def test_orders_and_ledger(self):
        self.one()
        orders = await st.minecraft_stash({"view": "orders"}, self.ctx)
        self.assertIn("#7 1 box of one particular box: fetching", orders)
        self.assertNoPosition(orders)
        ledger = await st.minecraft_stash({"view": "ledger"}, self.ctx)
        self.assertIn("#6 2 boxes of totem: done, 2/2 in the chest", ledger)

    async def test_choosing_a_stash(self):
        self.routes[28001] = Instance()
        self.routes[28002] = Instance()
        self.instances({"id": "a1", "name": "one", "port": 28001, "token": "tok"},
                       {"id": "b2", "name": "two", "port": 28002, "token": "tok"})
        self.assertIn("several stashes", await st.minecraft_stash({"view": "kits"}, self.ctx))
        # both stashes are called gringe: the name alone does not say which
        self.assertIn("Several stashes are called gringe", await st.minecraft_stash_order({"action": "return", "stash": "gringe"}, self.ctx))
        self.assertIn("emptying", await st.minecraft_stash_order({"action": "return", "stash": "two"}, self.ctx))
        self.assertEqual(self.routes[28001].posts, [])
        self.assertIn("No stash called three", await st.minecraft_stash({"view": "kits", "stash": "three"}, self.ctx))

    async def test_token_stays_on_this_computer(self):
        self.instances({"id": "r1", "name": "far", "kind": "remote", "url": "http://example.com:28001", "token": "secret"},
                       {"id": "r2", "name": "tls", "kind": "remote", "url": "https://127.0.0.1:28001", "token": "secret"})
        self.routes[28001] = Instance(token="secret")
        self.assertIn("No Zenith instance with a stash", await st.minecraft_stash({}, self.ctx))
        self.assertEqual(self.seen_hosts, [])

    async def test_missing_instance_list(self):
        self.assertIn("could not be read", await st.minecraft_stash({}, self.ctx))


if __name__ == "__main__":
    unittest.main()
