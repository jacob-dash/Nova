"""Finding old conversations: how the words of a question are matched, weighed and ranked.

Memory.search and Memory.search_facts (the notes she saved; app/memory.py) and the older lines shown with a message
(app/recall.py) use this. No model and no change to the database: PostgreSQL's full-text index gives the candidate
lines, and this module decides.

 - Every word ever said, with the number of lines it is in, is held as a small table (Vocabulary; about 1 MB for
   8,000 words), read from the index once and then only added to. A word of the question is looked up there: the same
   word, its other forms ("kettles", "kettle"), longer words that start with it or hold it, and, when it was never
   said, the words one or two letters away ("ketlte"). Matching happens here and not in SQL because the database's
   C locale does not know that a Russian or accented capital is the same letter.
 - Rare words count for more than common ones, a word nobody ever said counts most of all. So a question about
   something never talked about gets no results, not the lines that share its small words.
 - A line is judged with the lines around it: the owner names a thing once and the next lines say "it".
 - One result per conversation, with the line that answers or asks it.
 - Words for a time ("last week", "in May", "on June 3") favour that time and are not searched for.

evals/memory_search.py measures all this on real questions (private files)."""
import math
import re
import time
import unicodedata
from datetime import datetime, timedelta

MAX_TEXT = 4000          # letters of a question read
MAX_WORDS = 12           # words of it looked for
CANDIDATES = 400         # lines read from the index for one search
ANCHORS = 60             # of those, the best ones are judged with the lines around them
NEAR_IDS = 8             # how far around a line its conversation is read (ids; tool results count too)
NEAR_SECONDS = 900
NEAR_WEIGHT = 0.6        # a word found in a neighbouring line, against one in the line itself
AGAIN = 0.15             # what the same words in the lines around it add
SAME_TALK = 1800         # results this close in time are one conversation
MIN_COVER = 0.5          # the share of the question (by weight) a result must hold
NOTE_COVER = 0.5         # the same for a saved note
RARE_LINES = 10          # a word in no more lines and notes than this is specific: a note that has it is not dropped
RARE = 0.01              # or in no more than this share of them, once there are many
RARE_NOTES = 2           # but only so many notes are added for that alone
COMMON = 0.08            # a word in more lines than this only helps to rank, it finds nothing by itself
VARIANTS = 40            # forms of one word looked for at most

STOP = frozenset("""
a about again ago all also am an and any anything are around as ask asked asking at back be because been before being but by
came can chat conversation conversations could did discuss discussed do does doing done earlier else end ended ever find for found from
get give go going got had happen happened has have having he her here hers hey hi him his how i if in into is it its just know last let like
long look looked looking lot made make many may me mention mentioned might mine more much my name need nova now of off
okay old on once one or our out please previous previously really recall remember remind right said same say saying search see
send sent she should show so some something still such talk talked talking tell than thank thanks that the their them then there
these they thing things think this those time to told too up us use used very want wanted was way we well were what whatever when where
whether which while who whom whose why will with within without would yeah yes you your yours
don doesn didn isn wasn aren weren won wouldn couldn shouldn ve ll re im ive
""".split())
# Of these, the ones a saved note can be about ("what is my name"), for a question that has no other word.
SMALL = frozenset("name like long made need call chat look send right old".split())
# Past forms that share too few letters with the word itself for stem() to bring them together.
IRREGULAR = {past: word for word, pasts in {
    "buy": "bought", "sell": "sold", "pay": "paid", "send": "sent", "build": "built", "break": "broke broken", "write": "wrote written",
    "choose": "chose chosen", "pick": "picked", "win": "won", "lose": "lost", "drive": "drove driven", "fly": "flew flown",
    "eat": "ate eaten", "drink": "drank drunk", "sing": "sang sung", "speak": "spoke spoken", "steal": "stole stolen", "teach": "taught",
    "catch": "caught", "bring": "brought", "keep": "kept", "sleep": "slept", "meet": "met", "leave": "left", "feel": "felt",
    "hold": "held", "hide": "hid hidden", "shoot": "shot", "spend": "spent", "wear": "wore worn", "begin": "began begun",
    "grow": "grew grown", "throw": "threw thrown", "freeze": "froze frozen", "wake": "woke woken", "die": "died dying dead death"}.items()
    for past in pasts.split()}
MONTHS = {name: n for n, names in enumerate((
    "january jan", "february feb", "march mar", "april apr", "may", "june jun", "july jul", "august aug",
    "september sept sep", "october oct", "november nov", "december dec"), 1) for name in names.split()}
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_COUNT = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "couple of": 2, "a couple of": 2,
          "few": 3, "a few": 3}
_ACCENTS = re.compile(r"[\u0300-\u036f]")
_JAMO = re.compile(r"[\u1100-\u11ff\u3099\u309a]")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def fold(text) -> str:
    """Lower case without accents, in any alphabet."""
    text = str(text).casefold()
    if text.isascii():
        return text
    if not unicodedata.is_normalized("NFKD", text):
        text = _ACCENTS.sub("", unicodedata.normalize("NFKD", text))
    return unicodedata.normalize("NFC", text) if _JAMO.search(text) else text      # Korean and Japanese letters whole again


def tokens(text) -> set:
    """The words of a folded text much as PostgreSQL's parser cuts them: tea_timer is two, brew.py is one."""
    return set(re.findall(r"[^\W_]+", text)) | set(re.findall(r"\w+(?:\.\w+)+", text))


def stem(word) -> str:
    """An English word without its ending, roughly: enough that "kettles", "painted" and "painting" meet."""
    word = IRREGULAR.get(word, word)
    if len(word) < 4 or not word.isascii() or not word.isalpha():
        return word
    for ending, instead in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith("ss"):
            word = word[:-len(ending)] + instead
            if ending in ("ing", "ed") and len(word) > 3 and word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]
            break
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def distance(a, b, most) -> int:
    """Letters to change, add, drop or swap to turn a into b; most + 1 as soon as it is more than most."""
    if abs(len(a) - len(b)) > most:
        return most + 1
    before, row = None, list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (x != y))
            if older and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
        if min(row) > most:
            return most + 1
    return row[-1]


# ------------------------------------------------------------------ time words ----
def _day(when):
    return when.replace(hour=0, minute=0, second=0, microsecond=0)


def _month(year, month):
    start = datetime(year, month, 1)
    return start, (start + timedelta(days=32)).replace(day=1)


def when(text, now=None):
    """(the text without its time words, (from, to) or None, "first", "last" or None)."""
    now = datetime.fromtimestamp(time.time() if now is None else now)
    today, day = _day(now), timedelta(days=1)
    span, low = None, str(text)

    def take(pattern):
        nonlocal low
        found = re.search(pattern, low, re.I)
        if found:
            low = low[:found.start()] + " " + low[found.end():]
        return found

    def past(name, number=None, year=None):
        month = MONTHS[name.lower()]
        year = int(year) if year else now.year if (month, int(number or 1)) <= (now.month, now.day) else now.year - 1
        return _month(year, month) if number is None else datetime(year, month, int(number))

    try:
        if found := take(r"\b(20\d\d)-(\d\d?)-(\d\d?)\b"):
            start = datetime(*map(int, found.groups()))
            span = start, start + day
        elif found := take(rf"\b(?:on |since |the )*({_MONTH})\.? (?:the )?(\d\d?)(?:st|nd|rd|th)?\b(?!:)(?:,? (20\d\d)\b)?"):
            start = past(*found.groups())
            span = start, start + day
        elif found := take(rf"\b(?:on |the )*(\d\d?)(?:st|nd|rd|th)? (?:of )?({_MONTH})\b(?:,? (20\d\d)\b)?") if not re.search(
                r"\b\d\d? (may|march|mar)\b", low, re.I) else None:       # "version 12 may break"
            start = past(found[2], found[1], found[3])
            span = start, start + day
        elif found := take(r"\b(\d+|an?|one|two|three|four|five|six|(?:a )?few|(?:a )?couple(?: of)?) (day|week|month)s? ago\b"):
            word = re.sub(r"couple$", "couple of", found[1].lower())
            count = int(word) if word.isdigit() else _COUNT[word]
            unit = {"day": 1, "week": 7, "month": 30}[found[2].lower()]
            middle = today - day * min(count * unit, 20000)
            span = middle - day * (unit // 2), middle + day * (unit // 2 + 1)
        elif take(r"\bday before yesterday\b"):
            span = today - 2 * day, today - day
        elif take(r"\b(yesterday|last night)\b"):
            span = today - day, today + timedelta(hours=6)
        elif take(r"\b(today|this morning|tonight)\b"):
            span = today, today + day
        elif take(r"\bthis week\b"):
            span = today - 6 * day, today + day
        elif take(r"\blast week\b"):
            monday = today - day * today.weekday()
            span = monday - 7 * day, monday
        elif take(r"\bthis month\b"):
            span = _month(now.year, now.month)
        elif take(r"\blast month\b"):
            span = _month(*((now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)))
        elif found := take(rf"\bsince ({_MONTH})\b(?: (20\d\d)\b)?"):
            span = past(found[1], None, found[2])[0], today + day
        # Alone, only the names that are nothing else: April and June are people, "may" and "dec" are words.
        elif found := take(rf"\b(?:back )?(?:in|during|early|late|mid|last) ({_MONTH})\b(?: (20\d\d)\b)?") or take(
                r"\b(january|february|july|august|september|october|november|december)\b(?: (20\d\d)\b)?"):
            span = past(found[1], None, found[2])
    except (ValueError, OverflowError):      # "February 31": no such day, so not a date
        span, low = None, str(text)
    order = None
    if take(r"\b(first time|for the first time|originally|the first)\b"):
        order = "first"
    elif take(r"\b(last time|most recent(ly)?|latest|the last|recently)\b"):
        order = "last"
    return low, span and (span[0].timestamp(), span[1].timestamp()), order


# ------------------------------------------------------------------ words ----
class Vocabulary:
    """Every word said so far and in how many lines: folded word -> [lines, forms as the index holds them]."""

    def __init__(self):
        self.words, self.lines, self.upto = {}, 0, 0

    def add(self, word, lines=1):
        key = fold(word)
        entry = self.words.get(key)
        if entry is None:
            self.words[key] = [lines, (word,)]
        else:
            entry[0] += lines
            if word not in entry[1]:
                entry[1] += (word,)

    def add_line(self, content):
        self.lines += 1
        for word in tokens(fold(content)):
            self.add(word)

    def with_lines(self, texts):
        """A copy that has these lines too; this one stays as it is."""
        more = Vocabulary()
        more.words, more.lines, more.upto = dict(self.words), self.lines, self.upto
        for text in texts:
            more.lines += 1
            for word in tokens(fold(text)):
                lines, forms = more.words.get(word, (0, ()))
                more.words[word] = [lines + 1, forms or (word,)]      # a new entry: the old one is shared
        return more

    def forms(self, word) -> dict:
        """The said words that a word of the question may mean: folded word -> how good a match (0 to 1)."""
        root, found, odd = stem(word), {}, word in IRREGULAR or word in IRREGULAR.values()
        cjk = bool(_CJK.search(word))
        for said in self.words:
            if said == word:
                found[said] = 1.0
            elif cjk:
                if word in said:
                    found[said] = 0.9
            elif len(word) >= 3 and (odd or said[:2] == word[:2]) and stem(said) == root:
                found[said] = 0.95
            elif len(word) >= 4 and said.startswith(word):
                found[said] = 0.85
            elif len(word) >= 5 and word in said:
                found[said] = 0.75
        lines = sum(self.words[said][0] for said in found)
        if lines <= 2 and len(word) >= 4 and not cjk and not word.isdigit():
            most = 1 if len(word) < 8 else 2
            near = {}
            for said in self.words:
                if len(said) >= 4 and said[0] == word[0] and said not in found and abs(len(said) - len(word)) <= most:
                    far = distance(word, said, most)
                    # Said once or twice already, perhaps misspelt then too: only a far more usual word is meant.
                    if far <= most and self.words[said][0] >= 5 * lines:
                        near[said] = far
            if near:
                best = min(near.values())
                found.update({said: 0.8 if far == 1 else 0.65 for said, far in near.items() if far == best})
        if len(found) > VARIANTS:
            keep = sorted(found, key=lambda s: (found[s], self.words[s][0]), reverse=True)[:VARIANTS]
            found = {s: found[s] for s in keep}
        return found


class Term:
    """One word of the question: the forms it is looked for in, and what finding it is worth."""

    def __init__(self, word, vocabulary):
        self.word = word
        self.forms = vocabulary.forms(word)
        self.lines = min(vocabulary.lines, sum(vocabulary.words[f][0] for f in self.forms))
        total = max(vocabulary.lines, 1)
        self.worth = math.log(1 + (total - self.lines + 0.5) / (self.lines + 0.5))
        self.rare = self.lines <= max(RARE_LINES, RARE * total)
        self.common = self.lines > max(COMMON * total, 20)
        self.index_forms = [raw for f in self.forms for raw in vocabulary.words[f][1]]
        groups = {}
        for form, good in self.forms.items():
            groups.setdefault(good, []).append(form)
        self.patterns = [(good, re.compile(r"(?<![^\W_])(?:" + "|".join(map(re.escape, sorted(forms, key=len, reverse=True)))
                                           + r")(?![^\W_])")) for good, forms in sorted(groups.items(), reverse=True)]

    def match(self, folded) -> float:
        for good, pattern in self.patterns:
            if pattern.search(folded):
                return good
        return 0.0

    def place(self, folded) -> int:
        """Where it first stands in a text that match() found it in."""
        return min((m.start() for _, pattern in self.patterns if (m := pattern.search(folded))), default=0)


def _same(a, b):
    a, b = sorted((a, b), key=len)
    return len(a) >= 3 and (b.startswith(a) or b.endswith(a))


class Question:
    """What a search looks for."""

    def __init__(self, text, vocabulary, now=None, asked="", small=False):
        """asked: the owner's own message, for its time words when the search text has none.
        small: look for the words of SMALL and of a date too."""
        rest, self.span, self.order = (text[:MAX_TEXT], None, None) if small else when(text[:MAX_TEXT], now)
        if asked and not self.span and not self.order:
            _, self.span, self.order = when(asked[:MAX_TEXT], now)
        words = []
        for run in re.findall(r"\w+(?:\.\w+)*", fold(rest)):
            parts = re.findall(r"[^\W_]+", run)
            if run in vocabulary.words or len(parts) < 2:
                words.append(run.strip("_"))
            else:                             # tea_timer, brew.py: the parts, without a "py" nobody ever said alone
                words += [w for w in parts if len(w) > 2 or w in vocabulary.words] or parts
        words = [w for w in dict.fromkeys(words) if len(w) >= 2 or _CJK.search(w)]
        useful = [w for w in words if w not in STOP or small and w in SMALL]
        if len(useful) > MAX_WORDS:           # a long message: its rarest words (looking one up takes about 2 ms)
            rarest = sorted(useful, key=lambda w: vocabulary.words.get(w, (0,))[0])[:MAX_WORDS]
            useful = [w for w in useful if w in rarest]
        self.terms = [Term(w, vocabulary) for w in useful]
        # "mic microphone bell doorbell" names two things, not four: words that are part of one another count once.
        self.groups = []
        # And "bike/bicycle" is one thing under two names.
        names = [set(re.findall(r"\w+", run)) for run in re.findall(r"\w+(?:[/|]\w+)+", fold(rest))]
        for n, term in enumerate(self.terms):
            group = next((g for g in self.groups if any(
                _same(term.word, self.terms[k].word) or any({term.word, self.terms[k].word} <= run for run in names)
                for k in g)), None)
            group.append(n) if group else self.groups.append([n])
        self.total = self.weigh([0.0] * len(self.terms))[1]

    def weigh(self, found):
        """(what these matches of the terms are worth, what the whole question is worth)."""
        got = whole = 0.0
        for group in self.groups:
            known = [k for k in group if self.terms[k].forms] or group
            full = max(self.terms[k].worth for k in known)
            whole += full
            got += full * max(found[k] for k in group)
        return got, whole

    def finders(self):
        """The terms whose lines are read: those that are not too common, else all of them."""
        known = [t for t in self.terms if t.forms]
        return [t for t in known if not t.common] or known

    def expression(self) -> str:
        """The finders as a tsquery."""
        forms = dict.fromkeys(raw for t in self.finders() for raw in t.index_forms)
        return " | ".join("'" + f.replace("\\", "\\\\").replace("'", "''") + "'" for f in forms)


# ------------------------------------------------------------------ ranking ----
def usable(role, content) -> bool:
    return role in ("user", "assistant") and bool(content.strip())


def rank(question, rows, around, limit=8, min_cover=MIN_COVER):
    """The best conversations for a question, best first.

    rows: candidate lines (id, ts, role, content). around(ids): the lines near those ids, the same shape.
    Each result is {"id", "ts", "role", "content", "at": where in it the first word found stands, "score", "cover",
    "reply": the line that goes with it or None}."""
    terms = question.terms
    if not terms:
        return []
    seen, folded = {}, {}

    def matches(row):
        if row[0] not in seen:
            folded[row[0]] = text = fold(row[3][:20000])
            seen[row[0]] = [t.match(text) for t in terms]
        return seen[row[0]]

    def favour(ts):
        if not question.span:
            return 1.0
        start, end = question.span
        if start <= ts < end:
            return 1.6
        return 1.0 if start - 2 * 86400 <= ts < end + 2 * 86400 else 0.75

    def own(row):
        # Long lines hold many words by chance.
        return question.weigh(matches(row))[0] / (1 + len(row[3]) / 6000) * favour(row[1])

    rows = sorted((r for r in rows if usable(r[2], r[3])), key=lambda r: (own(r), r[0]), reverse=True)[:ANCHORS]
    if not rows:
        return []
    lines = sorted({r[0]: r for r in list(around([r[0] for r in rows])) + rows if usable(r[2], r[3])}.values())
    place = {r[0]: n for n, r in enumerate(lines)}
    scored = []
    for row in rows:
        near, n = [], place[row[0]]
        for step in (-1, 1):
            k = n + step
            while 0 <= k < len(lines) and abs(lines[k][0] - row[0]) <= NEAR_IDS and abs(lines[k][1] - row[1]) <= NEAR_SECONDS:
                near.append(lines[k])
                k += step
        mine = matches(row)
        both = [max([m] + [NEAR_WEIGHT * matches(o)[i] for o in near]) for i, m in enumerate(mine)]
        full = [max([m] + [matches(o)[i] for o in near]) for i, m in enumerate(mine)]
        cover = question.weigh(full)[0] / question.total
        if cover < min_cover:
            continue
        # A talk about a thing says it more than once, a passing mention does not.
        again = min(1.0, sum(question.weigh(matches(o))[0] for o in near) / question.total / 2)
        score = question.weigh(both)[0] / question.total * (1 + AGAIN * again) / (1 + len(row[3]) / 6000) * favour(row[1])
        scored.append((score, cover, row, near))
    if not scored:
        return []
    # Between equals the newer one, or the older one when the first time was asked for.
    newest, oldest = max(s[2][1] for s in scored), min(s[2][1] for s in scored)
    pull = {"first": -0.25, "last": 0.25}.get(question.order, 0.04)
    ordered = sorted(scored, key=lambda s: s[0] * (1 + pull * (s[2][1] - oldest) / ((newest - oldest) or 1)), reverse=True)
    out = []
    for score, cover, row, near in ordered:
        if any(abs(o["ts"] - row[1]) <= SAME_TALK and abs(o["id"] - row[0]) <= 4 * NEAR_IDS for o in out):
            continue
        out.append({"id": row[0], "ts": row[1], "role": row[2], "content": row[3], "score": score, "cover": cover,
                    "at": min((t.place(folded[row[0]]) for t, m in zip(terms, matches(row)) if m), default=0),
                    "reply": _partner(row, near)})
        if len(out) >= limit:
            break
    return out


def rank_notes(question, notes, limit=8, min_cover=NOTE_COVER):
    """The saved notes ({"id", "ts", "text", ...}) that a question is about, best first; between equals the newer one.

    A note has no lines around it that could hold the rest of the question, and words she adds herself ("browser
    preference") were often never said and would outweigh the one that counts. So half of the words will do too.
    And a note that shares only a rare word ("peanuts") comes after those: one too many is better than one missed."""
    if not question.terms or not question.total:
        return []
    scored, rare = [], []
    for note in notes:
        text = fold(note["text"])
        found = [t.match(text) for t in question.terms]
        weight = question.weigh(found)[0] / question.total
        words = sum(any(found[k] for k in group) for group in question.groups) / len(question.groups)
        if max(weight, words) >= min_cover:
            scored.append((weight + words, note["ts"], note["id"], note))
        elif any(m and t.rare for m, t in zip(found, question.terms)):
            rare.append((weight + words, note["ts"], note["id"], note))

    def best(some):
        return [s[-1] for s in sorted(some, key=lambda s: s[:3], reverse=True)]
    return (best(scored) + best(rare)[:RARE_NOTES])[:limit]


def answered(hits, asked):
    """Without the lines that only ask the same as now and got no answer (a turn that was stopped, then repeated)."""
    mine = re.findall(r"\w+", fold(asked))
    return [h for h in hits if h["reply"] or not mine or re.findall(r"\w+", fold(h["content"])) != mine]


def _partner(row, near):
    """What was answered to a line of the owner's, or what the owner said before a line of hers."""
    if row[2] == "user":
        after = sorted(o for o in near if o[0] > row[0])
        turn = []
        for o in after:
            if o[2] == "user":
                break
            turn.append(o)
        other = turn[-1] if turn else None        # her last words of the turn; the first are "Let me check."
    else:
        before = sorted(o for o in near if o[0] < row[0] and o[2] == "user")
        other = before[-1] if before else None
    return other and {"id": other[0], "ts": other[1], "role": other[2], "content": other[3]}


def in_time(question, rows, limit=8):
    """For a question that only names a time ("what did we do on June 3"): what the owner said then,
    spread over that time."""
    start, end = question.span
    said = sorted(r for r in rows if start <= r[1] < end and r[2] == "user" and len(r[3]) >= 15)
    if len(said) > limit:
        said = [said[round(i * (len(said) - 1) / max(limit - 1, 1))] for i in range(limit)]
    return [{"id": r[0], "ts": r[1], "role": r[2], "content": r[3], "at": 0, "score": 1.0, "cover": 1.0,
             "reply": None} for r in dict.fromkeys(said)]


def excerpt(content, at=0, size=400) -> str:
    """A long line cut to the part around a place in it."""
    start = max(0, at - size // 3) if len(content) > size else 0
    start = min(start, max(0, len(content) - size))
    return ("..." if start else "") + content[start:start + size] + ("..." if start + size < len(content) else "")
