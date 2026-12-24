"""Scheduled jobs: something the owner asked her to do by herself, on a schedule.

A reminder says a sentence when it comes due. A scheduled job is a whole turn: at its time she is
given the job's prompt, works on it with her tools, and reports ("every weekday at 9 check the
status page and my open pull requests and tell me what needs me").

When (the "when" of a job):

    0 9 * * 1-5              five-field cron: minute hour day-of-month month day-of-week, local time
    every 30m | 2h | 1d      a fixed interval, at least ten minutes
    once 2026-12-24 18:00    one run

Running (server.py, schedule_loop): a due job waits for her to be free, then runs as a turn in her
own conversation, so she and the owner can talk about what it found afterwards. With the owner at
the PC and a page open she says the result aloud; otherwise it runs with no page and the result
goes to their Discord DM. "deliver": "discord" always sends the DM, "quiet" only keeps the result
(the Schedule tab shows the last ten).

Nobody is there to press Allow, so a job may use the tools that never ask, plus the ones named in
its own "tools" list, which the owner approved on a card when the job was made. A call flagged as
risky, or to any other tool, is refused and she says what she could not do. Outside text read during
a job (a web page, mail) holds back acting tools for the rest of that run, exactly as in a turn the
owner typed (app/taint.py).

A run that fails, or ends without a report, is always told by DM, whatever "deliver" says: once, then
once a day while it goes on failing, and again after it has worked in between.

Runs missed while she was off are not caught up, except a "once" job, which runs late; at start the
owner is told which daily or weekly ones were missed (plugins/schedules.py). A run is
claimed (its next time set) before its turn starts and its outcome recorded after, so a restart in
the middle of a run never starts it again: at start that run is recorded as interrupted and the
owner is told once (plugins/schedules.py).
Kept in PostgreSQL through DocStore (store "schedules").
"""
import re
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .db import DocStore

MAX_JOBS = 30
MIN_INTERVAL = 600
KEEP_RUNS = 10
FAILURE_AGAIN = 20 * 3600   # a job that keeps failing is told once, then once a day (tell_failure)
DELIVER = ("auto", "discord", "quiet")
# Never unattended: they act on whatever happens to be on screen, or change her own rules.
NEVER = {"schedule", "computer_click", "computer_type", "computer_key", "desktop_live", "skill_write", "approval_rules",
         "run_routine", "look_at_screen"}
_NAMES = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
          "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
          "oct": 10, "nov": 11, "dec": 12}
_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day of month", 1, 31), ("month", 1, 12), ("day of week", 0, 7))
_EVERY = re.compile(r"^every\s+(\d+)\s*(m|min|mins|minutes?|h|hrs?|hours?|d|days?)$", re.I)


def _field(text, label, low, high):
    values = set()
    for part in text.split(","):
        part, _, step = part.partition("/")
        step = int(step) if step else 1
        if step < 1:
            raise ValueError(f"cron {label}: a step must be 1 or more")
        if part in ("*", "?"):
            first, last = low, high
        else:
            first, _, last = part.partition("-")
            first = _NAMES.get(first.lower(), first)
            last = _NAMES.get(last.lower(), last) if last else (high if "/" in text and step > 1 else first)
            first, last = int(first), int(last)
        if not (low <= first <= high and low <= last <= high and first <= last):
            raise ValueError(f"cron {label}: '{part}' is outside {low}-{high}")
        values.update(range(first, last + 1, step))
    return values


def parse(when):
    """A job's "when" -> ("cron", (five sets, dom restricted, dow restricted)), ("every", seconds)
    or ("once", timestamp). Raises ValueError with what is wrong."""
    text = " ".join(str(when or "").split())
    match = _EVERY.match(text)
    if match:
        unit = match.group(2)[0].lower()
        seconds = int(match.group(1)) * {"m": 60, "h": 3600, "d": 86400}[unit]
        if seconds < MIN_INTERVAL:
            raise ValueError("A job runs at most every ten minutes")
        return "every", seconds
    if text.lower().startswith("once "):
        try:
            return "once", datetime.fromisoformat(text[5:].strip()).timestamp()
        except ValueError:
            raise ValueError("Write a single run as 'once YYYY-MM-DD HH:MM'") from None
    parts = text.split(" ")
    if len(parts) != 5:
        raise ValueError("Write when as five-field cron ('0 9 * * 1-5'), 'every 30m', 'every 2h' or "
                         "'once YYYY-MM-DD HH:MM'")
    try:
        sets = [_field(p, label, low, high) for p, (label, low, high) in zip(parts, _FIELDS)]
    except ValueError as error:
        if "cron" in str(error):
            raise
        raise ValueError(f"That is not a cron line: {text}") from None
    sets[4] = {v % 7 for v in sets[4]}   # 7 is Sunday too
    if len(sets[0]) > 6 and len(sets[1]) == 24:
        raise ValueError("A job runs at most every ten minutes")
    return "cron", (sets, parts[2] not in ("*", "?"), parts[4] not in ("*", "?"))


def next_run(when, after=None):
    """The next time a job is due after `after` (now), or None when it never is again."""
    kind, spec = parse(when)
    after = time.time() if after is None else after
    if kind == "every":
        return after + spec
    if kind == "once":
        return spec
    (minutes, hours, days, months, weekdays), by_day, by_weekday = spec
    at = datetime.fromtimestamp(after).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 5):   # days looked at; then hours and minutes within a day that fits
        dom, dow = at.day in days, (at.weekday() + 1) % 7 in weekdays
        day_ok = at.month in months and ((dom or dow) if by_day and by_weekday else (dom and dow))
        if day_ok:
            for hour in sorted(h for h in hours if h >= at.hour):
                for minute in sorted(m for m in minutes if hour > at.hour or m >= at.minute):
                    return at.replace(hour=hour, minute=minute).timestamp()
        at = (at + timedelta(days=1)).replace(hour=0, minute=0)
    return None


def describe(when):
    kind, spec = parse(when)
    if kind == "every":
        return f"every {spec // 3600} h" if spec % 3600 == 0 else f"every {spec // 60} min"
    if kind == "once":
        return "once, " + datetime.fromtimestamp(spec).strftime("%Y-%m-%d %H:%M")
    return f"cron {' '.join(str(when).split())}"


class Schedules:
    def __init__(self, data_dir):
        self.store = DocStore(Path(data_dir), "schedules")

    def stamp(self):
        return self.store.stamp()

    def list(self):
        return sorted((body for _, body in self.store.all()), key=lambda j: (j["state"] != "on", j.get("next") or 0))

    def get(self, key):
        key = str(key or "").strip()
        job = self.store.get(key)
        if job is None:   # by title, as she will usually name it
            found = [j for j in self.list() if j["title"].casefold() == key.casefold()]
            job = found[0] if len(found) == 1 else None
        if job is None:
            raise ValueError(f"No scheduled job '{key}'")
        return job

    def put(self, job):
        job["updated"] = time.time()
        self.store.put(job["id"], job, job["updated"])
        return job

    def add(self, title, prompt, when, tools=(), deliver="auto", known_tools=None):
        title, prompt = " ".join(str(title or "").split())[:80], str(prompt or "").strip()
        if not title or not prompt:
            raise ValueError("A job needs a title and a prompt saying what to do")
        if len(prompt) > 4000:
            raise ValueError("Keep the job's prompt under 4,000 characters")
        if deliver not in DELIVER:
            raise ValueError(f"deliver is one of: {', '.join(DELIVER)}")
        tools = sorted({str(t).strip() for t in tools if str(t).strip()})
        bad = [t for t in tools if t in NEVER or (known_tools is not None and t not in known_tools)]
        if bad:
            raise ValueError(f"These cannot be used by a job running by itself: {', '.join(bad)}")
        due = next_run(when)
        if due is None or (parse(when)[0] == "once" and due <= time.time()):
            raise ValueError("That time never comes (or has passed)")
        if len([j for j in self.list() if j["state"] != "done"]) >= MAX_JOBS:
            raise ValueError(f"There are already {MAX_JOBS} scheduled jobs; cancel one first")
        if any(j["title"].casefold() == title.casefold() and j["state"] != "done" for j in self.list()):
            raise ValueError(f"There is already a job called '{title}'")
        return self.put(dict(id=uuid.uuid4().hex[:10], title=title, prompt=prompt, when=" ".join(str(when).split()),
                             tools=tools, deliver=deliver, state="on", next=due, created=time.time(),
                             runs=0, last=None, history=[]))

    def set_state(self, key, state):
        job = self.get(key)
        if state == "on":
            due = next_run(job["when"])
            if due is None or (parse(job["when"])[0] == "once" and due <= time.time()):
                raise ValueError("That job's time has passed")
            job.update(state="on", next=due)
        else:
            job.update(state=state, next=None)
        return self.put(job)

    def delete(self, key):
        return self.store.delete(self.get(key)["id"])

    def run_now(self, key):
        job = self.get(key)
        job.update(next=time.time() - 1, run_once_more=job["state"] != "on")
        return self.put(job)

    def due(self, now=None):
        now = time.time() if now is None else now
        return [j for j in self.list() if j.get("next") and j["next"] <= now and not j.get("running")
                and (j["state"] == "on" or j.get("run_once_more"))]

    def skip_missed(self, now=None, grace=120):
        """At start: a repeating job whose time passed while she was off waits for its next time.
        Returns the jobs that missed a run, with "missed" set to when it was due (not stored)."""
        now, missed = time.time() if now is None else now, []
        for job in self.list():
            if job["state"] == "on" and job.get("next") and job["next"] < now - grace and parse(job["when"])[0] != "once":
                was, job["next"] = job["next"], next_run(job["when"], now)
                self.put(job)
                missed.append(dict(job, missed=was))
        return missed

    def tell_failure(self, key, now=None):
        """Whether to tell the owner that this job's run just failed: the first time, then once a day while
        it goes on failing. finished(reported=True) starts over."""
        job, now = self.store.get(key), time.time() if now is None else now
        if job is None:
            return True
        if now - (job.get("failure_told") or 0) < FAILURE_AGAIN:
            return False
        job["failure_told"] = now
        self.put(job)
        return True

    def claim(self, key, now=None):
        """Mark a due job as running and set its next time before the turn starts, so a restart in
        the middle of a run does not run it (and send its report) a second time. None when the job
        is gone or already claimed. finished() records the outcome; release() undoes a claim whose
        turn never started."""
        job = self.store.get(key)
        if job is None or job.get("running"):
            return None
        now = time.time() if now is None else now
        job["running"] = dict(at=now, was=job.get("next"), once_more=bool(job.pop("run_once_more", False)))
        if job["state"] == "on":
            job["next"] = None if parse(job["when"])[0] == "once" else next_run(job["when"], now)
        else:   # run_now on a paused job: one run, then it stays paused
            job["next"] = None
        return self.put(job)

    def release(self, key):
        """Put back a claim whose turn did not start (she turned out to be busy)."""
        job = self.store.get(key)
        if job is None or not job.get("running"):
            return None
        claim = job.pop("running")
        job["next"] = claim.get("was")
        if claim.get("once_more"):
            job["run_once_more"] = True
        return self.put(job)

    def release_stale(self):
        """At start: runs that were under way when she stopped. Each is recorded once as an
        interrupted run and not started again (it may already have acted or sent its report).
        Returns those jobs, for the caller to report."""
        stale = []
        for job in self.list():
            claim = job.get("running")
            if not claim:
                continue
            stale.append(self.finished(job["id"], False, "Interrupted by a restart before it finished; "
                                       "not run again, since it may already have acted.", started=claim.get("at")))
        return [j for j in stale if j]

    def finished(self, key, ok, text, steps=0, started=None, reported=False):
        """Record a run and, unless claim() already did, set the next one. reported: it ended with a
        report of hers, so a later failure is news again (tell_failure)."""
        job = self.store.get(key)
        if job is None:
            return None
        now = time.time()
        run = dict(at=started or now, seconds=round(now - (started or now), 1), ok=bool(ok), text=str(text or "")[:3000], steps=steps)
        job.update(last=run, history=([run] + list(job.get("history") or []))[:KEEP_RUNS], runs=job.get("runs", 0) + 1)
        job.pop("run_once_more", None)
        if ok or reported:
            job.pop("failure_told", None)
        if job.pop("running", None):   # the next time was set when the run was claimed
            if job["state"] == "on" and job.get("next") is None:
                job["state"] = "done"
            return self.put(job)
        if job["state"] == "on":
            kind = parse(job["when"])[0]
            job["next"] = None if kind == "once" else next_run(job["when"], now)
            if job["next"] is None:
                job["state"] = "done"
        else:
            job["next"] = None
        return self.put(job)


_RECURRING = re.compile(
    r"\b(every|each)\s+(week\s?day|morning|evening|night|day|hour|week|month|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|(\d+|few|couple of)\s*(min|minutes?|hours?|days?))\b|"
    r"\b(daily|hourly|nightly|weekly|on a schedule|by yourself|on your own)\b", re.I)


def hint(text):
    """A line for the turn's context when a message asks for something done regularly: the schedule
    tool waits on demand, and the chat model otherwise answers such a request with a promise."""
    text = str(text or "")
    if not _RECURRING.search(text) or re.match(r"\s*(please\s+)?remind\b", text, re.I):
        return ""
    return ("If this asks you to do a job by yourself at a set time or regularly, that is the schedule tool "
            "(find_tools shows its arguments, use_tool runs it); never just promise to. A plain 'remind me' is reminders.")
