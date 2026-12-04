"""Nova's tools for the lookups in app/lookups (oracle, VIN, wallet, Steam,
tech stack, Microsoft tenant, IP reputation, URL safety, transcripts, case
reports and the rest). One tool per registry entry, each taking one `query`
string; the answer is the same plain text the Discord `!` command posts."""
from app import lookups, toolkit, web

GUIDE = {
    "oracle_research": "Use oracle_research when the user pastes several identifiers or messy notes and wants them "
                       "investigated together; for one identifier, the specific lookup tool is quicker.",
    "email_account_check": "Use email_account_check only for an address the user owns or is authorised to assess; "
                           "a 'registered' result is a signal, not proof of who owns the account.",
    "infostealer_exposure": "Use infostealer_exposure for exposure checks. It never returns credentials; say so if asked for them.",
    "url_safety_check": "Use url_safety_check before suggesting anyone open a suspicious link. It never visits the link.",
    "case_report": "Use case_report to export a saved investigation for sharing; give the investigation ID, or an empty query to list them.",
}


def _register(item):
    @toolkit.tool(
        item.tool, item.summary,
        {"query": ("string", item.param)},
        required=[] if item.name == "report" else ["query"],
        approval=item.approval, keywords=list(item.keywords),
        guide=GUIDE.get(item.tool, ""),
    )
    async def handler(args, ctx, _name=item.name):
        text = await lookups.run(_name, str(args.get("query") or ""), ctx)
        # What services send back was written by strangers.
        return f"{web.UNTRUSTED}\n{text}"
    return handler


for _item in lookups.LOOKUPS:
    _register(_item)
