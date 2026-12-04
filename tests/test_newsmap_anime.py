"""Nova's anime list tools: adding and removing through AniList with the
sign-in NewsMap holds. A local server stands in for AniList, so nothing here
touches the real account."""
import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import newsmap

TOKEN = "test-token-not-real"


def show(media_id, english, romaji, entry=None, synonyms=()):
    return {"id": media_id, "title": {"english": english, "romaji": romaji, "native": None},
            "synonyms": list(synonyms), "format": "TV", "seasonYear": 2025, "episodes": 13,
            "status": "FINISHED", "mediaListEntry": entry}


class FakeAniList(BaseHTTPRequestHandler):
    catalogue = {}
    seen = []
    fail = None     # (status code, body) to answer everything with

    def log_message(self, *args):
        pass

    def _reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        cls = FakeAniList
        asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        query, variables = asked["query"], asked["variables"]
        cls.seen.append({"auth": self.headers.get("Authorization"), "query": query, "variables": variables})
        if cls.fail:
            return self._reply(*cls.fail)
        if "SaveMediaListEntry" in query:
            media = cls.catalogue[variables["mediaId"]]
            old = media["mediaListEntry"] or {"id": 9000 + media["id"], "progress": 0, "score": 0}
            media["mediaListEntry"] = dict(old, status=variables["status"])
            return self._reply(200, {"data": {"SaveMediaListEntry": media["mediaListEntry"]}})
        if "DeleteMediaListEntry" in query:
            for media in cls.catalogue.values():
                if (media["mediaListEntry"] or {}).get("id") == variables["id"]:
                    media["mediaListEntry"] = None
                    return self._reply(200, {"data": {"DeleteMediaListEntry": {"deleted": True}}})
            return self._reply(404, {"errors": [{"message": "Not Found.", "status": 404}], "data": None})
        if "MediaListCollection" in query:
            entries = [dict(m["mediaListEntry"], updatedAt=1, media=m) for m in cls.catalogue.values() if m["mediaListEntry"]]
            return self._reply(200, {"data": {"MediaListCollection": {"lists": [{"name": "All", "entries": entries}]}}})
        if "Page(" in query:
            words = variables["search"].lower().split()
            hits = [m for m in cls.catalogue.values()
                    if any(w in f"{m['title']['english']} {m['title']['romaji']}".lower() for w in words)]
            return self._reply(200, {"data": {"Page": {"media": hits}}})
        media = cls.catalogue.get(variables["id"])
        if not media:
            return self._reply(404, {"errors": [{"message": "Not Found.", "status": 404}], "data": None})
        self._reply(200, {"data": {"Media": media}})


class AnimeListTest(unittest.TestCase):
    def setUp(self):
        FakeAniList.seen, FakeAniList.fail = [], None
        FakeAniList.catalogue = {m["id"]: m for m in (
            show(179966, "Secrets of the Silent Witch", "Silent Witch: Chinmoku no Majo no Kakushigoto"),
            show(2, "Witch Watch", "Witch Watch"),
            show(3, "Frieren: Beyond Journey's End", "Sousou no Frieren",
                 entry={"id": 77, "status": "COMPLETED", "progress": 28, "score": 9}),
            show(4, "Frieren: Beyond Journey's End Season 2", "Sousou no Frieren 2nd Season"),
        )}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAniList)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        (folder / "data").mkdir()
        self.token_file = folder / "data" / "anilist.json"
        self.token_file.write_text(json.dumps({"accessToken": TOKEN, "user": {"id": 1}}), encoding="utf-8")
        self.cfg = {"newsmap_dir": str(folder)}
        self.real_address, newsmap.ANILIST = newsmap.ANILIST, f"http://127.0.0.1:{self.server.server_address[1]}"
        newsmap._lists = None

    def tearDown(self):
        newsmap.ANILIST, newsmap._lists = self.real_address, None
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def add(self, **kwargs):
        return asyncio.run(newsmap.anime_add(self.cfg, **kwargs))

    def remove(self, **kwargs):
        return asyncio.run(newsmap.anime_remove(self.cfg, **kwargs))

    def writes(self):
        return [r for r in FakeAniList.seen if "mutation" in r["query"]]

    def status_of(self, media_id):
        return (FakeAniList.catalogue[media_id]["mediaListEntry"] or {}).get("status")

    def test_an_exact_title_is_added_and_the_matched_entry_named(self):
        text = self.add(title="Secrets of the Silent Witch", status="planning")
        self.assertIn("Added Secrets of the Silent Witch (AniList id 179966)", text)
        self.assertIn("under Planning", text)
        self.assertIn("Silent Witch: Chinmoku no Majo no Kakushigoto", text)
        self.assertEqual(self.status_of(179966), "PLANNING")
        self.assertEqual(self.writes()[0]["variables"], {"mediaId": 179966, "status": "PLANNING"})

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
        self.assertEqual(self.writes()[0]["variables"], {"id": 77})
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

    def test_no_account_and_an_expired_one_send_nothing(self):
        self.token_file.write_text(json.dumps({"accessToken": TOKEN, "user": {"id": 1},
                                               "expiresAt": "2020-01-01T00:00:00Z"}), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "has expired"):
            self.add(title="Witch Watch")
        self.token_file.unlink()
        with self.assertRaisesRegex(RuntimeError, "No AniList account is connected"):
            self.remove(title="frieren")
        self.assertEqual(FakeAniList.seen, [])

    def test_a_refused_token_and_a_failing_api_are_reported(self):
        FakeAniList.fail = (400, {"errors": [{"message": "Invalid token", "status": 400}], "data": None})
        with self.assertRaisesRegex(RuntimeError, "did not accept NewsMap's sign-in"):
            self.add(title="Witch Watch")
        FakeAniList.fail = (500, {"errors": [{"message": "Internal Server Error", "status": 500}]})
        with self.assertRaisesRegex(RuntimeError, "AniList refused the request: Internal Server Error"):
            self.remove(media_id=3)
        FakeAniList.fail = (429, {"errors": [{"message": "Too Many Requests.", "status": 429}]})
        with self.assertRaisesRegex(RuntimeError, "rate limiting"):
            self.add(title="Witch Watch")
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

    def test_the_token_goes_in_the_header_and_never_in_a_result(self):
        texts = [self.add(title="witch"), self.add(title="Secrets of the Silent Witch"), self.remove(title="silent"),
                 self.remove(media_id=179966)]
        for request in FakeAniList.seen:
            self.assertEqual(request["auth"], f"Bearer {TOKEN}")
            self.assertNotIn(TOKEN, json.dumps([request["query"], request["variables"]]))
        self.assertNotIn(TOKEN, "\n".join(texts))


if __name__ == "__main__":
    unittest.main()
