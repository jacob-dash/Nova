"""Run separately: normal plugin-loader and local ASGI research API smoke check."""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from fastapi import FastAPI
from app import tools, toolkit  # noqa: F401  (tools: importing it registers the plugins)
from app.research import _stores
from app.research_api import router


async def main():
    assert not toolkit.problems, toolkit.problems
    with tempfile.TemporaryDirectory() as folder:
        toolkit.ctx.data_dir = Path(folder)
        toolkit.ctx.cfg = {}
        app = FastAPI()
        app.include_router(router)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                async def action(tool, args):
                    response = await client.post("/api/research/action", json={"tool": tool, "args": args, "user_action": True})
                    assert response.status_code == 200, response.text
                    return response.json()
                case = (await action("investigation", {"action": "create", "title": "API smoke"}))["id"]
                await action("investigation_item", {"investigation": case, "kind": "evidence", "title": "A sourced observation",
                    "source_url": "https://example.com/report", "text": "Example evidence"})
                await action("start_research", {"investigation": case, "target": "8.8.8.8", "target_type": "ip", "providers": "internetdb"})
                overview = (await client.get("/api/research")).json()
                assert len(overview["jobs"]) == 1
                exported = (await client.get("/api/research/export/" + case)).json()
                assert len(exported["items"]) == 2
                search = await action("search_research", {"query": "observation", "investigation": case})
                assert len(search["full_text"]) == 1
                for body in ({"tool": "run_powershell", "args": {}, "user_action": True},
                             {"tool": "investigation", "args": {"action": "list"}}):
                    assert (await client.post("/api/research/action", json=body)).status_code == 400
                # Normalization after plugin loading must not import/register a decorated plugin twice.
                from app import osint
                assert osint.normalize("virustotal", "example.com") == ("example.com", "domain")
                assert "await_sherlock" in toolkit.registry["sherlock_search"].handler.__globals__
                print("PASS: normal plugin loader, case/evidence creation, job enqueue, search, overview, export, action validation and Sherlock hook")
        finally:
            db = _stores.pop(str(Path(folder) / "research.db"), None)
            if db:
                db.close()


if __name__ == "__main__":
    asyncio.run(main())
