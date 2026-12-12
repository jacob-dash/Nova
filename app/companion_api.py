"""Local companion controls, bound to the server's existing authentication middleware."""
import json
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .companion import quiet_status, recap
from .task_queue import TaskQueue


class FactBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    pinned: bool = False


class QuietBody(BaseModel):
    enabled: bool
    automatic: bool = True


class RoutineBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    steps: list | None = None


class SkillBody(BaseModel):
    name: str = Field(min_length=3, max_length=60)
    when: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=3400)
    proposed: bool = False                      # from a program, not the owner: it waits for their OK
    reason: str = Field(default='', max_length=400)


class SkillChange(BaseModel):
    locked: bool | None = None
    state: str | None = None


class ScheduleChange(BaseModel):
    state: str


class WatchBody(BaseModel):
    kind: str
    target: str = Field(min_length=1, max_length=2000)
    title: str = Field(default='', max_length=200)
    minutes: float = Field(default=60, ge=1, le=10080)
    interval: float = Field(default=30, ge=15, le=3600)


def make_router(memory, store, cfg, data_dir, changed):
    from .approvals import Rules
    from .schedules import Schedules
    from .skills import Skills
    router = APIRouter(prefix='/api/companion')
    skills, jobs, rules = Skills(data_dir), Schedules(data_dir), Rules(data_dir, cfg)

    def tried(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.get('')
    async def state():
        from .tools import TOOL_NAMES
        return dict(recap=recap(memory, store), quiet=quiet_status(store, cfg),
                    facts=memory.facts(), routines=store.list('routine'), watches=store.list('watch'),
                    activity=store.list('activity'), tasks=TaskQueue(data_dir).list(),
                    last_steps=store.setting('last_steps', []), available_tools=sorted(TOOL_NAMES),
                    skills=skills.all(), schedules=jobs.list(), approvals=rules.listing())

    # Her skills (app/skills.py). What is saved here is the owner's own word: it needs no approval,
    # and it may change a locked skill. A program on this PC (a coding agent, a script) sends
    # "proposed": true instead: a new skill then waits in the Skills tab, a change to a skill in
    # use waits as its pending text, a locked skill is refused, and it is labelled as an agent's.
    @router.post('/skills')
    async def save_skill(body: SkillBody):
        if body.proposed:
            item = tried(skills.save, body.name, body.when, body.body, by='agent', proposed=True, reason=body.reason)
        else:
            item = tried(skills.save, body.name, body.when, body.body, by='owner', reason=body.reason)
        changed()
        return item

    @router.put('/skills/{key}')
    async def change_skill(key: str, body: SkillChange):
        fields = {k: v for k, v in body.model_dump().items() if v is not None}
        item = tried(skills.set, key, **fields)
        changed()
        return item

    @router.post('/skills/{key}/approve')
    async def approve_skill(key: str):
        item = tried(skills.approve, key)
        changed()
        return item

    @router.post('/skills/{key}/reject')
    async def reject_skill(key: str):
        return dict(kept=tried(skills.reject, key) is not None)

    @router.post('/skills/{key}/restore/{version}')
    async def restore_skill(key: str, version: int):
        item = tried(skills.restore, key, version)
        changed()
        return item

    @router.delete('/skills/{key}')
    async def delete_skill(key: str):
        found = tried(skills.delete, key, by='owner')
        changed()
        return dict(deleted=found)

    # Scheduled jobs (app/schedules.py) and the always-allow rules (app/approvals.py). Jobs are
    # made in conversation, where the tools they may use get their approval card.
    @router.put('/schedules/{key}')
    async def change_schedule(key: str, body: ScheduleChange):
        if body.state not in ('on', 'paused'):
            raise HTTPException(400, 'state is on or paused')
        return tried(jobs.set_state, key, body.state)

    @router.post('/schedules/{key}/run')
    async def run_schedule(key: str):
        return tried(jobs.run_now, key)

    @router.delete('/schedules/{key}')
    async def delete_schedule(key: str):
        return dict(deleted=tried(jobs.delete, key))

    @router.delete('/approvals/{index}')
    async def forget_approval(index: int):
        return dict(removed=rules.forget(index))

    @router.post('/facts')
    async def add_fact(body: FactBody):
        if not body.text.strip():
            raise HTTPException(400, 'Memory cannot be blank')
        key = memory.add_fact(body.text.strip())
        memory.update_fact(key, body.text, body.pinned)
        changed()
        return dict(id=key)

    @router.put('/facts/{key}')
    async def update_fact(key: int, body: FactBody):
        try:
            found = memory.update_fact(key, body.text, body.pinned)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if not found:
            raise HTTPException(404, 'Memory not found')
        changed()
        return dict(updated=True)

    @router.delete('/facts/{key}')
    async def delete_fact(key: int):
        found = memory.delete_fact(key)
        changed()
        return dict(deleted=found)

    @router.put('/quiet')
    async def quiet(body: QuietBody):
        store.set_setting('quiet', body.enabled)
        store.set_setting('auto_quiet', body.automatic)
        return quiet_status(store, cfg)

    @router.post('/routines')
    async def routine(body: RoutineBody):
        from .tools import validate_args
        steps = store.setting('last_steps', []) if body.steps is None else body.steps
        try:
            return store.routine(body.name, steps, validate_args)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc))

    @router.delete('/routines/{key}')
    async def delete_routine(key: str):
        return dict(deleted=store.delete('routine', key))

    @router.post('/watches')
    async def watch(body: WatchBody):
        # Use the loaded module rather than importing/decorating the plugin twice.
        from . import toolkit
        try:
            return json.loads(await toolkit.registry['watch_something'].handler(dict(action='add', **body.model_dump()), toolkit.ctx))
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(400, str(exc))

    @router.post('/watches/{key}/cancel')
    async def cancel_watch(key: str):
        try:
            item = store.get('watch', key)
            return store.put('watch', dict(item, state='cancelled'))
        except ValueError as exc:
            raise HTTPException(404, str(exc))

    @router.post('/topics/{key}/done')
    async def finish_topic(key: str):
        try:
            item = store.get('thread', key)
            return store.put('thread', dict(item, state='done'))
        except ValueError as exc:
            raise HTTPException(404, str(exc))

    return router
