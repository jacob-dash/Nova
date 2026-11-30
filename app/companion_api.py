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


class WatchBody(BaseModel):
    kind: str
    target: str = Field(min_length=1, max_length=2000)
    title: str = Field(default='', max_length=200)
    minutes: float = Field(default=60, ge=1, le=10080)
    interval: float = Field(default=30, ge=15, le=3600)


def make_router(memory, store, cfg, data_dir, changed):
    router = APIRouter(prefix='/api/companion')

    @router.get('')
    async def state():
        from .tools import TOOL_NAMES
        return dict(recap=recap(memory, store), quiet=quiet_status(store, cfg),
                    facts=memory.facts(), routines=store.list('routine'), watches=store.list('watch'),
                    activity=store.list('activity'), tasks=TaskQueue(data_dir).list(),
                    last_steps=store.setting('last_steps', []), available_tools=sorted(TOOL_NAMES))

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
