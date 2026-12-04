"""!wallet ADDRESS: one public Bitcoin or Ethereum (EVM) address from block
explorers, no key needed: mempool.space for Bitcoin, Blockscout for Ethereum.
Balance, totals, transaction count and the latest transactions. Who owns an
address is not recorded on-chain, and this never guesses."""
import asyncio
import hashlib
import re
from datetime import datetime, timezone
from decimal import Decimal

from .common import LookupError_, clean, failure, get_json, lines_text, one_word, rows

MEMPOOL = "https://mempool.space/api/address/{}"
BLOCKSCOUT = "https://eth.blockscout.com/api/v2/addresses/{}"
USAGE = ("Use `!wallet ADDRESS` with one Bitcoin address (1..., 3..., bc1...) or Ethereum address (0x + 40 hex), "
         "like `!wallet bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq`.")
OWNER = "Who owns an address is not recorded on-chain."
BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
LEGACY = re.compile(r"[13][1-9A-HJ-NP-Za-km-z]{25,34}")
BECH32 = re.compile(r"bc1[02-9ac-hj-np-z]{8,87}")
BECH32_CHARS = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
ETH = re.compile(r"0x[0-9a-fA-F]{40}")
SHOWN_TXS = 5


def base58check_ok(address):
    """True when a base58 address decodes to 25 bytes with a matching checksum."""
    number = 0
    for ch in address:
        number = number * 58 + BASE58.index(ch)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    raw = b"\0" * (len(address) - len(address.lstrip("1"))) + raw
    if len(raw) != 25:
        return False
    return hashlib.sha256(hashlib.sha256(raw[:-4]).digest()).digest()[:4] == raw[-4:]


def bech32_ok(address):
    """True when a bc1 address has a valid bech32 (v0) or bech32m (v1+) checksum."""
    data = [BECH32_CHARS.index(ch) for ch in address[3:]]
    values = [3, 3, 0, 2, 3] + data      # the expanded "bc" prefix
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i, g in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            if (top >> i) & 1:
                chk ^= g
    return chk == (1 if data[0] == 0 else 0x2BC830A3)


def normalize(text):
    """('btc' | 'eth', address)."""
    word = one_word(text, USAGE)
    word = re.sub(r"^(bitcoin|ethereum):", "", word, flags=re.I).split("?")[0]
    if ETH.fullmatch(word):
        return "eth", word
    if word.lower().startswith("bc1"):
        lower = word.lower()
        if (word != lower and word != word.upper()) or not BECH32.fullmatch(lower) or not bech32_ok(lower):
            raise LookupError_("That bc1 address does not pass its checksum; it may be mistyped. " + USAGE)
        return "btc", lower
    if LEGACY.fullmatch(word):
        if not base58check_ok(word):
            raise LookupError_("That Bitcoin address does not pass its checksum; it may be mistyped. " + USAGE)
        return "btc", word
    raise LookupError_("That is not a Bitcoin or Ethereum address. " + USAGE)


def coins(amount, decimals):
    try:
        value = Decimal(int(amount)) / (Decimal(10) ** decimals)
    except (TypeError, ValueError, ArithmeticError):
        return "?"
    text = f"{value:,.8f}".rstrip("0").rstrip(".")
    return text or "0"


def when(seconds):
    try:
        return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        return ""


def short(txid):
    txid = clean(txid, 100)
    return f"{txid[:10]}...{txid[-6:]}" if len(txid) > 20 else txid


# Bitcoin

async def bitcoin(address):
    info = await get_json(MEMPOOL.format(address), missing=None)
    if not isinstance(info, dict):
        return lines_text([f"Bitcoin address {address}: mempool.space has no record of it.", OWNER,
                           "Source: mempool.space."])
    try:
        txs = await get_json(MEMPOOL.format(address) + "/txs", missing=[])
    except (LookupError_, OSError, asyncio.TimeoutError):
        txs = None
    chain, pool = info.get("chain_stats") or {}, info.get("mempool_stats") or {}

    def total(field):
        return int(chain.get(field) or 0) + int(pool.get(field) or 0)

    funded, spent, count = total("funded_txo_sum"), total("spent_txo_sum"), total("tx_count")
    lines = [f"Bitcoin address {address}"]
    if not count:
        lines.append("No transactions: this address has never been used.")
    else:
        lines += rows([("Balance", f"{coins(funded - spent, 8)} BTC"),
                       ("Received", f"{coins(funded, 8)} BTC"), ("Sent", f"{coins(spent, 8)} BTC"),
                       ("Transactions", f"{count:,}" + (f" ({int(pool.get('tx_count') or 0)} unconfirmed)"
                                                        if pool.get("tx_count") else ""))])
        txs = [t for t in txs or [] if isinstance(t, dict)] if txs is not None else None
        if txs:
            confirmed = [t for t in txs if (t.get("status") or {}).get("confirmed")]
            if confirmed:
                lines.append(f"Last activity: {when(confirmed[0]['status'].get('block_time'))}")
            if len(txs) >= count and confirmed:
                lines.append(f"First activity: {when(confirmed[-1]['status'].get('block_time'))}")
            else:
                lines.append("First activity: unknown (too many transactions to page back here)")
            lines.append("Latest transactions:")
            for t in txs[:SHOWN_TXS]:
                status = t.get("status") or {}
                lines.append(f"- {short(t.get('txid'))} " + (when(status.get("block_time")) if status.get("confirmed")
                                                              else "unconfirmed"))
        elif txs is None:
            lines.append("Latest transactions: could not be read just now.")
    lines.append(OWNER)
    lines.append("Source: mempool.space.")
    return lines_text(lines)


# Ethereum

async def ethereum(address):
    base = BLOCKSCOUT.format(address)

    async def quiet(url, fallback):
        try:
            return await get_json(url, missing=fallback)
        except (LookupError_, OSError, asyncio.TimeoutError):
            return False      # could not be read, unlike missing

    info, counters, txs = await asyncio.gather(quiet(base, {}), quiet(base + "/counters", {}),
                                               quiet(base + "/transactions", {}))
    if info is False and counters is False:
        raise LookupError_("Blockscout could not be reached just now.")
    info = info if isinstance(info, dict) else {}
    counters = counters if isinstance(counters, dict) else {}
    items = [t for t in (txs or {}).get("items") or [] if isinstance(t, dict)] if isinstance(txs, dict) else []
    count = int(counters.get("transactions_count") or 0)
    tokens = int(counters.get("token_transfers_count") or 0)
    lines = [f"Ethereum address {address}"]
    if not info and not count and not items:
        lines.append("Blockscout has no activity for this address on Ethereum mainnet.")
    else:
        ens = info.get("ens_domain_name")
        tags = [clean(t.get("display_name") or t.get("label"), 60) for t in info.get("public_tags") or []
                if isinstance(t, dict)]
        lines += rows([("Balance", f"{coins(info['coin_balance'], 18)} ETH" if info.get("coin_balance") is not None
                        else "could not be read just now"),
                       ("Type", "regular account with EIP-7702 delegated code" if info.get("proxy_type") == "eip7702"
                        else "contract" if info.get("is_contract") else "regular account" if info else ""),
                       ("Name", info.get("name")), ("ENS", ens), ("Public tags", ", ".join(t for t in tags if t)),
                       ("Flagged as scam", "yes" if info.get("is_scam") else ""),
                       ("Transactions", f"{count:,}" if counters else ""),
                       ("Token transfers", f"{tokens:,}" if counters else "")])
        if items:
            lines.append(f"Last activity: {clean(items[0].get('timestamp'))[:16].replace('T', ' ')} UTC")
            if count and len(items) >= count:
                lines.append(f"First activity: {clean(items[-1].get('timestamp'))[:16].replace('T', ' ')} UTC")
            else:
                lines.append("First activity: unknown (too many transactions to page back here)")
            lines.append("Latest transactions:")
            for t in items[:SHOWN_TXS]:
                sender = str((t.get("from") or {}).get("hash") or "").lower()
                direction = "out" if sender == address.lower() else "in"
                lines.append(f"- {short(t.get('hash'))} {clean(t.get('timestamp'))[:10]} {direction} "
                             f"{coins(t.get('value') or 0, 18)} ETH" +
                             ("" if t.get("status") in (None, "ok") else " (failed)"))
    lines.append(OWNER)
    lines.append("Source: Blockscout (eth.blockscout.com).")
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        chain, address = normalize(text)
        return await (bitcoin(address) if chain == "btc" else ethereum(address))
    except Exception as e:
        return failure("The wallet lookup", e)
