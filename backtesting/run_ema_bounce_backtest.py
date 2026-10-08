"""
NinjaKing Combined Backtest: Sweep + EMA Bounce
Runs the full 16-month NT8 dataset with both strategies active.
Reports per-strategy and combined metrics, including LONG/SHORT direction
breakdown for EMA bounce and research-projection comparison.

Usage:
  python backtesting/run_ema_bounce_backtest.py
"""

import os
import sys
import logging
from collections import defaultdict

logging.basicConfig(level=logging.WARNING,
                    format="%(asctime)s [%(levelname)s] -- %(message)s")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)


def _compute(trades, label=""):
    if not trades:
        return {"label": label, "n": 0, "wr": 0.0, "pf": 0.0, "total_pnl": 0.0,
                "avg_pnl": 0.0, "wins": 0, "losses": 0}
    wins    = sum(1 for t in trades if t["pnl_dollars"] > 0)
    losses  = sum(1 for t in trades if t["pnl_dollars"] <= 0)
    gross_w = sum(t["pnl_dollars"] for t in trades if t["pnl_dollars"] > 0)
    gross_l = abs(sum(t["pnl_dollars"] for t in trades if t["pnl_dollars"] < 0))
    n       = len(trades)
    wr      = wins / n * 100 if n else 0.0
    pf      = (gross_w / gross_l) if gross_l > 0 else 9999.0
    total   = sum(t["pnl_dollars"] for t in trades)
    return {
        "label":     label,
        "n":         n,
        "wr":        wr,
        "pf":        pf,
        "total_pnl": total,
        "avg_pnl":   total / n if n else 0.0,
        "wins":      wins,
        "losses":    losses,
        "gross_win": gross_w,
        "gross_loss": gross_l,
    }


def _print_stats(s, months):
    wr_s  = "%.1f%%" % s["wr"]
    pf_s  = "N/A" if s["pf"] >= 9999 else "%.2f" % s["pf"]
    print("  %-26s  %4d trades  %6s  PF %-6s  $%+9.0f  %.1f/mo" % (
        s["label"], s["n"], wr_s, pf_s, s["total_pnl"], s["n"] / max(months, 1)))


def run():
    from backtesting.backtest_engine import NinjaKingBacktester, load_nt8_export
    import pandas as pd

    folder = os.path.join(PROJECT_ROOT, "backtesting")

    print("")
    print("  NinjaKing Combined Backtest  --  Sweep + EMA Bounce (direction-fixed)")
    print("  " + "=" * 70)

    try:
        data = load_nt8_export(folder)
    except FileNotFoundError as e:
        print("  FAILED: %s" % e)
        return

    df_m5 = data["df_m5"]
    df_h1 = data["df_h1"]
    df_h4 = data["df_h4"]

    start  = df_m5["time"].min()
    end    = df_m5["time"].max()
    months = max(1, (pd.to_datetime(end) - pd.to_datetime(start)).days / 30.44)

    print("")
    print("  Data: M5=%d bars  H1=%d bars  H4=%d bars" % (len(df_m5), len(df_h1), len(df_h4)))
    print("  Period: %s to %s  (%.1f months)" % (
        str(start)[:10], str(end)[:10], months))

    # ── RUN 1: SWEEP ONLY (baseline) ──────────────────────────────────────────
    print("")
    print("  --- Run 1: Sweep-only (threshold=90, disable_mffu=True) ---")
    bt_sweep = NinjaKingBacktester(
        start_date=start, end_date=end,
        starting_balance=50000, min_confluence=90,
        disable_mffu=True, include_ema_bounce=False,
    )
    bt_sweep.df_m5 = df_m5.copy()
    bt_sweep.df_h1 = df_h1.copy()
    bt_sweep.df_h4 = df_h4.copy()
    bt_sweep.start_date = pd.to_datetime(start)
    bt_sweep.end_date   = pd.to_datetime(end)
    bt_sweep.run()
    sweep_trades = [t for t in bt_sweep.trades if t.get("signal_source", "SWEEP") == "SWEEP"]

    # ── RUN 2: COMBINED ───────────────────────────────────────────────────────
    print("")
    print("  --- Run 2: Combined (Sweep + EMA Bounce, disable_mffu=True) ---")
    bt_comb = NinjaKingBacktester(
        start_date=start, end_date=end,
        starting_balance=50000, min_confluence=90,
        disable_mffu=True, include_ema_bounce=True,
    )
    bt_comb.df_m5 = df_m5.copy()
    bt_comb.df_h1 = df_h1.copy()
    bt_comb.df_h4 = df_h4.copy()
    bt_comb.start_date = pd.to_datetime(start)
    bt_comb.end_date   = pd.to_datetime(end)
    bt_comb.run()

    all_trades = bt_comb.trades
    comb_sweep = [t for t in all_trades if t.get("signal_source", "SWEEP") == "SWEEP"]
    comb_eb    = [t for t in all_trades if t.get("signal_source") == "EMA_BOUNCE"]
    eb_long    = [t for t in comb_eb if t.get("direction") == "LONG"]
    eb_short   = [t for t in comb_eb if t.get("direction") == "SHORT"]

    # ── MAIN RESULTS TABLE ────────────────────────────────────────────────────
    s_sweep_only = _compute(sweep_trades, "Sweep-only")
    s_comb_sweep = _compute(comb_sweep,   "Combined: SWEEP")
    s_comb_eb    = _compute(comb_eb,      "Combined: EMA_BOUNCE")
    s_combined   = _compute(all_trades,   "Combined: TOTAL")

    print("")
    print("  " + "=" * 78)
    print("  BACKTEST RESULTS  (%s to %s,  %.1f months)" % (
        str(start)[:10], str(end)[:10], months))
    print("  " + "=" * 78)
    print("")
    print("  %-26s  %6s  %6s  %8s  %10s  %8s" % (
        "Strategy", "Trades", "WR", "PF", "Total $", "Trades/Mo"))
    print("  " + "-" * 78)

    for s in [s_sweep_only, s_comb_sweep, s_comb_eb, s_combined]:
        _print_stats(s, months)

    # Sweep stability proof: Combined SWEEP should match Sweep-only within rounding
    sweep_delta_n   = abs(s_comb_sweep["n"]   - s_sweep_only["n"])
    sweep_delta_wr  = abs(s_comb_sweep["wr"]  - s_sweep_only["wr"])
    sweep_delta_pf  = abs(s_comb_sweep["pf"]  - s_sweep_only["pf"])  if s_sweep_only["pf"] < 9999 else 0
    sweep_unchanged = (sweep_delta_n == 0 and sweep_delta_wr < 0.2 and sweep_delta_pf < 0.2)
    print("")
    print("  Sweep unchanged check: %s  (delta: %d trades, %.2f%% WR, %.2f PF)" % (
        "PASS -- fix was surgical" if sweep_unchanged else "WARN -- investigate",
        sweep_delta_n, sweep_delta_wr, sweep_delta_pf))

    # ── EMA BOUNCE DIRECTION BREAKDOWN ────────────────────────────────────────
    s_eb_long  = _compute(eb_long,  "EMA_BOUNCE LONG")
    s_eb_short = _compute(eb_short, "EMA_BOUNCE SHORT")

    print("")
    print("  " + "=" * 78)
    print("  EMA BOUNCE: LONG vs SHORT BREAKDOWN")
    print("  " + "=" * 78)
    print("")
    print("  %-26s  %6s  %6s  %8s  %10s  %8s" % (
        "Direction", "Trades", "WR", "PF", "Total $", "Trades/Mo"))
    print("  " + "-" * 78)
    _print_stats(s_eb_long,  months)
    _print_stats(s_eb_short, months)

    # ── RESEARCH PROJECTION COMPARISON ────────────────────────────────────────
    PROJ_UNGATED = 77.3
    PROJ_GATED   = 80.2

    print("")
    print("  " + "=" * 78)
    print("  EMA BOUNCE WR vs RESEARCH PROJECTIONS  (proxy-gated AI simulation)")
    print("  " + "=" * 78)
    print("")
    actual_wr = s_comb_eb["wr"]
    diff_ungated = actual_wr - PROJ_UNGATED
    diff_gated   = actual_wr - PROJ_GATED
    print("  Research projected (ungated):  %.1f%%" % PROJ_UNGATED)
    print("  Research projected (AI-gated): %.1f%%" % PROJ_GATED)
    print("  Corrected backtest (AI-proxy): %.1f%%   delta vs ungated: %+.1f%%   delta vs gated: %+.1f%%" % (
        actual_wr, diff_ungated, diff_gated))
    if actual_wr >= PROJ_UNGATED:
        verdict = "WITHIN RANGE -- corrected WR meets ungated projection"
    elif actual_wr >= PROJ_UNGATED - 5.0:
        verdict = "CLOSE -- within 5pts of ungated projection"
    elif actual_wr >= 65.0:
        verdict = "BELOW PROJECTION -- still profitable but weaker than researched"
    else:
        verdict = "WELL BELOW PROJECTION -- reassess setup before deployment"
    print("  Verdict: %s" % verdict)

    # Long/short vs projection
    print("")
    print("  LONG  WR: %.1f%%  (%d trades)" % (s_eb_long["wr"],  s_eb_long["n"]))
    print("  SHORT WR: %.1f%%  (%d trades)" % (s_eb_short["wr"], s_eb_short["n"]))
    if s_eb_long["n"] > 0 and s_eb_short["n"] > 0:
        long_short_gap = abs(s_eb_long["wr"] - s_eb_short["wr"])
        if long_short_gap > 15:
            print("  WARNING: %.0fpt gap between LONG and SHORT WR -- directional asymmetry is significant" % long_short_gap)
        else:
            print("  LONG/SHORT gap: %.0fpts -- both directions viable" % long_short_gap)

    # ── MONTHLY P&L WITH EB BREAKDOWN ────────────────────────────────────────
    print("")
    print("  " + "=" * 78)
    print("  MONTHLY P&L  (combined system, corrected)")
    print("  " + "=" * 78)
    print("")

    monthly_by_src = defaultdict(lambda: defaultdict(float))
    monthly_eb_trades = defaultdict(int)
    monthly_eb_wins   = defaultdict(int)
    for t in all_trades:
        mo  = str(t["entry_time"])[:7]
        src = t.get("signal_source", "SWEEP")
        monthly_by_src[mo][src] += t["pnl_dollars"]
        if src == "EMA_BOUNCE":
            monthly_eb_trades[mo] += 1
            if t["pnl_dollars"] > 0:
                monthly_eb_wins[mo] += 1

    all_months = sorted(set(
        list(monthly_by_src.keys())
    ))

    print("  %-8s  %8s  %10s  %8s  %-14s" % (
        "Month", "SWEEP $", "EMA_BNC $", "Total $", "EB trades (WR)"))
    print("  " + "-" * 58)

    month_totals     = []
    eb_slow_months   = []  # months where EB < 10 trades
    eb_month_details = []

    for mo in all_months:
        sw  = monthly_by_src[mo].get("SWEEP", 0.0)
        eb  = monthly_by_src[mo].get("EMA_BOUNCE", 0.0)
        tot = sw + eb
        month_totals.append(tot)
        n_eb   = monthly_eb_trades[mo]
        w_eb   = monthly_eb_wins[mo]
        wr_eb  = (w_eb / n_eb * 100) if n_eb > 0 else 0.0
        eb_str = "%d trds %4.0f%%" % (n_eb, wr_eb) if n_eb > 0 else "0 trds  --"
        print("  %-8s  %+8.0f  %+10.0f  %+8.0f  %s" % (mo, sw, eb, tot, eb_str))

        eb_month_details.append((mo, n_eb, wr_eb, eb))
        if n_eb > 0 and n_eb < 10:
            eb_slow_months.append((mo, n_eb, wr_eb, eb))

    print("")

    if month_totals:
        worst3 = sorted(month_totals)[:3]
        print("  Worst 3 months: %s" % "  ".join("$%+.0f" % m for m in worst3))
        print("  Worst 1 month : $%+.0f" % min(month_totals))
        n_neg = sum(1 for m in month_totals if m < 0)
        print("  Losing months : %d / %d" % (n_neg, len(month_totals)))

    # ── SLOW REGIME ANALYSIS FOR EMA BOUNCE ──────────────────────────────────
    print("")
    print("  " + "=" * 78)
    print("  EMA BOUNCE: SLOW-REGIME FREQUENCY + PROFITABILITY")
    print("  " + "=" * 78)
    print("")

    # Months with 0 EB trades (no opportunity at all in that month)
    zero_eb_months = [mo for mo in all_months if monthly_eb_trades[mo] == 0]
    # Months with 1-9 EB trades (slow regime)
    light_eb_months = [(mo, n, w, eb) for mo, n, w, eb in eb_month_details if 0 < n < 10]
    # Months with 10+ EB trades (active regime)
    active_eb_months = [(mo, n, w, eb) for mo, n, w, eb in eb_month_details if n >= 10]

    print("  Months with  0 EB trades (zero opportunity): %d" % len(zero_eb_months))
    if zero_eb_months:
        print("    %s" % ", ".join(zero_eb_months))

    print("  Months with 1-9 EB trades (slow regime):    %d" % len(light_eb_months))
    if light_eb_months:
        for mo, n, w, pnl in light_eb_months:
            print("    %s  %d trds  %.0f%% WR  $%+.0f" % (mo, n, w, pnl))
        avg_slow_pnl = sum(p for _, _, _, p in light_eb_months) / len(light_eb_months)
        avg_slow_n   = sum(n for _, n, _, _ in light_eb_months) / len(light_eb_months)
        avg_slow_wr  = sum(w for _, _, w, _ in light_eb_months) / len(light_eb_months)
        print("    Avg in slow months: %.1f trades  %.0f%% WR  $%+.0f/month" % (
            avg_slow_n, avg_slow_wr, avg_slow_pnl))

    print("  Months with 10+ EB trades (active regime):  %d" % len(active_eb_months))
    if active_eb_months:
        avg_act_pnl = sum(p for _, _, _, p in active_eb_months) / len(active_eb_months)
        avg_act_n   = sum(n for _, n, _, _ in active_eb_months) / len(active_eb_months)
        avg_act_wr  = sum(w for _, _, w, _ in active_eb_months) / len(active_eb_months)
        print("    Avg in active months: %.1f trades  %.0f%% WR  $%+.0f/month" % (
            avg_act_n, avg_act_wr, avg_act_pnl))

    # Combined slow month (total combined < $500)
    print("")
    slow_combined = [(mo, tot) for mo, tot in zip(all_months, month_totals) if tot < 500]
    print("  Slow combined months (<$500 total): %d" % len(slow_combined))
    for mo, tot in slow_combined:
        n_eb = monthly_eb_trades[mo]
        print("    %s  total $%+.0f  (EB contributed %d trades)" % (mo, tot, n_eb))

    # ── SESSION BREAKDOWN ─────────────────────────────────────────────────────
    print("")
    print("  SESSION BREAKDOWN (combined):")
    by_sess = defaultdict(list)
    for t in all_trades:
        by_sess[t.get("session", "?")].append(t["pnl_dollars"])
    for sess, pnls in sorted(by_sess.items()):
        wins_s = sum(1 for p in pnls if p > 0)
        print("  %-12s  %3d trades  WR %.0f%%  Total $%+.0f" % (
            sess, len(pnls),
            wins_s / len(pnls) * 100 if pnls else 0,
            sum(pnls)))

    print("")
    print("  [end of combined backtest]")
    print("")


if __name__ == "__main__":
    run()
