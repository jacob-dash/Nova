"""Nova's anime list tools: adding and removing through NewsMap's anime routes
(NewsMap is the only AniList client on this PC). A local server stands in for
NewsMap, answering in its shapes, so nothing here touches the real account."""
import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app import newsmap



def show(media_id, english, romaji, entry=None, synonyms=()):
    return {"id": media_id, "title": {"english": english, "romaji": romaji, "native": None},
            "synonyms": list(synonyms), "format": "TV", "seasonYear": 2025, "episodes": 13,
            "status": "FINISHED", "mediaListEntry": entry}


def card(m):
    """A show as NewsMap's shapeMedia gives it."""
    return {"id": m["id"], "title": m["title"]["english"] or m["title"]["romaji"], "romaji": m["title"]["romaji"] or "",
            "native": "", "synonyms": m["synonyms"], "format": m["format"], "episodes": m["episodes"],
            "mediaStatus": m["status"], "season": f"Fall {m['seasonYear']}", "next": None, "adult": False}


class FakeNewsMap(BaseHTTPRequestHandler):
    catalogue = {}
    seen = []
    fail = None         # (status code, body) to answer everything with
    connected = True

    def log_message(self, *args):
        pass

    def _reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        cls = FakeNewsMap
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        cls.seen.append({"method": self.command, "path": url.path, "query": query, "body": body,
                         "host": self.headers.get("Host"), "auth": self.headers.get("Authorization")})
        if not self.headers.get("Host", "").startswith("localhost:"):
            return self._reply(401, {"error": "login required"})
        if cls.fail:
            return self._reply(*cls.fail)
        if url.path == "/api/anime/list":
            if not cls.connected:
                return self._reply(200, {"lists": [], "connected": False})
            entries = [dict(card(m), entryId=m["mediaListEntry"]["id"], status=m["mediaListEntry"]["status"],
                            progress=m["mediaListEntry"]["progress"], score=m["mediaListEntry"]["score"], updatedAt=1)
                       for m in cls.catalogue.values() if m["mediaListEntry"]]
            return self._reply(200, {"lists": [{"name": "All", "status": None, "entries": entries}], "connected": True})
        if url.path == "/api/anime/search":
            words = query["q"].lower().split()
            hits = [card(m) for m in cls.catalogue.values()
                    if any(w in f"{m['title']['english']} {m['title']['romaji']}".lower() for w in words)]
            return self._reply(200, {"results": hits[: int(query.get("n") or 12)]})
        if url.path.startswith("/api/anime/media/"):
            media = cls.catalogue.get(int(url.path.rsplit("/", 1)[1]))
            return self._reply(200, card(media)) if media else self._reply(404, {"error": "Not found"})
        if url.path == "/api/anime/entry" and self.command == "POST":
            if not cls.connected:
                return self._reply(401, {"error": "AniList is not connected"})
            media = cls.catalogue[body["mediaId"]]
            old = media["mediaListEntry"] or {"id": 9000 + media["id"], "progress": 0, "score": 0}
            media["mediaListEntry"] = dict(old, status=body["status"])
            return self._reply(200, {k: media["mediaListEntry"][k] for k in ("id", "status", "progress")})
        if url.path.startswith("/api/anime/entry/") and self.command == "DELETE":
            for media in cls.catalogue.values():
                if (media["mediaListEntry"] or {}).get("id") == int(url.path.rsplit("/", 1)[1]):
                    media["mediaListEntry"] = None
                    return self._reply(200, {"deleted": True})
            return self._reply(404, {"error": "Not Found."})
        self._reply(404, {"error": "Not found"})

    do_GET = do_POST = do_DELETE = _handle


class AnimeListTest(unittest.TestCase):
    def setUp(self):
        FakeNewsMap.seen, FakeNewsMap.fail, FakeNewsMap.connected = [], None, True
        FakeNewsMap.catalogue = {m["id"]: m for m in (
            show(179966, "Secrets of the Silent Witch", "Silent Witch: Chinmoku no Majo no Kakushigoto"),
            show(2, "Witch Watch", "Witch Watch"),
            show(3, "Frieren: Beyond Journey's End", "Sousou no Frieren",
                 entry={"id": 77, "status": "COMPLETED", "progress": 28, "score": 9}),
            show(4, "Frieren: Beyond Journey's End Season 2", "Sousou no Frieren 2nd Season"),
        )}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeNewsMap)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        (folder / ".env").write_text(f"PORT={self.server.server_address[1]}\n", encoding="utf-8")
        self.cfg = {"newsmap_dir": str(folder)}
        newsmap._lists = None

    def tearDown(self):
        newsmap._lists = None
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def add(self, **kwargs):
        return asyncio.run(newsmap.anime_add(self.cfg, **kwargs))

    def remove(self, **kwargs):
        return asyncio.run(newsmap.anime_remove(self.cfg, **kwargs))

    def writes(self):
        return [r for r in FakeNewsMap.seen if r["method"] != "GET"]

    def status_of(self, media_id):
        return (FakeNewsMap.catalogue[media_id]["mediaListEntry"] or {}).get("status")

    def test_an_exact_title_is_added_and_the_matched_entry_named(self):
        text = self.add(title="Secrets of the Silent Witch", status="planning")
        self.assertIn("Added Secrets of the Silent Witch (AniList id 179966)", text)
        self.assertIn("under Planning", text)
        self.assertIn("Silent Witch: Chinmoku no Majo no Kakushigoto", text)
        self.assertEqual(self.status_of(179966), "PLANNING")
        self.assertEqual(self.writes()[0]["body"], {"mediaId": 179966, "status": "PLANNING"})

    def test_the_romaji_title_matches_too_and_planning_is_the_default(self):
        self.assertIn("under Planning", self.add(title="silent witch chinmoku no majo no kakushigoto"))
        self.assertEqual(self.status_of(179966), "PLANNING")

    def test_an_ambiguous_title_lists_candidates_and_saves_nothing(self):
        text = self.add(title="witch", status="watching")
        self.assertIn("nothing was saved yet", text)
        self.assertIn("AniList id 179966", text)
        self.assertIn("AniList id 2;", text)
        self.assertEqual(self.writes(), [])
        self.assertIn("Added Witch Watch (AniList id 2)", self.add(media_id=2, status="watching"))
        self.assertEqual(self.status_of(2), "CURRENT")
        self.assertIsNone(self.status_of(179966))

    def test_a_show_already_on_the_list_is_only_moved_by_id(self):
        text = self.add(title="Frieren: Beyond Journey's End", status="planning")
        self.assertIn("already on the list (Completed, episode 28 of 13, scored 9/10)", text)
        self.assertIn("media_id 3", text)
        self.assertEqual(self.writes(), [])
        self.assertIn("from Completed to Rewatching", self.add(media_id=3, status="rewatching"))
        self.assertEqual(self.status_of(3), "REPEATING")
        self.assertIn("already under Rewatching", self.add(media_id=3, status="rewatching"))
        self.assertEqual(len(self.writes()), 1)

    def test_no_match_unknown_id_and_bad_status_save_nothing(self):
        self.assertIn("no anime matching 'zzzz'", self.add(title="zzzz"))
        self.assertIn("no anime with id 555", self.add(media_id=555))
        self.assertIn("Unknown status 'someday'", self.add(title="Witch Watch", status="someday"))
        self.assertIn("not an AniList id", self.add(media_id="abc"))
        self.assertIn("Nothing to add", self.add())
        self.assertEqual(self.writes(), [])

    def test_removing_by_title_only_shows_the_entry(self):
        text = self.remove(title="frieren")
        self.assertIn("nothing was removed yet", text)
        self.assertIn("Frieren: Beyond Journey's End (AniList id 3; Completed, episode 28 of 13, scored 9/10)", text)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.status_of(3), "COMPLETED")

    def test_removing_by_id_deletes_that_entry(self):
        text = self.remove(media_id=3)
        self.assertIn("Removed Frieren: Beyond Journey's End (AniList id 3)", text)
        self.assertEqual(self.writes()[0]["path"], "/api/anime/entry/77")
        self.assertIsNone(self.status_of(3))
        self.assertIn("Nothing on the anime list matches 'frieren'", self.remove(title="frieren"))

    def test_removing_what_is_not_there_says_so(self):
        self.assertIn("is not on the anime list", self.remove(media_id=2))
        self.assertIn("no anime with id 555", self.remove(media_id=555))
        self.assertIn("Nothing on the anime list matches 'witch'", self.remove(title="witch"))
        self.assertIn("Nothing to remove", self.remove())
        self.assertEqual(self.writes(), [])

    def test_a_change_shows_up_in_the_next_read_of_the_list(self):
        self.assertIn("matches 'silent'", asyncio.run(newsmap.anime_list(self.cfg, query="silent")))
        self.add(title="Secrets of the Silent Witch")
        self.assertIn("Secrets of the Silent Witch (planning", asyncio.run(newsmap.anime_list(self.cfg, query="silent")))

    def test_no_connected_account_saves_nothing(self):
        FakeNewsMap.connected = False
        with self.assertRaisesRegex(RuntimeError, "No AniList account is connected"):
            self.add(title="Witch Watch")
        with self.assertRaisesRegex(RuntimeError, "No AniList account is connected"):
            self.remove(title="frieren")
        self.assertEqual(self.writes(), [])

    def test_errors_from_newsmap_are_reported(self):
        FakeNewsMap.fail = (400, {"error": "Invalid token"})
        with self.assertRaisesRegex(RuntimeError, "did not accept NewsMap's sign-in"):
            self.add(title="Witch Watch")
        FakeNewsMap.fail = (502, {"error": "Internal Server Error"})
        with self.assertRaisesRegex(RuntimeError, "AniList refused the request: Internal Server Error"):
            self.remove(media_id=3)
        FakeNewsMap.fail = (429, {"error": "AniList rate limit"})
        with self.assertRaisesRegex(RuntimeError, "rate limiting"):
            self.add(title="Witch Watch")
        FakeNewsMap.fail = None
        self.server.shutdown()
        self.server.server_close()
        with self.assertRaisesRegex(RuntimeError, "NewsMap is not running"):
            self.add(title="Witch Watch")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeNewsMap)   # a running one, for tearDown
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.assertEqual(self.status_of(3), "COMPLETED")

    def test_discord_commands_read_title_status_and_id(self):
        from discord import lookup
        self.assertEqual(lookup.anime_words(["Secrets", "of", "the", "Silent", "Witch"]), ("Secrets of the Silent Witch", None, ""))
        self.assertEqual(lookup.anime_words(["Frieren", "as", "watching"]), ("Frieren", None, "watching"))
        self.assertEqual(lookup.anime_words(["#179966", "completed"]), ("", 179966, "completed"))
        self.assertEqual(lookup.anime_words(["id:2"]), ("", 2, ""))
        self.assertEqual(lookup.anime_words(["86"]), ("86", None, ""))          # a title, not an id
        self.assertEqual(lookup.anime_words(["dropped"]), ("dropped", None, ""))  # nothing left for a title
        lookup.toolkit.ctx.cfg = self.cfg
        text = asyncio.run(lookup.animeadd(["witch", "watching"]))
        self.assertIn("Pick one with `!animeadd #ID watching`", text)
        self.assertNotIn("media_id", text)
        self.assertIn("Added Witch Watch (AniList id 2) to the anime list under Watching", asyncio.run(lookup.animeadd(["#2", "watching"])))
        text = asyncio.run(lookup.animedel(["frieren"]))
        self.assertIn("remove it with `!animedel #ID`", text)
        self.assertEqual(self.status_of(3), "COMPLETED")
        self.assertIn("Removed Frieren: Beyond Journey's End (AniList id 3)", asyncio.run(lookup.animedel(["#3"])))
        self.assertIn("To move it to Paused, use `!animeadd #2 paused`",
                      asyncio.run(lookup.animeadd(["Witch", "Watch", "paused"])))
        self.assertTrue(asyncio.run(lookup.animeadd([])).startswith("Use it like"))
        self.assertTrue(asyncio.run(lookup.animedel([])).startswith("Use `!animedel TITLE`"))

    def test_nova_asks_newsmap_as_this_pc_and_never_holds_a_token(self):
        self.add(title="witch")
        self.add(title="Secrets of the Silent Witch")
        self.remove(media_id=179966)
        for request in FakeNewsMap.seen:
            self.assertTrue(request["host"].startswith("localhost:"))
            self.assertIsNone(request["auth"])
        self.assertFalse(hasattr(newsmap, "_account"))
        self.assertFalse(hasattr(newsmap, "ANILIST"))


if __name__ == "__main__":
    unittest.main()
