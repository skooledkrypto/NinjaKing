"""
edge_decay.py -- is a validated edge DECAYING over calendar time?

The core risk the walk-forward does NOT answer: markets are non-stationary and
crowded mechanical edges fade. "It validated on 2024-2026" is a statement about the
PAST. This tool asks the forward-looking question: over the life of the dataset, is
the edge's per-trade expectancy TRENDING DOWN? A robust-in-aggregate edge can still
be dying in its most recent quarters -- that is exactly what would bleed a live
account before any single-number backtest noticed.

Method (same validated scan_sweep_atr + cost model):
  * Collect every sweep setup chronologically with its timestamp + net PnL.
  * Bucket by CALENDAR QUARTER; report n / WR / PF / expectancy$ / cumulative per bucket.
  * Split baseline (older 60%) vs recent (newer 40%) and compare expectancy + PF.
  * Fit a linear trend to per-quarter expectancy; report slope + recent-vs-baseline.
  * VERDICT: IMPROVING / STABLE / DECAYING / DEAD -- decision support, not autopilot.

This reads history only. It never changes the live bot. Run it whenever you re-export
data (weekly/monthly) to catch decay early. Pair with the live-vs-backtest check in
mcl_reflect once real fills accrue.

Run:  python backtesting/edge_decay.py [SYMBOL ...]   (default MCL)
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.run_multi_instrument import (
    load_symbol, scan_sweep_atr, simulate, ROLL_BARS, INSTRUMENT_SPECS,
)
from backtesting.strategy_research import precompute_indicators


def _collect_setups(symbol):
    """Return a DataFrame of chronological setups: time, pnl, r, win (1/0)."""
    spec = INSTRUMENT_SPECS.get(symbol)
    data = load_symbol(symbol)
    if spec is None or data is None:
        return None, None
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()

    atrs = df["atr14"].values
    rows, last_i = [], -999
    for i in range(200, len(df)):
        if i - last_i < 12:                      # 1h cooldown (matches validation)
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        t = simulate(df, i, sig, spec, float(atrs[i]))
        if not t:
            continue
        rows.append({"time": df.iloc[i]["time"], "pnl": t["pnl"], "r": t["r"],
                     "win": 1 if t["pnl"] > 0 else 0})
        last_i = i
    if not rows:
        return None, data
    out = pd.DataFrame(rows)
    out["time"] = pd.to_datetime(out["time"])
    out["quarter"] = out["time"].dt.to_period("Q").astype(str)
    return out, data


def _agg(pnl):
    pnl = np.asarray(pnl, dtype=float)
    if len(pnl) == 0:
        return dict(n=0, wr=0.0, pf=0.0, exp=0.0, total=0.0)
    wins = pnl[pnl > 0]
    gl = -pnl[pnl <= 0].sum()
    return dict(n=len(pnl), wr=100.0 * len(wins) / len(pnl),
                pf=(wins.sum() / gl) if gl > 0 else float("inf"),
                exp=float(pnl.mean()), total=float(pnl.sum()))


def _pf(v):
    return "inf" if v == float("inf") else "%.2f" % v


def run(symbol):
    setups, data = _collect_setups(symbol)
    if setups is None:
        print("\n=== %s === no setups / no data" % symbol); return

    span = (data["span"][0], data["span"][1])
    print("\n" + "=" * 74)
    print("  EDGE DECAY -- %s   %d setups   %s -> %s" % (symbol, len(setups), span[0], span[1]))
    print("=" * 74)

    # --- per-quarter table ---
    print("  %-9s %5s %6s %6s %9s %10s" % ("QUARTER", "n", "WR%", "PF", "exp$", "cum$"))
    print("  " + "-" * 52)
    q_exps, cum = [], 0.0
    for q, grp in setups.groupby("quarter"):
        a = _agg(grp["pnl"].values)
        cum += a["total"]
        q_exps.append(a["exp"])
        print("  %-9s %5d %5.1f%% %6s %+9.1f %+10.0f"
              % (q, a["n"], a["wr"], _pf(a["pf"]), a["exp"], cum))

    # --- baseline (older 60%) vs recent (newer 40%) ---
    k = int(len(setups) * 0.6)
    base = _agg(setups["pnl"].values[:k])
    recent = _agg(setups["pnl"].values[k:])
    print("  " + "-" * 52)
    print("  BASELINE (older 60%%): n=%d exp=$%+.1f PF=%s WR=%.1f%%"
          % (base["n"], base["exp"], _pf(base["pf"]), base["wr"]))
    print("  RECENT   (newer 40%%): n=%d exp=$%+.1f PF=%s WR=%.1f%%"
          % (recent["n"], recent["exp"], _pf(recent["pf"]), recent["wr"]))

    # --- linear trend of per-quarter expectancy ---
    slope = 0.0
    if len(q_exps) >= 4:
        x = np.arange(len(q_exps))
        slope = float(np.polyfit(x, np.asarray(q_exps), 1)[0])   # $ expectancy change per quarter
    print("  per-quarter expectancy slope: $%+.2f / quarter" % slope)

    # --- verdict ---
    drop = recent["exp"] - base["exp"]
    if recent["exp"] <= 0 and recent["total"] <= 0:
        verdict = "DEAD/NEGATIVE in the recent window -- STOP and re-validate before trading live."
    elif drop < 0 and (base["exp"] > 0 and recent["exp"] < 0.5 * base["exp"]) and slope < 0:
        verdict = "DECAYING -- recent expectancy well below baseline and trending down. Investigate."
    elif abs(drop) <= 0.5 * max(1e-9, abs(base["exp"])) and recent["exp"] > 0:
        verdict = "STABLE -- recent in line with baseline, still positive."
    elif recent["exp"] > base["exp"]:
        verdict = "IMPROVING -- recent expectancy above baseline."
    else:
        verdict = "SOFTENING -- recent below baseline but not yet broken. Watch closely."
    print("  VERDICT: %s" % verdict)


def main():
    print("=" * 74)
    print("  EDGE DECAY MONITOR -- calendar-time expectancy trend (non-stationarity check)")
    print("  A validated edge can still be dying in its recent quarters. Re-run on re-export.")
    print("=" * 74)
    for s in (sys.argv[1:] or ["MCL"]):
        try:
            run(s)
        except Exception as e:
            import traceback; print("  %s ERROR: %s" % (s, e)); traceback.print_exc()


if __name__ == "__main__":
    main()
