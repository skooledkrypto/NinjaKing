"""
databento_futures.py -- historical CME futures for research, with HARD cost guards.

Databento bills each historical pull against the account's credit ($125 free). This
adapter makes overspending structurally hard:
  * estimate_cost() is a FREE metadata query -- we price every pull BEFORE downloading.
  * A persistent spend LEDGER (backtesting/.cache/databento_spend.json) tracks cumulative
    real spend. load_futures REFUSES a pull that would push cumulative spend over
    config.DATABENTO_BUDGET_USD (default $100, a $25 buffer under the $125 credit).
  * Every pull is CACHED to disk, so we never pay twice for the same data.

Data path mirrors the validated MCL pipeline exactly: pull ohlcv-1m (continuous front
month, .c.0), convert UTC -> ET-naive, then _resample_nt8 -> M5/H1/H4. So futures pulled
here are processed identically to the NT8 exports the edge was validated on.

Public:
  estimate_cost(root, start, end)                 -> USD (free, no credit used)
  estimate_basket(roots, start, end)              -> {root: usd}, total
  load_futures(root, start, end, force=False)     -> dict like load_symbol, or None
  spend_report()                                  -> (spent_usd, budget_usd, remaining)

CLI:  python data/databento_futures.py estimate CL ZS ZN ...   # price a basket, no pull
      python data/databento_futures.py pull CL ZS ZN ...        # pull (guarded) + cache

ASCII only, os.path, heavy comments (Connor is learning).
"""
import os
import sys
import json
import time

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from backtesting.backtest_engine import _resample_nt8

_DATASET = "GLBX.MDP3"          # CME Globex MDP 3.0 (all CME futures)
_SCHEMA  = "ohlcv-1m"           # cheapest schema that gives us 1-minute bars
_CACHE   = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "backtesting", ".cache")
_LEDGER  = os.path.join(_CACHE, "databento_spend.json")


def _client():
    import databento as db
    key = config.DATABENTO_API_KEY
    if not key:
        raise RuntimeError("DATABENTO_API_KEY not set (put it in .env)")
    return db.Historical(key)


# Roll rule per root. Default 'c' (calendar/OI roll) works when the front month IS the
# liquid one (energy, grains, indices, rates). METALS concentrate liquidity in specific
# months, so their .c.0 maps to an illiquid series (sparse data) -- they need 'v' (volume
# roll = follow the most-traded contract). Add any instrument here whose .c.0 came back sparse.
_ROLL = {"GC": "v", "SI": "v", "HG": "v", "MGC": "v", "SIL": "v"}


def _sym(root):
    """Continuous symbol for a root (CL -> CL.c.0, GC -> GC.v.0)."""
    r = root.upper()
    return "%s.%s.0" % (r, _ROLL.get(r, "c"))


def _raw_cache(root):
    return os.path.join(_CACHE, "dbn_%s_1m.csv" % root.upper())


def _chunk_ranges(start, end, days=120):
    """Yield (start, end) date-string chunks so no single request is too large to stream."""
    s = pd.Timestamp(start); e = pd.Timestamp(end)
    step = pd.Timedelta(days=days)
    cur = s
    while cur < e:
        nxt = min(cur + step, e)
        yield cur.strftime("%Y-%m-%d"), nxt.strftime("%Y-%m-%d")
        cur = nxt


def _get_range_retry(client, root, cs, ce, tries=4):
    """One chunk pull with retries on transient server errors (504 etc.). Returns a
    reset-index DataFrame or None. Cost is per-request but chunks sum to the estimate."""
    for attempt in range(tries):
        try:
            data = client.timeseries.get_range(
                dataset=_DATASET, symbols=[_sym(root)], schema=_SCHEMA,
                start=cs, end=ce, stype_in="continuous")
            df = data.to_df()
            return df.reset_index() if df is not None and len(df) else None
        except Exception as e:
            wait = 2 * (attempt + 1)
            if attempt < tries - 1:
                print("    %s %s..%s retry %d/%d after %ds (%s)"
                      % (root, cs, ce, attempt + 1, tries - 1, wait, str(e)[:60]))
                time.sleep(wait)
            else:
                print("    %s %s..%s FAILED after %d tries: %s" % (root, cs, ce, tries, str(e)[:80]))
                raise
    return None


# --------------------------------------------------------------------------
# SPEND LEDGER (persistent, the hard budget guard)
# --------------------------------------------------------------------------
def _load_ledger():
    if os.path.exists(_LEDGER):
        try:
            with open(_LEDGER, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"spent": 0.0, "pulls": []}


def _save_ledger(led):
    os.makedirs(_CACHE, exist_ok=True)
    with open(_LEDGER, "w", encoding="utf-8") as f:
        json.dump(led, f, indent=2)


def spend_report():
    led = _load_ledger()
    spent = float(led.get("spent", 0.0))
    budget = float(config.DATABENTO_BUDGET_USD)
    return spent, budget, max(0.0, budget - spent)


# --------------------------------------------------------------------------
# COST ESTIMATION (free metadata queries)
# --------------------------------------------------------------------------
def estimate_cost(root, start, end):
    """USD cost of pulling this root's ohlcv-1m over [start,end]. FREE (no credit used)."""
    c = _client()
    return float(c.metadata.get_cost(
        dataset=_DATASET, symbols=[_sym(root)], schema=_SCHEMA,
        start=start, end=end, stype_in="continuous"))


def estimate_basket(roots, start, end):
    out = {}
    for r in roots:
        try:
            out[r] = estimate_cost(r, start, end)
        except Exception as e:
            out[r] = None
            print("  estimate %s failed: %s" % (r, str(e)[:120]))
    total = sum(v for v in out.values() if v is not None)
    return out, total


# --------------------------------------------------------------------------
# PULL (guarded) + CACHE + resample to the harness format
# --------------------------------------------------------------------------
def _pull_raw_1m(root, start, end, force):
    """Return an ET-naive 1-minute OHLCV DataFrame for root, from cache or Databento.
    A network pull is COST-GUARDED against the ledger + budget. Returns (df, cost_charged)."""
    path = _raw_cache(root)
    if os.path.exists(path) and not force:
        df = pd.read_csv(path)
        df["time"] = pd.to_datetime(df["time"])
        return df, 0.0

    # Price it first, then enforce the budget BEFORE spending a cent.
    cost = estimate_cost(root, start, end)
    spent, budget, remaining = spend_report()
    if spent + cost > budget:
        print("  REFUSED %s: would cost $%.2f, spent $%.2f, budget $%.2f (remaining $%.2f)."
              % (root, cost, spent, budget, remaining))
        return None, 0.0

    print("  pulling %s (est $%.2f, remaining after = $%.2f)..."
          % (root, cost, remaining - cost))
    # Pull in ~120-day CHUNKS: a single 2.5yr 1-minute request 504s (too large for the
    # streaming endpoint). Chunk + retry, then concat. Same total cost as one request.
    c = _client()
    frames = []
    for cs, ce in _chunk_ranges(start, end, days=120):
        dchunk = _get_range_retry(c, root, cs, ce)
        if dchunk is not None and len(dchunk) > 0:
            frames.append(dchunk)
    if not frames:
        return None, 0.0
    df = pd.concat(frames, ignore_index=True)
    tcol = "ts_event" if "ts_event" in df.columns else df.columns[0]
    # UTC -> ET-naive (so _resample_nt8's ET localize + kill-zone/VWAP logic line up).
    df["time"] = (pd.to_datetime(df[tcol], utc=True)
                    .dt.tz_convert("America/New_York").dt.tz_localize(None))
    df = df[["time", "open", "high", "low", "close", "volume"]]
    df = df.sort_values("time").drop_duplicates(subset=["time"]).reset_index(drop=True)
    df.to_csv(path, index=False)

    # Record the real spend.
    led = _load_ledger()
    led["spent"] = float(led.get("spent", 0.0)) + cost
    led.setdefault("pulls", []).append(
        {"root": root, "start": start, "end": end, "cost": round(cost, 4), "bars": len(df)})
    _save_ledger(led)
    return df, cost


def load_futures(root, start="2024-01-01", end="2026-07-10", force=False):
    """Return {df_m5, df_h1, df_h4, n_files, span} for a futures root (e.g. 'CL'),
    matching run_multi_instrument.load_symbol. Cost-guarded; None if refused/empty."""
    df1m, _ = _pull_raw_1m(root, start, end, force)
    if df1m is None or df1m.empty:
        return None
    return {
        "df_m5": _resample_nt8(df1m, "5min"),
        "df_h1": _resample_nt8(df1m, "1h"),
        "df_h4": _resample_nt8(df1m, "4h"),
        "n_files": 1,
        "span": (str(df1m["time"].iloc[0])[:10], str(df1m["time"].iloc[-1])[:10]),
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main():
    args = sys.argv[1:]
    mode = args[0] if args else "estimate"
    roots = args[1:] or ["CL", "ZS", "ZN"]
    start, end = "2024-01-01", "2026-07-10"

    spent, budget, remaining = spend_report()
    print("Databento ledger: spent $%.2f / budget $%.2f (remaining $%.2f)"
          % (spent, budget, remaining))

    if mode == "estimate":
        est, total = estimate_basket(roots, start, end)
        print("\nCost estimate (ohlcv-1m, %s -> %s, continuous front month):" % (start, end))
        for r in roots:
            v = est.get(r)
            print("  %-5s $%s" % (r, "%.4f" % v if v is not None else "ERR"))
        print("  " + "-" * 22)
        print("  TOTAL $%.2f   (would leave $%.2f of budget)" % (total, remaining - total))
        print("\nRun `pull` to download (guarded). Nothing was charged by this estimate.")
    elif mode == "pull":
        for r in roots:
            try:
                d = load_futures(r, start, end)
                if d:
                    print("  %-5s M5=%d H1=%d H4=%d span=%s"
                          % (r, len(d["df_m5"]), len(d["df_h1"]), len(d["df_h4"]), d["span"]))
            except Exception as e:
                print("  %-5s pull failed (skipped): %s" % (r, str(e)[:100]))
        spent, budget, remaining = spend_report()
        print("\nDatabento ledger now: spent $%.2f / budget $%.2f (remaining $%.2f)"
              % (spent, budget, remaining))
    else:
        print("usage: python data/databento_futures.py [estimate|pull] SYM ...")


if __name__ == "__main__":
    main()
