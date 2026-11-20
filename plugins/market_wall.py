"""Read access to the Market Wall, the user's live stock wall on the right
monitor (Documents/ChatGPT/Pepsi/market_wall.py). Strictly read-only.

The wall keeps its numbers in memory and serves them to its own page from a
local web server, so this asks that server the same questions the page does:

    GET /api/board    the watchlist tiles: price, day change, high and low
    GET /api/extras   the strip (index futures, VIX, 10-year yield, dollar,
                      gold, oil, bitcoin), breadth over the S&P 100, the sector
                      ETFs, and the day's gainers, losers and most active

Only GET requests are made. Nothing is ever sent to /api/action, which is how
the wall is changed, and its state file (market-wall-state.json, just the list
of symbols) is not touched. Looking at one symbol over another range uses the
wall's own "peek", which it never saves. The wall has to be running.

"market_wall_url" in config.json overrides http://localhost:8792."""
import time

import httpx

from app import toolkit

RANGES = ("1D", "5D", "1M", "3M", "6M", "1Y", "2Y", "5Y", "10Y", "MAX")
MOVERS = 5
NOT_RUNNING = "The Market Wall is not running, so there are no market numbers to read."


def _pct(value) -> str:
    return f"{value:+.2f}%" if isinstance(value, (int, float)) else "n/a"


def _price(value) -> str:
    if not isinstance(value, (int, float)):
        return "n/a"
    return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.4f}"


def _tile(tile) -> str:
    if "price" not in tile:
        return f"{tile.get('symbol', '?')}: no data right now"
    line = f"{tile['symbol']} ({tile.get('name') or tile['symbol']}): {_price(tile['price'])}, {_pct(tile.get('change'))} today"
    if tile.get("range") == "1D" and tile.get("high") and tile.get("low"):
        line += f", day range {_price(tile['low'])} to {_price(tile['high'])}"
    return line + ("" if tile.get("open") else " (its market is closed)")


async def _get(ctx, path):
    base = str(ctx.cfg.get("market_wall_url") or "http://localhost:8792").rstrip("/")
    async with httpx.AsyncClient(timeout=25) as client:
        reply = await client.get(base + path)
        reply.raise_for_status()
        return reply.json()


def _one(symbol, span, board, extras) -> str:
    """Everything the wall knows about one symbol."""
    tile = next((t for t in board.get("tiles", []) if t.get("symbol", "").upper() == symbol), None)
    if tile and "price" in tile:
        lines = [_tile(dict(tile, range="1D" if span == "1D" else tile.get("range")))]
        if span != "1D" and tile.get("range") == span and tile.get("start"):
            lines.append(
                f"Over {span}: {_pct((tile['price'] / tile['start'] - 1) * 100)}, "
                f"from {_price(tile['start'])} to {_price(tile['price'])}."
            )
        if tile.get("at"):
            lines.append(f"Last price update {max(0, int(time.time() - tile['at']))} seconds ago.")
        return "\n".join(lines)
    for entry in extras.get("strip", []):
        if symbol in (entry.get("symbol", "").upper(), entry.get("label", "").upper()):
            return f"{entry['label']} ({entry['symbol']}): {_price(entry['price'])}, {_pct(entry.get('change'))} today."
    for kind, entries in (extras.get("movers") or {}).items():
        for rank, entry in enumerate(entries, 1):
            if entry.get("symbol", "").upper() == symbol:
                return (f"{symbol} ({entry.get('name', '')}) is not on the wall's watchlist, but it is number {rank} "
                        f"on today's {kind} list: {_price(entry.get('price'))}, {_pct(entry.get('change'))} today.")
    watching = ", ".join(t.get("symbol", "") for t in board.get("tiles", []))
    return (f"{symbol} is not on the Market Wall, so it has no numbers for it. The wall is watching: {watching}. "
            "Look the symbol up on the web instead.")


@toolkit.tool(
    "market_wall",
    "Read the user's Market Wall, their live stock wall on this PC: how the "
    "market is doing right now (index futures, VIX, yields, dollar, gold, oil, "
    "bitcoin), how many big stocks are up or down, sector moves, the stocks on "
    "their watchlist with prices and the day's change, and the day's biggest "
    "gainers, losers and most active. Read-only. With no arguments it returns "
    "the whole picture; with a symbol, that one in detail.",
    {
        "symbol": ("string", "Optional. One ticker to look at in detail, such as NVDA or BTC-USD"),
        "range": ("string", f"Optional, with a watchlist symbol: how it has done over {', '.join(RANGES[1:])}. Leave out for today"),
    },
    approval="safe",
    keywords=["market", "markets", "stock", "stocks", "shares", "ticker", "nasdaq", "dow", "futures",
              "bitcoin", "crypto", "portfolio", "watchlist", "market wall", "gainers", "losers", "vix"],
    guide="When the user asks how the market is looking, how a stock, index or "
    "bitcoin is doing, or what is moving today, read it from market_wall instead "
    "of answering from memory. Give the gist in two or three sentences: the "
    "overall direction, then what stands out. Round the numbers, never read the "
    "whole list, and say if a market is closed. It only reads the wall; you "
    "cannot add or remove symbols. This is information, not investment advice.",
)
async def market_wall(args, ctx):
    symbol = str(args.get("symbol") or "").strip().upper()
    span = str(args.get("range") or "1D").strip().upper()
    if span not in RANGES:
        return f"Error: range must be one of {', '.join(RANGES)}."
    try:
        board = await _get(ctx, f"/api/board?peek={symbol}:{span}" if symbol and span != "1D" else "/api/board")
        extras = await _get(ctx, "/api/extras")
    except (httpx.HTTPError, ValueError):
        return NOT_RUNNING
    if symbol:
        return _one(symbol, span, board, extras)

    lines = ["Market Wall, live. Percentages are today's change against the previous close."]
    strip = extras.get("strip") or []
    if strip:
        lines.append("Futures and macro: " + "; ".join(
            f"{e['label']} {_price(e['price'])} ({_pct(e.get('change'))})" for e in strip))
    breadth = extras.get("breadth")
    if breadth:
        lines.append(f"Breadth: {breadth['up']} of the {breadth['of']} biggest US stocks are up today, {breadth['down']} are down.")
    sectors = sorted(extras.get("sectors") or [], key=lambda s: s.get("change") or 0, reverse=True)
    if sectors:
        lines.append("Sectors, best to worst: " + ", ".join(f"{s['name']} {_pct(s.get('change'))}" for s in sectors))
    lines.append("Watchlist:")
    lines += ["- " + _tile(dict(t, range="1D" if t.get("range") == "1D" else "")) for t in board.get("tiles", [])]
    for kind, label in (("gainers", "Top gainers"), ("losers", "Top losers"), ("active", "Most active")):
        entries = (extras.get("movers") or {}).get(kind) or []
        if entries:
            lines.append(f"{label}: " + "; ".join(
                f"{e['symbol']} ({(e.get('name') or '')[:28]}) {_pct(e.get('change'))}" for e in entries[:MOVERS]))
    return "\n".join(lines)
