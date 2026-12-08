"""Personal document and conversation retrieval."""
import asyncio
import json
from pathlib import Path

from app import knowledge, toolkit


@toolkit.tool("knowledge_manage", "Index local TXT/Markdown/CSV/log/PDF/DOCX documents, list indexed sources, remove a source or clear the index. Indexing is explicit, never a whole-PC scan.",
    {"action": ("string", "index, sources, remove or clear"), "path": ("string", "File/folder to index, or exact file path to remove")},
    required=["action"], approval="always", keywords=["index", "documents"],
    guide="Use knowledge_manage to index documents only when requested. Use knowledge_search to find sourced passages and older conversation. Indexes contain private text; remove sources when no longer wanted.")
async def knowledge_manage(args, ctx):
    action = args["action"]
    if action == "index":
        return json.dumps(await asyncio.to_thread(knowledge.index, ctx.data_dir, args["path"]))
    with knowledge.connect(ctx.data_dir) as db:
        if action == "sources":
            return json.dumps([dict(r) for r in db.execute("SELECT source, COUNT(*) AS chunks FROM chunks GROUP BY source LIMIT 200")])
        if action == "clear":
            for table in ("chunks", "chunks_fts", "vectors"):
                db.execute(f"DELETE FROM {table}")
        elif action == "remove":
            path = str(Path(args["path"]).expanduser().resolve())
            ids = [r[0] for r in db.execute("SELECT id FROM chunks WHERE source=?", (path,))]
            for key in ids:
                db.execute("DELETE FROM chunks_fts WHERE id=?", (key,))
                db.execute("DELETE FROM vectors WHERE id=?", (key,))
            db.execute("DELETE FROM chunks WHERE source=?", (path,))
        else:
            raise ValueError("Unknown index action")
    return "Index updated"


@toolkit.tool("knowledge_search", "Search indexed personal documents and conversation history; optional semantic search uses local Ollama embeddings only. Returns source paths and excerpts.",
    {"query": ("string", "What to find"), "semantic": ("boolean", "Include local semantic retrieval")},
    required=["query"], approval="ask", keywords=["document", "documents", "recall", "discussed", "source path"])
async def knowledge_search(args, ctx):
    return json.dumps(await knowledge.search(ctx, args["query"], args.get("semantic", False)), ensure_ascii=False)
