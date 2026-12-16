"""read_output: more of a long tool result. A result longer than a tool answer
may be is shown as its start, its end and its error-looking lines, and kept
whole in memory under an id (app/outputs.py); this searches it or shows it
from a line on. Waits for find_tools, but the shortened result names the
exact use_tool call, so she never has to look for it."""
from app import outputs, toolkit


@toolkit.tool(
    "read_output",
    "Read more of a long tool result that was shortened: search it for words, or show it from a line number. "
    "The shortened result names its id (out1, out2, ...).",
    {
        "id": ("string", "The kept output's id, as the shortened result gave it (e.g. out3)"),
        "query": ("string", "Optional. Words to find; the best-matching lines come back with a line either side"),
        "line": ("integer", "Optional. Show the output from this line number on"),
    },
    required=["id"],
    approval="safe",
)
def read_output(args, ctx):
    return outputs.read(args.get("id"), args.get("query") or "", args.get("line"))
