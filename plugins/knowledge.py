"""Personal document and conversation retrieval."""
import asyncio
import json

from app import knowledge, toolkit


def _manage_risk(args, ctx):
    """Listing and indexing run with auto-approve; taking documents out of the index asks."""
    action = str(args.get("action") or "").strip().lower()
    if action == "clear":
        return "clear the whole document index"
    if action == "remove":
        return f"remove {str(args.get('path') or 'a source')[:80]} from the document index"
    return None


@toolkit.tool("knowledge_manage", "Index local TXT/Markdown/CSV/log/PDF/DOCX documents, list indexed sources, remove a source or clear the index. Indexing is explicit, never a whole-PC scan.",
    {"action": ("string", "index, sources, remove or clear"), "path": ("string", "File/folder to index, or exact file path to remove")},
    required=["action"], approval="ask", risk=_manage_risk, keywords=["index", "documents"],
    guide="Use knowledge_manage to index documents only when requested. Use knowledge_search to find sourced passages and older conversation. Indexes contain private text; remove sources when no longer wanted.")
async def knowledge_manage(args, ctx):
    action = args["action"]
    if action == "index":
        return json.dumps(await asyncio.to_thread(knowledge.index, ctx.data_dir, args["path"]))
    if action == "sources":
        return json.dumps(await asyncio.to_thread(knowledge.sources, ctx.data_dir))
    if action == "clear":
        await asyncio.to_thread(knowledge.clear, ctx.data_dir)
    elif action == "remove":
        await asyncio.to_thread(knowledge.remove, ctx.data_dir, args["path"])
    else:
        raise ValueError("Unknown index action")
    return "Index updated"


@toolkit.tool("knowledge_search", "Search indexed personal documents and conversation history; optional semantic search uses local Ollama embeddings only. Returns source paths and excerpts.",
    {"query": ("string", "What to find"), "semantic": ("boolean", "Include local semantic retrieval")},
    required=["query"], approval="ask", keywords=["document", "documents", "recall", "discussed", "source path"])
async def knowledge_search(args, ctx):
    return json.dumps(await knowledge.search(ctx, args["query"], args.get("semantic", False)), ensure_ascii=False)
