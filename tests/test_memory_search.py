"""Finding old conversations (app/memory_search.py, Memory.search). All conversations here are made up.

Measured on real questions with evals/memory_search.py (private files); these tests hold what that showed."""
import asyncio
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app import memory_search as ms
from app import tools
from app.memory import Memory

# What she saved about the owner
NOTES = [
    "The user keeps bees and wants the hive checked every Sunday.",
    "The user wants replies short, without exclamation marks.",
    "The user's boat is called Marigold and lies in Harbor Town.",
    "The user paints model trains and prefers enamel paint.",
    "The user wants the shop report as a table.",
    "Robin likes jazz while cooking.",
    "The user wants the kitchen lamp dimmed after ten.",
    "The user keeps the coding thread open all day.",
    "The user's name is Alex.",
    "The user is allergic to peanuts.",
    "The hive inspector comes on February 9.",
]

NOW = datetime(2026, 12, 24, 18, 0).timestamp()
DAY = 86400


def at(text):
    return datetime.fromisoformat(text).timestamp()


# (when, role, what), one conversation per block
TALK = [
    ("2026-10-05 09:00", "user", "Which kettle should I buy, the copper one or the steel one?"),
    ("2026-10-05 09:01", "assistant", "The steel one. It boils faster and costs 40 dollars less."),
    ("2026-10-05 09:02", "user", "Fine, I ended up getting the steel one."),
    ("2026-10-20 12:00", "user", "Find me a flight from Harbor Town to Lakeside on Friday."),
    ("2026-10-20 12:01", "assistant", "Let me check."),
    ("2026-10-20 12:02", "assistant", "The nonstop leaves Harbor Town at 5:15 PM for $310."),
    ("2026-11-03 20:00", "user", "Can you order a new bell for my bicycle?"),
    ("2026-11-03 20:05", "assistant", "The brass bell is on its way."),
    ("2026-11-12 08:00", "user", "What were the top sellers in my shop?"),
    ("2026-11-12 08:01", "assistant", "The top sellers were candles and mugs."),
    ("2026-12-02 15:00", "user", "Самовар <- what does this mean"),
    ("2026-12-02 15:01", "assistant", "It is a metal urn for boiling water for tea."),
    ("2026-12-03 21:00", "user", "Which song goes na na na hey hey goodbye?"),
    ("2026-12-03 21:01", "assistant", "That song is by Steam, from 1969."),
    ("2026-12-08 10:00", "user", "The tea_timer step failed again in brew_kettle.py, look at steep.py too."),
    ("2026-12-08 10:01", "assistant", "It waits for the water now."),
    ("2026-12-10 10:00", "user", "The doorbell should ring in the attic."),
    ("2026-12-10 10:01", "assistant", "Done, the microphone there is on too."),
    ("2026-12-22 08:00", "user", "What are the top sellers in my shop now?"),
    ("2026-12-22 08:01", "assistant", "The top sellers are scarves."),
]
FILLER = [("2026-11-%02d %02d:00" % (1 + n % 28, 10 + n % 9), "user" if n % 2 else "assistant",
           f"Send the job number {n} to the coding thread and tell me how the project goes.") for n in range(120)]


class WordsTest(unittest.TestCase):
    def test_a_word_meets_its_other_forms(self):
        for a, b in (("kettles", "kettle"), ("painted", "paint"), ("stories", "story"), ("stopped", "stopping"),
                     ("bought", "buying"), ("prices", "price")):
            self.assertEqual(ms.stem(a), ms.stem(b), (a, b))
        self.assertEqual(ms.fold("Самовар ÉTÉ"), "самовар ete")

    def test_letters_apart(self):
        self.assertEqual(ms.distance("ketlte", "kettle", 2), 1)       # two letters swapped
        self.assertEqual(ms.distance("candel", "candle", 2), 1)
        self.assertGreater(ms.distance("kettle", "candle", 1), 1)

    def test_a_misspelt_word_is_looked_for_as_the_usual_one(self):
        words = ms.Vocabulary()
        words.add("samarkand", 9)
        words.add("samaritan", 4)
        self.assertEqual(list(words.forms("samarkadn")), ["samarkand"])
        words.add("samarkadn", 1)          # misspelt the same way once before
        self.assertIn("samarkand", words.forms("samarkadn"))
        self.assertEqual(words.forms("violin"), {})

    def test_time_words(self):
        def span(text):
            rest, found, order = ms.when(text, NOW)
            return rest.split(), found and tuple(datetime.fromtimestamp(t).strftime("%m-%d") for t in found), order
        self.assertEqual(span("song December 3"), (["song"], ("12-03", "12-04"), None))
        self.assertEqual(span("top sellers in November"), (["top", "sellers"], ("11-01", "12-01"), None))
        self.assertEqual(span("kettle last week"), (["kettle"], ("12-14", "12-21"), None))
        self.assertEqual(span("kettle yesterday")[1], ("12-23", "12-24"))
        self.assertEqual(span("the first time we spoke of tea")[2], "first")
        self.assertEqual(span("you may march on"), (["you", "may", "march", "on"], None, None))
        self.assertEqual(span("February 31")[1], None)                # no such day: no error
        ms.when("999999999 months ago", NOW)                          # nor here
        year = datetime.fromtimestamp(ms.when("january", datetime(2027, 2, 1).timestamp())[1][0]).year
        self.assertEqual(year, 2027)
        self.assertEqual(datetime.fromtimestamp(ms.when("in december", datetime(2027, 2, 1).timestamp())[1][0]).year, 2026)

    def test_a_number_or_a_name_is_not_taken_for_a_date(self):
        for text in ("it returns 0 may be a bug", "port 0 dec", "hex dec oct converter", "version 12 may break the build",
                     "what did June want to see", "what did April say about the trip"):
            rest, span, _ = ms.when(text, NOW)
            self.assertEqual((rest.split(), span), (text.split(), None))

    def test_a_month_with_its_year_and_since(self):
        for text in ("kettle October 2025", "kettle in October 2025"):
            rest, span, _ = ms.when(text, NOW)
            self.assertEqual((rest.split(), datetime.fromtimestamp(span[0]).strftime("%Y-%m")), (["kettle"], "2025-10"))
        self.assertGreater(ms.when("kettle since May", NOW)[1][1], NOW)

    def test_long_lines_in_another_alphabet_are_quick(self):
        words = ms.Vocabulary()
        words.add("самовар", 5)
        rows = [(n, NOW + n, "user", "Самовар " + "чайник " * 2800) for n in range(1, 301)]
        words.lines = 300
        started = time.perf_counter()
        self.assertTrue(ms.rank(ms.Question("самовар", words, NOW), rows, lambda ids: rows))
        self.assertLess(time.perf_counter() - started, 1.2)

    def test_an_excerpt_shows_the_part_that_matched(self):
        text = "a " * 600 + "the kettle" + " b" * 600
        self.assertIn("kettle", ms.excerpt(text, text.index("kettle"), 200))
        self.assertEqual(ms.excerpt("short", 3), "short")


class Asked(unittest.TestCase):
    """The same questions with PostgreSQL and, in DownTest, from RAM only."""
    down = False

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.memory = m = Memory(Path(cls.temp.name))
        end = time.monotonic() + 10
        while not (m.db.ready and m.db.up()):
            if time.monotonic() > end:
                if m.db.url:
                    raise AssertionError(m.db.status())
                raise unittest.SkipTest("no throwaway PostgreSQL (SPHERE_TEST_PG_URL)")
            time.sleep(0.02)
        for ts, role, content in sorted(TALK + FILLER, key=lambda r: r[0]):
            cls.say(role, content, at(ts))
        for text in NOTES:
            m.add_fact(text)
        assert m.db.flush()

    @classmethod
    def tearDownClass(cls):
        cls.memory.db.state = "up"
        cls.memory.close()
        cls.temp.cleanup()

    @classmethod
    def say(cls, role, content, ts):
        m = cls.memory
        with m.lock:
            ident = m.db.next_id("max_msg")
            m.mem["rows"].append((ident, json.dumps({"role": role, "content": content}), ts, role, content))
            if role != "tool":
                m.mem["recent"].append((ident, ts, role, content))
            m.db.submit("msg", ident, ts, role, content, "{}")
        return ident

    def find(self, query, limit=8):
        """What the search gives when the owner has just asked it."""
        self.say("user", query, NOW)
        self.memory.db.flush()
        self.memory.db.state = "down" if self.down else "up"
        try:
            return self.memory.search(query, limit, in_turn=True, now=NOW)
        finally:
            self.memory.db.state = "up"
            self.unsay(self.memory.mem["max_msg"])

    @classmethod
    def unsay(cls, ident):
        """Take the question back, so that the next one does not find it."""
        m = cls.memory
        with m.lock:
            for name in ("rows", "recent"):
                kept = [r for r in m.mem[name] if r[0] != ident]
                m.mem[name].clear()
                m.mem[name].extend(kept)
        m.db.flush()
        with m.db.connection() as conn:
            conn.execute("DELETE FROM messages WHERE id = %s", (ident,))

    def first(self, query):
        hits = self.find(query)
        self.assertTrue(hits, query)
        return hits[0]["content"] + " / " + ((hits[0]["reply"] or {}).get("content") or "")

    def test_the_right_conversation_comes_first(self):
        self.assertIn("$310", self.first("what was that flight out of Harbor Town?"))
        self.assertIn("steel", self.first("kettle bought"))
        self.assertIn("attic", self.first("mic microphone ring doorbell"))

    def test_misspelt(self):
        self.assertIn("$310", self.first("flgiht to Laekside"))

    def test_names_with_an_underscore_or_a_dot(self):
        for query in ("tea_timer", "tea_timer failed", "brew_kettle.py", "steep.py"):
            self.assertIn("tea_timer", self.first(query), query)

    def test_a_question_nobody_answered_is_not_an_old_conversation(self):
        self.addCleanup(self.unsay, self.say("user", "Where is Zanzibar?", NOW - 9000))
        self.assertEqual(self.find("Where is Zanzibar?"), [])

    def test_a_turn_nobody_typed_searches_everything(self):
        """A reminder that is due: the owner's newest message is hours old and no part of it."""
        self.memory.db.state = "down" if self.down else "up"
        try:
            hits = self.memory.search("top sellers scarves", in_turn=True, now=NOW + 5 * 3600)
        finally:
            self.memory.db.state = "up"
        self.assertIn("scarves", hits[0]["content"] + hits[0]["reply"]["content"])

    def test_the_word_table_stays_locked_while_it_is_read(self):
        """Another search adds words to it, and Python refuses to walk a table that grows."""
        free, build = [], ms.Question

        def watched(*args):
            other = threading.Thread(target=lambda: free.append(self.memory._vocabulary_lock.acquire(blocking=False)))
            other.start()
            other.join()
            return build(*args)
        with patch.object(ms, "Question", watched):
            self.memory.search("kettle")
        self.assertEqual(free, [False])

    def notes(self, query):
        self.memory.db.state = "down" if self.down else "up"
        try:
            return [f["text"] for f in self.memory.search_facts(query)]
        finally:
            self.memory.db.state = "up"

    def test_the_note_that_answers_comes_first(self):
        for query, word in (("boat name", "Marigold"), ("which paint for my trains", "enamel"), ("bee hives", "bees"),
                            ("exclamation marks in replies", "short"), ("what music does Robin like", "jazz"),
                            ("shop report table format", "table"), ("painting", "enamel"), ("enamle", "enamel")):
            self.assertIn(word, (self.notes(query) or [""])[0], query)

    def test_a_note_with_a_rare_word_of_the_question_is_never_dropped(self):
        for query in ("peanuts food restrictions diet", "snack ideas party guests without peanuts please",
                      "peantus food restrictions diet", "peanut butter sandwich lunch"):
            self.assertIn("The user is allergic to peanuts.", self.notes(query), query)
        # after the notes that hold more of the question, and only a few of them
        found = self.notes("shop report table peanuts")
        self.assertEqual(found[0], "The user wants the shop report as a table.")
        self.assertIn("The user is allergic to peanuts.", found[1:])
        self.assertEqual(len(self.notes("peanuts marigold jazz enamel exclamation hive dimmed")), ms.RARE_NOTES)

    def test_the_price_of_that_is_a_note_too_many(self):
        self.assertEqual(self.notes("kitchen floor tiles delivery"), ["The user wants the kitchen lamp dimmed after ten."])

    def test_a_note_that_shares_one_usual_word_stays_out(self):
        for query in ("coding course window cleaning price", "does the user own a violin",
                      "zeppelin", "what does the user want", "and the", "December 3", ""):
            self.assertEqual(self.notes(query), [], query)

    def test_a_question_of_small_words_or_a_date_still_finds_its_note(self):
        for query in ("name", "user's name", "what is my name"):
            self.assertEqual(self.notes(query), ["The user's name is Alex."], query)
        self.assertEqual(self.notes("what does the user like"), ["Robin likes jazz while cooking."])
        self.assertEqual(self.notes("February 9"), ["The hive inspector comes on February 9."])

    def test_notes_leave_the_word_table_alone(self):
        self.memory.search("kettle")
        before = {w: (e[0], e[1]) for w, e in self.memory._vocabulary.words.items()}
        self.notes("Marigold boat")
        self.assertEqual({w: (e[0], e[1]) for w, e in self.memory._vocabulary.words.items()}, before)

    def test_other_alphabets_in_any_case(self):
        self.assertIn("urn", self.first("самовар"))

    def test_the_time_named_decides_between_two_talks(self):
        self.assertIn("candles", self.first("top sellers November"))
        self.assertIn("scarves", self.first("top sellers this week"))
        self.assertIn("candles", self.first("the first time I asked for top sellers"))

    def test_only_a_time(self):
        said = " ".join(h["content"] for h in self.find("what did we talk about on December 3"))
        self.assertIn("goodbye", said)

    def test_nothing_when_it_was_never_talked_about(self):
        for query in ("violin lessons", "tax return", "cabin booked in Oslo", "zeppelin", "and the", ""):
            self.assertEqual(self.find(query), [], query)

    def test_the_question_itself_is_not_a_result(self):
        self.assertEqual(self.find("Where is Zanzibar?"), [])
        self.assertIn("scarves", self.memory.search("top sellers scarves")[0]["content"])   # outside a turn the last line counts

    def test_a_slash_gives_another_name(self):
        self.assertEqual(self.find("bike tandem bell"), [])
        self.assertIn("on its way", self.first("bike/tandem/bicycle bell"))

    def test_one_result_per_conversation(self):
        days = [int(h["ts"] // DAY) for h in self.find("Harbor Town flight")]
        self.assertEqual(len(days), len(set(days)))

    def test_a_long_pasted_message_is_quick(self):
        text = " ".join(f"word{n} thing{n}" for n in range(20000))
        started = time.perf_counter()
        self.find(text)
        self.assertLess(time.perf_counter() - started, 3)

    def test_odd_text_does_not_break_the_query(self):
        for query in ("it's \\ 'quoted' & | ! <-> :*", "a" * 5000, "%s %d kettle", "\x00", "/// | |", "日本語"):
            self.find(query)


class DownTest(Asked):
    down = True


class ToolTest(unittest.TestCase):
    say, unsay = Asked.say, Asked.unsay

    @classmethod
    def setUpClass(cls):
        Asked.setUpClass()
        cls.memory = Asked.memory

    @classmethod
    def tearDownClass(cls):
        Asked.tearDownClass()

    def test_the_tool_shows_the_line_and_its_answer(self):
        self.addCleanup(self.unsay, self.say("user", "what was the flight from Harbor Town again?", time.time()))
        text = asyncio.run(tools.run_tool("search_memory", {"query": "flight Harbor Town"}, self.memory, {}))
        self.assertIn("] user: Find me a flight", text)
        self.assertIn("\n  assistant: The nonstop leaves", text)
        self.assertNotIn("again?", text)
        self.assertIn("Nothing found", asyncio.run(tools.run_tool("search_memory", {"query": "zeppelin"}, self.memory, {})))

    def test_the_tool_shows_only_notes_about_the_question(self):
        text = asyncio.run(tools.run_tool("search_memory", {"query": "boat Marigold"}, self.memory, {}))
        self.assertIn("The user's boat is called Marigold", text)
        self.assertEqual(text.count("Memory #"), 1)
        text = asyncio.run(tools.run_tool("search_memory", {"query": "coding violin lesson budget"}, self.memory, {}))
        self.assertIn("Nothing found", text)


if __name__ == "__main__":
    unittest.main()
