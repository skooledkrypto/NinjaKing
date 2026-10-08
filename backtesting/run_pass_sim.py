"""
run_pass_sim.py -- Monte Carlo TradeDay PASS-PROBABILITY simulator (research only).

WHY THIS EXISTS (edge_findings_2026-07-08): ~70% of prop-eval failures are
sizing/sequencing, not edge. The missing tool was a simulator that takes our
VALIDATED sweep trade streams and answers: "at risk level X, with instrument set Y,
what is the probability of passing the TradeDay eval, and how long does it take?"

WHAT IT DOES
  1. Re-runs the exact validated walk (stop=2.0x base, target=3R, run_exit_validation
     config -- NOT re-optimized) on Databento 1-min data for CL, YM, RTY, GC.
  2. Converts costs to MICRO contract terms (MCL/MYM/M2K/MGC): same spread+slip ticks,
     $1.40 round-turn commission on 1/10 point value (commission is ~3.5x heavier
     per $ of risk on micros -- this is modeled, not ignored).
  3. Builds a merged portfolio trade stream with the LIVE caps: 1 open position per
     instrument, max 2 concurrent positions total.
  4. Groups into trading days (including zero-trade weekdays) and Monte Carlos the
     eval with TradeDay rules:
        start $49,887, target +$7,850
        daily loss: bot stops the day at -$800 (hard fail if a fill pushes past -$1,000)
        EOD trailing drawdown $2,000 (floor ratchets on end-of-day balance highs)
        consistency: best day must be <= 45% of total profit at pass time
        payout-style gate: >= 5 profitable days of >= $150
  5. Sweeps sizing configs (current 1-contract cap vs risk-based sizing) and regime
     windows (full history vs 2026-only) -> pass %, bust %, median days to pass.

Run:  python backtesting/run_pass_sim.py
"""
import os
import sys
from datetime import timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS
from backtesting.run_cost_realism_screen import SPECS

# Roots absent from the shared SPECS (never in the cost-realism screen's default
# list). Full-size specs, Databento price scale.
SPECS.setdefault("GC", dict(tick=0.10, pv=100.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("HG", dict(tick=0.0005, pv=25000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("SI", dict(tick=0.005, pv=5000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("NQ", dict(tick=0.25, pv=20.0, comm=4.0, spread_ticks=1, slip_ticks=1))

# Same a-priori exit config as run_exit_validation (validated, do not re-tune here)
STOP_SCALE = 2.0
R_TARGET   = 3.0
COOLDOWN   = 12      # bars between entries per instrument (same as validation walk)

# Micro contract mapping: point value = 1/10 of full size, $1.40 round-turn commission
# (config.py COMMISSION_PER_RT). tick sizes are the same price increments for our costs.
MICROS = {
    "CL":  dict(name="MCL", pv=100.0),
    "YM":  dict(name="MYM", pv=0.50),
    "RTY": dict(name="M2K", pv=5.0),
    "GC":  dict(name="MGC", pv=10.0),
    "HG":  dict(name="MHG", pv=2500.0),
    "SI":  dict(name="SIL", pv=1000.0),
    "ES":  dict(name="MES", pv=5.0),
    "NQ":  dict(name="MNQ", pv=2.0),
}
MICRO_COMM = 1.40

# Eval rules (TradeDay $50k FastPass, mirrors config.py MFFU_* values)
START_BAL      = 49887.05
PROFIT_TARGET  = 7850.0
DAY_STOP_BOT   = -800.0    # bot's own hard stop for the day
DAY_FAIL       = -1000.0   # TradeDay hard daily loss -> instant fail
EOD_DD         = 2000.0    # trailing EOD drawdown
CONSIST_PCT    = 0.45
MIN_PROFIT_DAYS = 5
MIN_PROFIT_DAY_AMT = 150.0
HORIZON_DAYS   = 260       # give up after ~1 year of trading days
N_SIMS         = 3000
BLOCK          = 5         # block bootstrap: sample weeks, keeps day-to-day clustering

RNG = np.random.default_rng(42)


def collect_trades(root):
    """Run the validated walk on one root; return list of trade dicts with timestamps."""
    data = load_futures(root)
    if data is None:
        return None, None
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()

    sp = SPECS[root]
    mic = MICROS.get(root)
    # cost in PRICE units for a micro contract: spread+slip ticks + commission/pv_micro
    pv = mic["pv"] if mic else sp["pv"]
    comm = MICRO_COMM if mic else sp["comm"]
    cost_price = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + comm / pv

    times = df["time"].values if "time" in df.columns else df.index.values
    atrs = df["atr14"].values
    highs = df["high"].values
    lows = df["low"].values
    closes = df["close"].values

    trades, last_i = [], -999
    max_bars = int(60 * max(1.0, R_TARGET / 2.0))
    for i in range(200, len(df)):
        if i - last_i < COOLDOWN:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        d = sig["direction"]
        entry = float(sig["entry_px"])
        base = abs(entry - float(sig["stop_px"]))
        if base <= 0:
            continue
        risk = base * STOP_SCALE
        stop = entry - risk if d == "LONG" else entry + risk
        tp   = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
        end = min(len(df), i + 1 + max_bars)
        exit_px, exit_j = None, end - 1
        for j in range(i + 1, end):
            bh, bl = highs[j], lows[j]
            if d == "LONG":
                if bl <= stop:
                    exit_px, exit_j = stop, j; break
                if bh >= tp:
                    exit_px, exit_j = tp, j; break
            else:
                if bh >= stop:
                    exit_px, exit_j = stop, j; break
                if bl <= tp:
                    exit_px, exit_j = tp, j; break
        if exit_px is None:
            exit_px = closes[min(end - 1, len(df) - 1)]
        gross = (exit_px - entry) if d == "LONG" else (entry - exit_px)
        r_net = (gross - cost_price) / risk
        trades.append(dict(root=root, entry_ts=pd.Timestamp(times[i]),
                           exit_ts=pd.Timestamp(times[exit_j]),
                           r=float(r_net), risk_price=float(risk), pv=pv))
        last_i = i
    span_months = max(1e-9, (pd.Timestamp(times[-1]) - pd.Timestamp(times[200])).days / 30.44)
    return trades, span_months


def yearly_stats(trades):
    """Per-year expectancy/WR so we can see edge decay ('market is changing')."""
    out = {}
    for t in trades:
        y = t["entry_ts"].year
        out.setdefault(y, []).append(t["r"])
    lines = []
    for y in sorted(out):
        rs = np.array(out[y])
        lines.append("      %d: n=%-4d WR=%4.1f%% exp=%+.2fR totalR=%+.1f"
                     % (y, len(rs), 100.0 * (rs > 0).mean(), rs.mean(), rs.sum()))
    return "\n".join(lines)


def portfolio_stream(all_trades, roots, max_conc=2):
    """Merge instrument streams; enforce live caps: 1 open/instrument, max_conc total."""
    merged = sorted([t for r in roots for t in all_trades[r]], key=lambda t: t["entry_ts"])
    open_list, taken, skipped = [], [], 0
    for t in merged:
        open_list = [o for o in open_list if o["exit_ts"] > t["entry_ts"]]
        if len(open_list) >= max_conc or any(o["root"] == t["root"] for o in open_list):
            skipped += 1
            continue
        open_list.append(t)
        taken.append(t)
    return taken, skipped


def build_day_records(taken, budget, cap):
    """Precompute per-trading-day P&L under one sizing config.
    Returns list of dicts (date, pnl, hit_fail) covering EVERY weekday in span."""
    by_day = {}
    for t in taken:
        by_day.setdefault(t["entry_ts"].date(), []).append(t)
    d0 = min(by_day); d1 = max(by_day)
    days = []
    d = d0
    while d <= d1:
        if d.weekday() < 5:
            cum, hit_fail = 0.0, False
            for t in sorted(by_day.get(d, []), key=lambda x: x["entry_ts"]):
                if cum <= DAY_STOP_BOT:
                    break  # bot has shut the day down
                risk_usd = t["risk_price"] * t["pv"]
                n = int(budget // risk_usd)
                n = max(0, min(cap, n))
                if n < 1:
                    continue  # stop too wide for the risk budget -> trade skipped
                cum += t["r"] * risk_usd * n
                if cum <= DAY_FAIL:
                    hit_fail = True
                    break
            days.append(dict(date=d, pnl=cum, fail=hit_fail,
                             profitable=(cum >= MIN_PROFIT_DAY_AMT)))
        d = d + timedelta(days=1)
    return days


def simulate(day_records, n_sims=N_SIMS):
    """Block-bootstrap eval simulations. Returns pass%, bust%, timeout%, median days."""
    n_days = len(day_records)
    pnls = np.array([x["pnl"] for x in day_records])
    fails = np.array([x["fail"] for x in day_records])
    profs = np.array([x["profitable"] for x in day_records])
    results, days_to_pass = [], []
    for _ in range(n_sims):
        bal, peak_eod, best_day, total, n_prof, outcome = START_BAL, START_BAL, 0.0, 0.0, 0, None
        day_count = 0
        while day_count < HORIZON_DAYS:
            start = RNG.integers(0, n_days)
            for k in range(BLOCK):
                idx = (start + k) % n_days
                day_count += 1
                pnl = pnls[idx]
                if fails[idx]:
                    outcome = "bust"; break
                bal += pnl
                total = bal - START_BAL
                best_day = max(best_day, pnl)
                n_prof += int(profs[idx])
                # EOD trailing drawdown check (floor ratchets on EOD highs)
                peak_eod = max(peak_eod, bal)
                if bal <= peak_eod - EOD_DD:
                    outcome = "bust"; break
                # pass check (consistency + min profitable days enforced)
                if (total >= PROFIT_TARGET and best_day <= CONSIST_PCT * total
                        and n_prof >= MIN_PROFIT_DAYS):
                    outcome = "pass"; break
            if outcome:
                break
        if outcome == "pass":
            days_to_pass.append(day_count)
        results.append(outcome or "timeout")
    res = np.array(results)
    med = int(np.median(days_to_pass)) if days_to_pass else -1
    return (100.0 * (res == "pass").mean(), 100.0 * (res == "bust").mean(),
            100.0 * (res == "timeout").mean(), med)


def main():
    roots = ["CL", "YM", "RTY", "GC", "HG", "SI", "ES", "NQ"]
    all_trades, spans = {}, {}
    print("=" * 100)
    print("  PASS-SIM: validated sweep (2.0x stop / 3R) -> TradeDay eval Monte Carlo")
    print("=" * 100)
    for root in roots:
        trades, span = collect_trades(root)
        if not trades:
            print("  %-4s: no data" % root); continue
        all_trades[root] = trades
        spans[root] = span
        rs = np.array([t["r"] for t in trades])
        risk_usd = np.array([t["risk_price"] * t["pv"] for t in trades])
        mic = MICROS[root]["name"]
        print("  %-4s (%s): n=%-4d %.1f/mo | WR=%4.1f%% exp=%+.2fR | median risk $%.0f/contract"
              % (root, mic, len(rs), len(rs) / span, 100.0 * (rs > 0).mean(),
                 rs.mean(), float(np.median(risk_usd))))
        print(yearly_stats(trades))

    # (name, roots, max concurrent positions)
    portfolios = [
        ("MCL+MYM+M2K+MGC cap2", ["CL", "YM", "RTY", "GC"], 2),
        ("MYM+M2K+MGC (no MCL) cap2", ["YM", "RTY", "GC"], 2),
        ("8-book cap2", ["CL", "YM", "RTY", "GC", "HG", "SI", "ES", "NQ"], 2),
        ("8-book cap4", ["CL", "YM", "RTY", "GC", "HG", "SI", "ES", "NQ"], 4),
        ("7-book noMCL cap3", ["YM", "RTY", "GC", "HG", "SI", "ES", "NQ"], 3),
    ]
    configs = [
        ("CURRENT: 1-contract cap", 250.0, 1),
        ("0.15% risk ($75), cap 15", 75.0, 15),
        ("0.25% risk ($125), cap 15", 125.0, 15),
        ("0.35% risk ($175), cap 15", 175.0, 15),
        ("0.5% risk ($250), cap 15", 250.0, 15),
        ("1.0% risk ($500), cap 15", 500.0, 15),
    ]
    for pname, proots, max_conc in portfolios:
        proots = [r for r in proots if r in all_trades]
        taken, skipped = portfolio_stream(all_trades, proots, max_conc)
        rs = np.array([t["r"] for t in taken])
        span = max(spans[r] for r in proots)
        print("\n" + "-" * 100)
        print("  PORTFOLIO %s: %d trades (%.1f/mo), %d skipped by concurrency caps | WR=%.1f%% exp=%+.2fR"
              % (pname, len(taken), len(taken) / span, skipped, 100.0 * (rs > 0).mean(), rs.mean()))
        for regime, cutoff in [("FULL 2024-2026", None), ("2026 ONLY", pd.Timestamp("2026-01-01"))]:
            sub = [t for t in taken if cutoff is None or t["entry_ts"] >= cutoff]
            if len(sub) < 30:
                print("    %s: too few trades (%d)" % (regime, len(sub))); continue
            print("    regime %s (%d trades):" % (regime, len(sub)))
            print("      %-28s %6s %6s %8s %10s %12s" % ("sizing", "pass%", "bust%", "timeout%", "med days", "exp $/day"))
            for cname, budget, cap in configs:
                days = build_day_records(sub, budget, cap)
                p, b, to, med = simulate(days)
                exp_day = float(np.mean([x["pnl"] for x in days]))
                print("      %-28s %5.1f%% %5.1f%% %7.1f%% %9s %+11.0f"
                      % (cname, p, b, to, (med if med > 0 else "-"), exp_day))
    print("\nDone.")


if __name__ == "__main__":
    main()
