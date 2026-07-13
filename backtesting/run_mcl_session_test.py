"""
run_mcl_session_test.py -- Is the AFTERNOON kill zone additive for the validated
MCL sweep edge? And which sessions actually carry the edge?

Why: run_mcl (live) gates entries on data.session_filter.is_in_kill_zone, where
AFTERNOON (13:30-15:30 ET) is currently DISABLED -- but the walk-forward-validated
MCL edge (scan_sweep_atr) used strategy_research.KILL_ZONES which INCLUDES afternoon.
So live is more restrictive than the backtest. This script settles whether turning
afternoon ON is worth it, on the SAME harness that validated MCL -- no live change.

Method: run the exact scan_sweep_atr + simulate loop from run_multi_instrument on the
full MCL dataset, twice:
  (A) ALL zones incl. afternoon  (the validated baseline)
  (B) NO afternoon               (what live currently trades)
Then a per-session breakdown of run (A) so afternoon's STANDALONE contribution is
visible. IS/OOS split reported for both so we don't over-fit to one regime. To remove
afternoon we recompute the df["is_kill_zone"] column from a custom zone set, so the
12-bar entry cooldown recomputes honestly (not just dropping afternoon trades).

Run:  python backtesting/run_mcl_session_test.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.run_multi_instrument import (
    load_symbol, scan_sweep_atr, simulate, ROLL_BARS, INSTRUMENT_SPECS,
)
from backtesting.strategy_research import precompute_indicators, is_oos_split

# Kill-zone windows in ET minutes-from-midnight (mirror strategy_research.KILL_ZONES).
ZONES = {
    "LONDON":    (3 * 60,        5 * 60),
    "PRE_NY":    (6 * 60 + 30,   9 * 60 + 30),
    "NY_OPEN":   (9 * 60 + 30,  11 * 60 + 30),
    "AFTERNOON": (13 * 60 + 30, 15 * 60 + 30),
}
ALL_ZONES     = list(ZONES.keys())
NO_AFTERNOON  = ["LONDON", "PRE_NY", "NY_OPEN"]


def _session_of(minute):
    for name, (s, e) in ZONES.items():
        if s <= minute < e:
            return name
    return "OUTSIDE"


def _set_zones(df, zone_names):
    """Overwrite df['is_kill_zone'] to only the given sessions (from et_minute)."""
    wins = [ZONES[z] for z in zone_names]
    df["is_kill_zone"] = df["et_minute"].map(lambda m: any(s <= m < e for s, e in wins))
    return df


def _run(df, spec, a, b):
    """Replay scan_sweep_atr + simulate over [a,b); tag each trade's session. Mirrors
    run_multi_instrument._run: warmup>=200, 12-bar (1h) cooldown between entries."""
    trades, last_i = [], -999
    for i in range(max(a, 200), b):
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig:
            continue
        t = simulate(df, i, sig, spec, float(df.iloc[i]["atr14"]))
        if t:
            t["session"] = _session_of(int(df.iloc[i]["et_minute"]))
            t["direction"] = sig["direction"]
            trades.append(t)
            last_i = i
    return trades


def _stats(trades, months):
    if not trades:
        return dict(n=0, wr=0.0, pf=0.0, avg_r=0.0, total=0.0, per_mo=0.0)
    wins = [t for t in trades if t["pnl"] > 0]
    gp = sum(t["pnl"] for t in wins)
    gl = -sum(t["pnl"] for t in trades if t["pnl"] <= 0)
    return dict(
        n=len(trades),
        wr=100.0 * len(wins) / len(trades),
        pf=(gp / gl) if gl > 0 else float("inf"),
        avg_r=sum(t["r"] for t in trades) / len(trades),
        total=sum(t["pnl"] for t in trades),
        per_mo=len(trades) / max(months, 0.1),
    )


def _fmt(tag, s):
    pf = "inf" if s["pf"] == float("inf") else "%.2f" % s["pf"]
    print("    %-14s n=%-4d t/mo=%-4.1f WR=%4.1f%% PF=%-5s avgR=%+.2f  $%+.0f"
          % (tag, s["n"], s["per_mo"], s["wr"], pf, s["avg_r"], s["total"]))


def main():
    spec = INSTRUMENT_SPECS["MCL"]
    data = load_symbol("MCL")
    if data is None:
        print("MCL: no data files found in backtesting/"); return

    print("=" * 74)
    print("  MCL SESSION TEST -- is AFTERNOON additive?  (validated scan_sweep_atr)")
    print("  data: %d files, %s -> %s" % (data["n_files"], data["span"][0], data["span"][1]))
    print("=" * 74)

    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    _, is_end, oos_start, n = is_oos_split(df)

    bars_per_month = 22 * 24 * 12
    is_mo  = is_end / bars_per_month
    oos_mo = (n - oos_start) / bars_per_month
    full_mo = n / bars_per_month

    # --- (A) ALL zones incl. afternoon -- validated baseline ---
    _set_zones(df, ALL_ZONES)
    a_full = _run(df, spec, 0, n)
    print("\n  (A) ALL ZONES  (incl. afternoon = the validated baseline)")
    _fmt("IS",  _stats(_run(df, spec, 0, is_end), is_mo))
    _fmt("OOS", _stats(_run(df, spec, oos_start, n), oos_mo))
    _fmt("FULL", _stats(a_full, full_mo))

    # Per-session breakdown of the baseline run
    print("\n  PER-SESSION (run A, full period):")
    for sess in ALL_ZONES:
        grp = [t for t in a_full if t["session"] == sess]
        _fmt(sess, _stats(grp, full_mo))

    # --- (B) NO afternoon -- what live currently trades ---
    _set_zones(df, NO_AFTERNOON)
    b_full = _run(df, spec, 0, n)
    print("\n  (B) NO AFTERNOON  (what live currently trades)")
    _fmt("IS",  _stats(_run(df, spec, 0, is_end), is_mo))
    _fmt("OOS", _stats(_run(df, spec, oos_start, n), oos_mo))
    _fmt("FULL", _stats(b_full, full_mo))

    # --- verdict: afternoon's marginal contribution ---
    aft = [t for t in a_full if t["session"] == "AFTERNOON"]
    aft_s = _stats(aft, full_mo)
    a_s, b_s = _stats(a_full, full_mo), _stats(b_full, full_mo)
    print("\n" + "-" * 74)
    print("  AFTERNOON MARGINAL CONTRIBUTION (full period):")
    print("    afternoon trades: %d  ($%+.0f, PF %s, avgR %+.2f, WR %.1f%%)"
          % (aft_s["n"], aft_s["total"],
             "inf" if aft_s["pf"] == float("inf") else "%.2f" % aft_s["pf"],
             aft_s["avg_r"], aft_s["wr"]))
    print("    ALL zones : $%+.0f over %d trades (%.1f/mo)" % (a_s["total"], a_s["n"], a_s["per_mo"]))
    print("    NO afternn: $%+.0f over %d trades (%.1f/mo)" % (b_s["total"], b_s["n"], b_s["per_mo"]))
    print("    delta from adding afternoon: $%+.0f, %+d trades" % (a_s["total"] - b_s["total"], a_s["n"] - b_s["n"]))

    additive = (aft_s["n"] >= 10 and aft_s["total"] > 0 and aft_s["pf"] > 1.0
                and a_s["total"] >= b_s["total"])
    print("\n  VERDICT: %s" % (
        "AFTERNOON IS ADDITIVE -- worth enabling in live (align session_filter to "
        "the validated KILL_ZONES). Confirm no FOMC/EIA event-gate conflict first."
        if additive else
        "AFTERNOON NOT clearly additive -- keep it OFF live; the conservative gate is correct."))
    print("=" * 74)


if __name__ == "__main__":
    main()
