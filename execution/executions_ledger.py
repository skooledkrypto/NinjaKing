"""
Executions Ledger -- ground-truth P&L reconstruction from the complete NT8 fill feed.

WHY THIS EXISTS
---------------
The 2026-07-06 orphaned-position incident exposed a blind spot: the digest's
balance/P&L came entirely from *bot-tracked* trades. When NT8 built and then closed
a 10-lot long from orphaned bracket orders (which the bot never registered), the
digest missed it completely -- it reported the two losing shorts as -$746.50 and
never saw the +$3,565.50 long. Reconciliation looked "OK" only because both numbers
it compared derived from the same incomplete source.

FIX 3 adds an INDEPENDENT ground-truth source: NinjaKingStrategy.cs OnExecutionUpdate
writes EVERY fill (strategy, ghost-flatten, and MANUAL) to
    shared/fills/executions_YYYYMMDD.log
This module parses that ledger and reconstructs true realized P&L via FIFO matching,
per instrument. It is deliberately pure/self-contained (no NT8 dependency) so it is
fully unit-testable and cannot itself drift from reality.

LEDGER LINE FORMAT (written by NinjaKingStrategy.WriteExecutionLedger)
---------------------------------------------------------------------
    executionId|time|instrument|orderName|action|price|qty|marketPosition
Example:
    a1b2|2026-07-06 09:36:28|MNQ|NKTP1|Buy|29837.00|5|Long

action is NT8's OrderAction: Buy / BuyToCover (=+qty), Sell / SellShort (=-qty).
executionId is first so duplicate lines (defensive re-reads) collapse cleanly.
"""

from collections import deque, defaultdict

# Buy-side actions add to position; sell-side actions reduce it.
_BUY_ACTIONS  = {"BUY", "BUYTOCOVER"}
_SELL_ACTIONS = {"SELL", "SELLSHORT"}


def _point_value(instrument):
    """USD per point per contract. Falls back to MNQ if unknown."""
    try:
        from config import MNQ_POINT_VALUE, MES_POINT_VALUE, NQ_POINT_VALUE
        table = {"MNQ": MNQ_POINT_VALUE, "MES": MES_POINT_VALUE, "NQ": NQ_POINT_VALUE}
    except Exception:
        table = {"MNQ": 2.0, "MES": 5.0, "NQ": 20.0}
    return table.get((instrument or "MNQ").upper(), table.get("MNQ", 2.0))


def parse_executions_log(path):
    """
    Parse an executions_YYYYMMDD.log file into a list of fill dicts, in file order,
    de-duplicated by executionId (keeps first occurrence).

    Returns [] if the file is missing or empty. Malformed lines are skipped.
    """
    fills = []
    seen  = set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return []
    except Exception:
        return []

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        if len(parts) < 8:
            continue
        exec_id, ts, inst, order_name, action, price_s, qty_s, market_pos = (
            parts[0].strip(), parts[1].strip(), parts[2].strip(),
            parts[3].strip(), parts[4].strip(), parts[5].strip(),
            parts[6].strip(), parts[7].strip(),
        )
        if exec_id and exec_id in seen:
            continue
        if exec_id:
            seen.add(exec_id)
        try:
            price = float(price_s)
            qty   = int(qty_s)
        except ValueError:
            continue
        if qty <= 0:
            continue

        action_u = action.upper()
        if action_u in _BUY_ACTIONS:
            side = "BUY"
        elif action_u in _SELL_ACTIONS:
            side = "SELL"
        else:
            continue  # unknown action -- cannot place in the ledger

        fills.append({
            "exec_id":     exec_id,
            "time":        ts,
            "instrument":  inst.upper(),
            "order_name":  order_name,
            "action":      action,
            "side":        side,
            "price":       price,
            "qty":         qty,
            "market_pos":  market_pos,
        })
    return fills


def realized_pnl_fifo(fills, point_value):
    """
    Reconstruct realized P&L (USD) for a single instrument from a chronological list
    of fills via FIFO matching. Also returns the residual open position.

    fills: list of dicts with keys side ("BUY"/"SELL"), qty (int>0), price (float),
           already filtered to ONE instrument and in chronological order.

    Returns dict:
      realized_pnl   USD from all closed round-turns
      open_qty       signed remaining position (+long / -short), 0 if flat
      open_avg_price average price of the residual open lots (0.0 if flat)
      buys_qty, sells_qty, n_fills

    Matching rule: a BUY first covers open SHORT lots (FIFO), any remainder opens
    long lots; a SELL first closes open LONG lots (FIFO), any remainder opens short
    lots. This yields exact realized P&L regardless of order interleaving, and is
    robust to a day that does not end flat.
    """
    longs  = deque()   # open long lots  [qty, price]
    shorts = deque()   # open short lots [qty, price]
    realized = 0.0
    buys_qty = sells_qty = 0

    for fill in fills:
        qty   = fill["qty"]
        price = fill["price"]

        if fill["side"] == "BUY":
            buys_qty += qty
            # cover shorts first (short P&L = entry_price - cover_price)
            while qty > 0 and shorts:
                lot = shorts[0]
                m = min(qty, lot[0])
                realized += (lot[1] - price) * m * point_value
                lot[0] -= m
                qty    -= m
                if lot[0] == 0:
                    shorts.popleft()
            if qty > 0:
                longs.append([qty, price])
        else:  # SELL
            sells_qty += qty
            # close longs first (long P&L = sell_price - entry_price)
            while qty > 0 and longs:
                lot = longs[0]
                m = min(qty, lot[0])
                realized += (price - lot[1]) * m * point_value
                lot[0] -= m
                qty    -= m
                if lot[0] == 0:
                    longs.popleft()
            if qty > 0:
                shorts.append([qty, price])

    # Residual open position (at most one side is non-empty)
    open_qty = sum(l[0] for l in longs) - sum(s[0] for s in shorts)
    open_lots = longs if longs else shorts
    tot = sum(l[0] for l in open_lots)
    open_avg = (sum(l[0] * l[1] for l in open_lots) / tot) if tot else 0.0

    return {
        "realized_pnl":   round(realized, 2),
        "open_qty":       open_qty,
        "open_avg_price": round(open_avg, 4),
        "buys_qty":       buys_qty,
        "sells_qty":      sells_qty,
        "n_fills":        len(fills),
    }


def reconstruct_from_log(path):
    """
    Full reconstruction for one executions log file.

    Returns dict:
      by_instrument  {INST: {realized_pnl, open_qty, open_avg_price, ...}}
      total_realized sum of realized_pnl across instruments (USD)
      n_fills        total fills parsed
      fills          the parsed fill list (for detail rendering)
    """
    fills = parse_executions_log(path)
    by_inst_fills = defaultdict(list)
    for fl in fills:
        by_inst_fills[fl["instrument"]].append(fl)

    by_instrument = {}
    total_realized = 0.0
    for inst, inst_fills in by_inst_fills.items():
        pv = _point_value(inst)
        res = realized_pnl_fifo(inst_fills, pv)
        res["point_value"] = pv
        by_instrument[inst] = res
        total_realized += res["realized_pnl"]

    return {
        "by_instrument":  by_instrument,
        "total_realized": round(total_realized, 2),
        "n_fills":        len(fills),
        "fills":          fills,
    }
