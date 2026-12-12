"""Follow-up jobs chained to a trigger (docs/triggers.md, "Chains").

A trigger's action can be a short list of steps that run one after another when it fires:

    check     a turn of hers with only safe (read-only) tools, like a scheduled job; its report is
              the step's result
    t3        a T3 coding thread in a project; done when the thread is (its status, never its text)
    announce  tell the owner (spoken or Discord, as the trigger delivers): their own sentence plus
              the previous step's result
    routine   a saved routine: always offered, never run by itself, so it can only be the last step

Rules: at most MAX_STEPS steps; the whole chain has a time limit (DEFAULT_TIMEOUT, per trigger up to
MAX_TIMEOUT); at most MAX_ACTIVE chains run at once. A step that fails ends the chain and the
failure is announced. A t3 step runs by itself only when the trigger was made with auto_run (an
always-ask card listing the steps); otherwise the chain waits there, announces the offer, and
trigger_manage run_action continues it. Chains are kept in the DocStore "trigger_chains", so a
restart picks them up: a T3 thread is still followed; a check that was running is marked failed
(its turn died with her) and announced. Every step is written to the fire log.

Outside text never reaches a step: a check or t3 prompt carries the owner's words and the trigger's
facts_brief (no names or text from relays or news). The runner has no I/O of its own besides the
store and the log; the plugin passes in the hooks that run checks, start and look at T3 threads
and announce.
"""
import asyncio
import json
import threading
import time
import uuid
from pathlib import Path

from .db import DocStore

MAX_STEPS = 4
MAX_ACTIVE = 3
DEFAULT_TIMEOUT = 7200
MAX_TIMEOUT = 86400
T3_LOOK_EVERY = 30
T3_QUIET_DONE = 180        # an idle thread never seen busy counts as finished after this long
KEEP_DONE = 50             # finished chains kept for show/list
STEP_KINDS = ("check", "t3", "announce", "routine")
T3_FAILED = {"failed", "interrupted", "cancelled", "rolled_back"}
T3_BUSY = {"preparing", "queued", "starting", "running", "waiting"}
_DO = {"check": "check", "job": "check", "look": "check", "ask": "check",
       "t3": "t3", "thread": "t3", "agent": "t3", "code": "t3",
       "announce": "announce", "say": "announce", "tell": "announce", "notify": "announce", "report": "announce",
       "routine": "routine", "run_routine": "routine"}


class ChainError(ValueError):
    pass


def _plain(value):
    return " ".join(str(value or "").replace("\x00", " ").split())


def parse_steps(raw):
    """The steps as given (a list, or JSON text of one) -> clean steps. Raises ChainError."""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            raw = json.loads(text)
        except ValueError:
            raise ChainError('steps is a JSON list like [{"do": "check", "prompt": "..."}, {"do": "announce"}]') from None
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ChainError("steps is a list of one to four steps")
    if len(raw) > MAX_STEPS:
        raise ChainError(f"A chain has at most {MAX_STEPS} steps")
    steps = []
    for i, step in enumerate(raw):
        if not isinstance(step, dict):
            raise ChainError("each step is an object with \"do\": check, t3, announce or routine")
        named = str(step.get("do") or step.get("type") or step.get("kind") or step.get("action") or "").strip().lower()
        do = _DO.get(named)
        if do is None and not named:   # a step given without "do": read it from what it carries
            do = ("routine" if step.get("routine") else "t3" if step.get("project")
                  else "check" if any(step.get(k) for k in ("prompt", "task", "what", "question"))
                  else "announce" if any(step.get(k) for k in ("say", "text", "message")) else None)
        if do is None:
            raise ChainError("each step's \"do\" is one of: check, t3, announce, routine")
        clean = {"do": do}
        if do == "check":
            prompt = str(step.get("prompt") or step.get("task") or step.get("what") or step.get("question") or step.get("text") or "").strip()
            if not prompt:
                raise ChainError("a check step needs a prompt: what to look at and report")
            clean["prompt"] = prompt[:2000]
        elif do == "t3":
            project, prompt = _plain(step.get("project"))[:120], str(step.get("prompt") or step.get("task") or "").strip()
            if not project or not prompt:
                raise ChainError("a t3 step needs project and prompt")
            clean.update(project=project, prompt=prompt[:4000])
        elif do == "announce":
            clean["say"] = _plain(step.get("say") or step.get("text") or step.get("message"))[:300]
        else:
            routine = _plain(step.get("routine") or step.get("name"))[:80]
            if not routine:
                raise ChainError("a routine step needs the routine's name")
            if i != len(raw) - 1:
                raise ChainError("a routine is always offered, never run by itself, so it can only be the last step")
            clean["routine"] = routine
        steps.append(clean)
    if steps[-1]["do"] in ("check", "t3"):
        steps.append({"do": "announce", "say": ""})   # the owner hears how it ended
    return steps


def describe_steps(steps, auto_run=False):
    words = []
    for s in steps:
        if s["do"] == "check":
            words.append("a check")
        elif s["do"] == "t3":
            words.append(f"a T3 thread in {s['project']}" + (" (by itself)" if auto_run else " (offered)"))
        elif s["do"] == "announce":
            words.append("announce the result")
        else:
            words.append(f"offer routine {s['routine']}")
    return ", then ".join(words)


def needs_ok(step, auto_run):
    return step["do"] == "routine" or (step["do"] == "t3" and not auto_run)


class Chains:
    """The store: one document per chain run."""

    def __init__(self, data_dir):
        self.store = DocStore(Path(data_dir), "trigger_chains")
        self.lock = threading.Lock()

    def all(self):
        return sorted((body for _, body in self.store.all()), key=lambda c: c.get("started") or 0)

    def active(self):
        return [c for c in self.all() if c["state"] in ("running", "waiting")]

    def get(self, chain_id):
        return self.store.get(chain_id)

    def waiting_for(self, trigger_id):
        found = [c for c in self.active() if c["trigger_id"] == trigger_id and c["state"] == "waiting"]
        return found[-1] if found else None

    def for_trigger(self, trigger_id, limit=5):
        return [c for c in self.all() if c["trigger_id"] == trigger_id][-limit:]

    def put(self, chain):
        chain["updated"] = time.time()
        self.store.put(chain["id"], chain, chain["updated"])
        return chain

    def start(self, trigger, facts_brief, now=None, simulated=False):
        action = trigger.get("action") or {}
        now = time.time() if now is None else now
        with self.lock:
            if len(self.active()) >= MAX_ACTIVE:
                raise ChainError(f"{MAX_ACTIVE} follow-ups are already running")
            chain = dict(id=uuid.uuid4().hex[:8], trigger_id=trigger["id"], trigger_name=trigger["name"],
                         deliver=action.get("deliver") or "auto", say=action.get("say") or "",
                         steps=list(action.get("steps") or []), auto_run=bool(action.get("auto_run")),
                         index=0, state="running", started=now,
                         deadline=now + int(action.get("timeout") or DEFAULT_TIMEOUT),
                         step={}, results=[], last="", facts=facts_brief, simulated=bool(simulated), why="")
            self.put(chain)
            done = [c for c in self.all() if c["state"] not in ("running", "waiting")]
            for old in done[:-KEEP_DONE]:
                self.store.delete(old["id"])
            return chain


class Runner:
    """Moves chains along. hooks (all async):
        run_check(chain, prompt) -> (ok, report), or None when she is busy (tried again later)
        start_t3(chain, project, prompt) -> thread id
        t3_status(thread_id) -> status text, or None when it cannot be seen now
        announce(chain, text) -> what was done (text)"""

    def __init__(self, chains, log, hooks, clock=time.time):
        self.chains, self.log, self.hooks, self.clock = chains, log, hooks, clock
        self.tasks = {}

    def _log(self, chain, outcome, detail="", step=None):
        i = chain["index"] if step is None else step
        do = chain["steps"][i]["do"] if 0 <= i < len(chain["steps"]) else ""
        self.log.write(dict(id=chain["trigger_id"], name=chain["trigger_name"], kind="chain", chain=chain["id"],
                            outcome=outcome, step=i + 1, of=len(chain["steps"]), do=do, detail=str(detail)[:300],
                            simulated=chain.get("simulated") or None))

    def recover(self):
        """At start: a check that was running died with her; T3 threads are still followed."""
        for chain in self.chains.active():
            step = chain["steps"][chain["index"]] if chain["index"] < len(chain["steps"]) else None
            if step and step["do"] == "check" and chain["step"].get("status") == "running":
                chain["state"], chain["why"] = "failing", "Nova restarted while its check was running"
                self.chains.put(chain)

    def busy(self):
        return bool(self.chains.active() or [c for c in self.chains.all() if c["state"] == "failing"])

    async def tick(self):
        """One pass over every chain. Cheap: no I/O for a chain that is waiting on a check or the owner."""
        for chain in self.chains.all():
            if chain["state"] == "failing":
                await self._fail(chain, chain.get("why") or "it failed")
                continue
            if chain["state"] != "running":
                continue
            try:
                await self._advance(chain)
            except Exception as e:   # one broken chain never stops the others or the loop
                await self._fail(chain, f"{type(e).__name__}: {e}")

    async def _advance(self, chain):
        now = self.clock()
        if now > chain["deadline"] and chain["id"] not in self.tasks:
            left = ""
            if chain["step"].get("thread"):
                left = "; the T3 thread was left running"
            await self._fail(chain, f"it ran past its time limit ({_minutes(chain['deadline'] - chain['started'])}){left}")
            return
        while chain["state"] == "running" and chain["index"] < len(chain["steps"]):
            step, state = chain["steps"][chain["index"]], chain["step"]
            if needs_ok(step, chain["auto_run"]) and not state.get("approved"):
                await self._wait(chain, step)
                return
            if step["do"] == "announce":
                text = self._announcement(chain, step)
                done = await self.hooks["announce"](chain, text)
                self._next(chain, True, f"announced ({done})")
                continue
            if step["do"] == "routine":
                self._next(chain, True, f"the routine {step['routine']} was handed to the owner's conversation")
                continue
            if step["do"] == "check":
                if chain["id"] not in self.tasks and state.get("status") != "running":
                    self._start_check(chain, step)
                return
            if step["do"] == "t3":
                if await self._t3(chain, step, now):
                    continue
                return
        if chain["state"] == "running" and chain["index"] >= len(chain["steps"]):
            chain["state"] = "done"
            self.chains.put(chain)
            self.log.write(dict(id=chain["trigger_id"], name=chain["trigger_name"], kind="chain", chain=chain["id"],
                                outcome="chain_done", of=len(chain["steps"]), simulated=chain.get("simulated") or None))

    def _next(self, chain, ok, text):
        step = chain["steps"][chain["index"]]
        chain["results"].append(dict(do=step["do"], ok=ok, text=str(text)[:1500], at=self.clock()))
        if step["do"] in ("check", "t3"):
            chain["last"] = str(text)[:1500]
        self._log(chain, "chain_step", text if step["do"] != "check" else ("ok" if ok else "failed"))
        chain["index"] += 1
        chain["step"] = {}
        self.chains.put(chain)

    async def _wait(self, chain, step):
        chain["state"] = "waiting"
        self.chains.put(chain)
        what = (f"start the T3 job in {step['project']}" if step["do"] == "t3" else f"run the routine {step['routine']}")
        self._log(chain, "chain_waiting", what)
        await self.hooks["announce"](chain, f"Trigger \"{chain['trigger_name']}\" follow-up, step {chain['index'] + 1}: "
                                            f"I can {what} when you say so.")

    def approve(self, chain_id):
        """trigger_manage run_action: the owner's go-ahead for the step the chain waits on."""
        with self.chains.lock:
            chain = self.chains.get(chain_id)
            if not chain or chain["state"] != "waiting":
                raise ChainError("That follow-up is not waiting for you")
            step = chain["steps"][chain["index"]]
            chain["state"] = "running"
            chain["step"] = dict(chain["step"], approved=True)
            if step["do"] == "routine":
                chain["results"].append(dict(do="routine", ok=True, text="handed to the owner's conversation", at=self.clock()))
                chain["index"] += 1
                chain["step"] = {}
                chain["state"] = "done" if chain["index"] >= len(chain["steps"]) else "running"
            self.chains.put(chain)
        self._log(chain, "chain_approved", step["do"], step=chain["index"] - (1 if step["do"] == "routine" else 0))
        return chain, step

    def _start_check(self, chain, step):
        chain["step"] = dict(chain["step"], status="running", started=self.clock())
        self.chains.put(chain)
        prompt = (f"[Follow-up of the user's trigger \"{chain['trigger_name']}\", which fired: {chain['facts']}. "
                  f"Read-only: look and report, change nothing.]\n{step['prompt']}")
        task = asyncio.create_task(self._check(chain["id"], prompt))
        self.tasks[chain["id"]] = task

    async def _check(self, chain_id, prompt):
        try:
            while True:
                chain = self.chains.get(chain_id)
                if not chain or chain["state"] != "running":
                    return
                if self.clock() > chain["deadline"]:
                    chain["state"], chain["why"] = "failing", "it ran past its time limit while waiting to check"
                    self.chains.put(chain)
                    return
                try:
                    got = await self.hooks["run_check"](chain, prompt)
                except Exception as e:
                    got = (False, f"the check could not run ({type(e).__name__})")
                if got is not None:
                    break
                await asyncio.sleep(10)   # she is busy with someone: try again shortly
            ok, report = got
            chain = self.chains.get(chain_id)
            if not chain or chain["state"] != "running":
                return
            if not ok:
                chain["state"], chain["why"] = "failing", "its check did not finish" + (f": {report}" if report else "")
                chain["results"].append(dict(do="check", ok=False, text=str(report or "")[:1500], at=self.clock()))
                self.chains.put(chain)
                return
            self._next(chain, True, report)
        finally:
            self.tasks.pop(chain_id, None)

    async def _t3(self, chain, step, now):
        """True when the step finished well (go on), False to wait (or it failed)."""
        state = chain["step"]
        if not state.get("thread"):
            prompt = (f"[Started by Nova's trigger \"{chain['trigger_name']}\", which the owner set up and approved, as step "
                      f"{chain['index'] + 1} of its follow-up. It fired: {chain['facts']}. Do not message or contact anyone, "
                      "spend money, buy anything or place calls as part of this; if the task seems to need that, stop and "
                      f"say so.]\n{step['prompt']}")
            thread = await self.hooks["start_t3"](chain, step["project"], prompt)
            chain["step"] = dict(state, thread=thread, started=now, next_look=now + T3_LOOK_EVERY, busy=False)
            self.chains.put(chain)
            self._log(chain, "chain_t3_started", f"thread {thread}")
            return False
        if now < state.get("next_look", 0):
            return False
        status = await self.hooks["t3_status"](state["thread"])
        state["next_look"] = now + T3_LOOK_EVERY
        if status in T3_BUSY:
            state["busy"] = True
        if status in T3_FAILED:
            chain["state"], chain["why"] = "failing", f"its T3 thread ended as {status}"
            self.chains.put(chain)
            return False
        if status == "completed" or (status == "idle" and (state.get("busy") or now - state["started"] > T3_QUIET_DONE)):
            self._next(chain, True, f"the T3 thread in {step['project']} finished ({status})")
            return True
        self.chains.put(chain)
        return False

    def _announcement(self, chain, step):
        text = f"Trigger \"{chain['trigger_name']}\" follow-up"
        if chain.get("simulated"):
            text += " (from a simulated event)"
        text += ": "
        if step.get("say"):
            text += step["say"].rstrip(".") + ". "
        text += chain["last"] if chain["last"] else "done."
        return text

    async def _fail(self, chain, why):
        chain["state"], chain["why"] = "failed", why
        self.chains.put(chain)
        task = self.tasks.pop(chain["id"], None)
        if task:
            task.cancel()
        i = min(chain["index"], len(chain["steps"]) - 1)
        do = chain["steps"][i]["do"] if chain["steps"] else ""
        self._log(chain, "chain_failed", why, step=i)
        try:
            await self.hooks["announce"](chain, f"Trigger \"{chain['trigger_name']}\" follow-up stopped at step {i + 1} "
                                                f"({do}): {why}.")
        except Exception:
            pass


def _minutes(seconds):
    minutes = max(1, round(seconds / 60))
    return f"{minutes // 60} h" if minutes % 60 == 0 and minutes >= 60 else f"{minutes} min"


def chain_line(chain):
    """One line for trigger_manage show: owner-written names, states and step kinds only."""
    when = time.strftime("%a %H:%M", time.localtime(chain["started"]))
    state = chain["state"] + (f" ({chain['why']})" if chain.get("why") and chain["state"] == "failed" else "")
    sim = ", simulated" if chain.get("simulated") else ""
    return f"follow-up {chain['id']} started {when}{sim}: step {min(chain['index'] + 1, len(chain['steps']))} of {len(chain['steps'])}, {state}"
