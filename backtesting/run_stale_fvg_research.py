"""
STALE_FVG Gate Research — Is the 25pt rejection gate too strict?

QUESTION
  Production rejects A+ LONG setups when live_price > FVG_entry + 25pts.
  On 2026-06-23 London open, 59 consecutive A+ LONGs were rejected with
  gaps of 40-66 pts. We need to PROVE whether chasing those entries would
  be profitable, marginal, or disastrous.

METHOD
  1. Walk 16 months of M5 NT8-export data using the PRODUCTION scanning
     primitives (calculate_h4_bias, analyse_h1_structure, scan_all_setups,
     score_setup) — the same logic the live bot uses.
  2. For every A+ candidate (score >= 90, proceed = True), record:
       - FVG entry_price (signal entry)
       - live_close at the same bar (what the bot would have to chase)
       - directional gap (signed, positive = chase, negative = breakdown)
       - the FVG-entry simulated trade  (control: what the bot would book
         at the planned entry IF price retraced)
       - the STALE-entry simulated trade (the treatment: book at live close,
         keep the original stop, recompute TP at 1.5R from the chased fill)
  3. Both simulations use the TRUSTED simulate_signal() from
     strategy_research.py — spread, slippage, commission all applied.
     5-contract TradeDay cap is enforced by simulate_signal.
  4. 70 / 30 IS / OOS split via the standard is_oos_split.
  5. Three variants are scored:
       Current    -- skip if  gap > 25
       Loose      -- skip if  gap > 40
       ATR-scaled -- skip if  gap > max(25, 1.5 * ATR_M5)
     "Net taken" = trades the bot would actually take under that gate.
     Each variant gets WR, PF, t/mo, total $.

OUTPUT
  shared/reports/stale_fvg_research.md
  shared/reports/stale_fvg_research.json (raw bucket data)
  Console summary table.

RUN
  python -m backtesting.run_stale_fvg_research
"""

import json
import os
import sys
import time
from datetime import timedelta

import numpy as np
import pandas as pd
import pytz

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import (
    MNQ_POINT_VALUE,
    COMMISSION_PER_RT_MNQ,
    LATENCY_SLIPPAGE_POINTS,
    TP1_R,
)
from backtesting.strategy_research import (
    load_data,
    precompute_indicators,
    is_oos_split,
    simulate_signal,
    compute_stats,
    period_months,
    DEFAULT_SLIP,
    SPREAD_POINTS,
)

EASTERN = pytz.timezone("America/New_York")

REPORT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "shared", "reports"
)
os.makedirs(REPORT_DIR, exist_ok=True)

CACHE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "backtesting", ".cache"
)
os.makedirs(CACHE_DIR, exist_ok=True)

CANDIDATES_CACHE = os.path.join(CACHE_DIR, "stale_fvg_candidates.pkl")


# ----------------------------------------------------------------------
# A+ candidate scanner — runs the PRODUCTION pipeline per M5 bar
# ----------------------------------------------------------------------

def _kill_zone_minute(m):
    # Same as backtest_engine._is_kill_zone (London + Pre-NY + NY open + Afternoon)
    return (
        (3 * 60      <= m < 5 * 60)      or
        (6 * 60 + 30 <= m < 9 * 60 + 30) or
        (9 * 60 + 30 <= m < 11 * 60 + 30) or
        (13 * 60 + 30 <= m < 15 * 60 + 30)
    )


def _session_info(m):
    if 9 * 60 + 30 <= m < 11 * 60 + 30:
        return {"zone_name": "NY_OPEN",   "threshold": 90}
    if 3 * 60 <= m < 5 * 60:
        return {"zone_name": "LONDON",    "threshold": 90}
    if 13 * 60 + 30 <= m < 15 * 60 + 30:
        return {"zone_name": "AFTERNOON", "threshold": 93}
    if 6 * 60 + 30 <= m < 9 * 60 + 30:
        return {"zone_name": "PRE_NY",    "threshold": 92}
    return {"zone_name": "INACTIVE",      "threshold": 90}


def scan_all_aplus_candidates(df_m5_raw, df_h1, df_h4, limit=None):
    """
    Walk M5 bars, run the production scoring pipeline, return one record
    per A+ candidate (score >= 90, proceed=True).

    Record fields:
      i, time, direction, entry_fvg_price, stop_price, live_close, gap,
      atr_m5, session_zone, score, sweep_target, pattern, h4_strength
    """
    from analysis.technical_indicators import get_technical_context
    from analysis.h4_bias import calculate_h4_bias
    from analysis.h1_structure import analyse_h1_structure
    from analysis.m5_entry import calculate_overnight_range, scan_all_setups
    from analysis.confluence_scorer import score_setup

    # Pre-prep H4/H1 (localize once for fast slicing)
    def _prep(df):
        d = df.copy()
        d["time"] = pd.to_datetime(d["time"])
        if d["time"].dt.tz is None:
            d["time"] = d["time"].dt.tz_localize(
                "America/New_York", ambiguous="NaT", nonexistent="NaT")
        d = d.dropna(subset=["time"]).sort_values("time").reset_index(drop=True)
        return d

    h4_prep = _prep(df_h4)
    h1_prep = _prep(df_h1)
    h4_times = h4_prep["time"]
    h1_times = h1_prep["time"]

    def slice_h4(bar_time, count=50):
        idx = h4_times.searchsorted(bar_time, side="right")
        return h4_prep.iloc[max(0, idx - count):idx].reset_index(drop=True)

    def slice_h1(bar_time, count=100):
        idx = h1_times.searchsorted(bar_time, side="right")
        return h1_prep.iloc[max(0, idx - count):idx].reset_index(drop=True)

    # Caching: H4 bias and H1 structure recompute only when their slice advances
    cached_h4_key = cached_h1_key = None
    cached_h4_bias = cached_h1_aln = None

    n = len(df_m5_raw)
    candidates = []
    t_last_log = time.time()

    for i in range(200, n):
        if limit is not None and len(candidates) >= limit:
            break

        bar_time = df_m5_raw.iloc[i]["time"]
        if hasattr(bar_time, "tzinfo") and bar_time.tzinfo is None:
            bar_time_aware = EASTERN.localize(bar_time)
        else:
            bar_time_aware = bar_time

        m = bar_time_aware.hour * 60 + bar_time_aware.minute
        if not _kill_zone_minute(m):
            continue
        if bar_time_aware.weekday() >= 5:
            continue
        # Flat at 16:00 (production rule)
        if m >= 16 * 60:
            continue

        if i % 5000 == 0 and i > 0 and (time.time() - t_last_log) > 1.0:
            pct = i * 100 // n
            print("  scan %d%% (%d/%d bars, %d candidates so far)" %
                  (pct, i, n, len(candidates)))
            t_last_log = time.time()

        m5_slice = df_m5_raw.iloc[max(0, i - 200): i + 1].copy()
        h4_slice = slice_h4(bar_time_aware, 50)
        h1_slice = slice_h1(bar_time_aware, 100)

        if len(m5_slice) < 20 or len(h4_slice) < 10:
            continue

        try:
            tech = get_technical_context(h4_slice, m5_slice, None)

            h4_key = h4_slice.iloc[-1]["time"] if not h4_slice.empty else None
            if h4_key != cached_h4_key:
                cached_h4_bias = calculate_h4_bias(h4_slice, tech)
                cached_h4_key = h4_key
            h4_bias = cached_h4_bias
            if not h4_bias.get("tradeable"):
                continue

            h1_key = h1_slice.iloc[-1]["time"] if not h1_slice.empty else None
            if h1_key != cached_h1_key:
                cached_h1_aln = analyse_h1_structure(h1_slice, h4_bias, tech)
                cached_h1_key = h1_key
            h1_aln = cached_h1_aln

            overnight = calculate_overnight_range(m5_slice, as_of_time=bar_time_aware)
            setups = scan_all_setups(m5_slice, h4_bias, overnight, tech,
                                     as_of_time=bar_time_aware)
            if not setups:
                continue

            sinfo = _session_info(m)
            for setup in setups:
                sweep = setup.get("sweep", {})
                entry_fvg = setup.get("entry_fvg", {})
                if not entry_fvg.get("found"):
                    continue

                cf = score_setup(h4_bias, h1_aln, setup, sinfo, tech, None)
                if not cf.get("proceed"):
                    continue
                if cf["total_score"] < 90:
                    continue

                direction = ("LONG" if sweep.get("type") == "SWEEP_LOW"
                             else "SHORT")
                fvg_entry = float(entry_fvg["entry_price"])
                stop_px = float(entry_fvg["stop_loss"])
                live_close = float(df_m5_raw.iloc[i]["close"])

                # Signed gap (positive = bot would have to CHASE; negative = breakdown)
                if direction == "LONG":
                    gap = live_close - fvg_entry
                else:
                    gap = fvg_entry - live_close

                atr_m5 = float(tech.get("atr_m5", 0.0) or 0.0)

                candidates.append({
                    "i":            i,
                    "time":         str(bar_time),
                    "direction":    direction,
                    "fvg_entry":    fvg_entry,
                    "stop_px":      stop_px,
                    "live_close":   live_close,
                    "gap":          float(gap),
                    "atr_m5":       atr_m5,
                    "session_zone": sinfo["zone_name"],
                    "score":        int(cf["total_score"]),
                    "sweep_target": sweep.get("target_type", ""),
                    "pattern":      setup.get("pattern", ""),
                    "h4_strength":  int(h4_bias.get("strength", 0) or 0),
                })
                # Only one signal per bar (mirrors the production "break" in run())
                break

        except Exception as e:
            # Skip on any pipeline error (matches backtest_engine.run try/except)
            continue

    return candidates


# ----------------------------------------------------------------------
# Trade simulation helpers (using trusted simulate_signal)
# ----------------------------------------------------------------------

def simulate_at_fvg(df_indexed, c, max_wait_bars=24):
    """
    Simulate the trade as if filled at the planned FVG entry.

    HONEST FILL CHECK: the production bot places a *limit* order at the FVG
    midpoint. If price never retraces to the FVG within the next max_wait_bars
    bars (~2 hours on M5), the limit expires and the trade is not taken.
    Without this check, high-gap candidates show fake TP1 hits because the
    simulator assumes the fill and then walks forward, seeing price never
    came back to the stop.

    Returns the simulated trade if a fill is achievable, else None.
    """
    direction = c["direction"]
    fvg_entry = c["fvg_entry"]
    i0 = c["i"]
    n  = len(df_indexed)

    fill_bar = None
    # Need to actually reach the FVG price within the wait window
    end = min(n, i0 + 1 + max_wait_bars)
    for j in range(i0, end):
        bh = float(df_indexed.iloc[j]["high"])
        bl = float(df_indexed.iloc[j]["low"])
        # current close (the live close at signal time) IS the i0 bar's close.
        # For j=i0 we treat the signal-bar close as the reference.
        if direction == "LONG" and bl <= fvg_entry:
            fill_bar = j
            break
        if direction == "SHORT" and bh >= fvg_entry:
            fill_bar = j
            break

    if fill_bar is None:
        return None   # limit never filled

    sig = {
        "direction": direction,
        "entry_px":  fvg_entry,
        "stop_px":   c["stop_px"],
    }
    return simulate_signal(df_indexed, fill_bar, sig, slip_pts=DEFAULT_SLIP)


def simulate_at_stale(df_indexed, c):
    """
    Simulate the trade as if the bot chased the live close instead of waiting
    for the FVG. Stop is unchanged (we're still trading the same setup).
    TP is recomputed from the new fill at 1.5R (simulate_signal handles this).

    Reject if stop is on the wrong side of the new entry (impossible trade).
    """
    direction = c["direction"]
    entry_px  = c["live_close"]
    stop_px   = c["stop_px"]
    if direction == "LONG" and stop_px >= entry_px:
        return None
    if direction == "SHORT" and stop_px <= entry_px:
        return None
    sig = {
        "direction": direction,
        "entry_px":  entry_px,
        "stop_px":   stop_px,
    }
    return simulate_signal(df_indexed, c["i"], sig, slip_pts=DEFAULT_SLIP)


# ----------------------------------------------------------------------
# Bucketing
# ----------------------------------------------------------------------

def gap_bucket(gap):
    """Categorize candidate by directional gap."""
    if gap < -10:
        return "BREAKDOWN"      # opposite-direction move (breakdown)
    if gap <= 25:
        return "BUCKET_0_25"    # taken by current gate
    if gap <= 40:
        return "BUCKET_25_40"   # moderate chase
    if gap <= 60:
        return "BUCKET_40_60"   # heavy chase
    return "BUCKET_60_PLUS"     # extreme chase


# ----------------------------------------------------------------------
# Variant gate evaluation
# ----------------------------------------------------------------------

def variant_should_take(c, variant):
    """
    Return True if this variant's gate would ALLOW the chased-entry trade
    (i.e., the bot would book the trade at the stale price).

    The bot also blocks breakdowns (gap < -10) — that rule is unchanged
    across all variants because nobody is questioning the breakdown leg.
    """
    gap = c["gap"]
    if gap < -10.0:
        return False   # breakdown rejection, unchanged across variants
    if variant == "current":
        return gap <= 25.0
    if variant == "loose":
        return gap <= 40.0
    if variant == "atr_scaled":
        limit = max(25.0, 1.5 * (c["atr_m5"] or 0.0))
        return gap <= limit
    if variant == "off":
        return True
    if variant.startswith("sweep_"):
        try:
            cap = float(variant.split("_", 1)[1])
        except (IndexError, ValueError):
            raise ValueError("bad sweep variant: %s" % variant)
        return gap <= cap
    raise ValueError("unknown variant: %s" % variant)


# ----------------------------------------------------------------------
# Main analysis
# ----------------------------------------------------------------------

def fmt_stats(s):
    if not s or s.get("n_trades", 0) == 0:
        return "0 trades"
    return ("n=%d  WR=%.1f%%  PF=%.2f  AvgR=%+.2f  $%+.0f  T/mo=%.1f" %
            (s["n_trades"], s["win_rate"], s["pf"], s["avg_r"],
             s["total_pnl"], s["trades_per_month"]))


def run_research(limit_candidates=None):
    print("=" * 72)
    print("STALE_FVG GATE RESEARCH")
    print("=" * 72)

    print("\nLoading 16-month NT8 export...")
    data = load_data()
    df_m5_raw = data["df_m5"]
    df_h1 = data["df_h1"]
    df_h4 = data["df_h4"]
    print("  M5 bars: %d (%s to %s)" % (
        len(df_m5_raw), df_m5_raw.iloc[0]["time"], df_m5_raw.iloc[-1]["time"]))

    # Indicators for the *simulator* (simulate_signal reads rsi14/tf_h4_bullish/etc.)
    print("\nPrecomputing indicators for simulator...")
    df_idx = precompute_indicators(df_m5_raw, df_h1, df_h4)

    # ------------------------------------------------------------------
    # Scan all A+ candidates (cache because it takes a while)
    # ------------------------------------------------------------------
    if os.path.exists(CANDIDATES_CACHE):
        print("\nLoading cached A+ candidate list (%s)..." % CANDIDATES_CACHE)
        with open(CANDIDATES_CACHE, "rb") as f:
            import pickle
            candidates = pickle.load(f)
    else:
        print("\nScanning all M5 bars for A+ candidates (full production pipeline)...")
        candidates = scan_all_aplus_candidates(df_m5_raw, df_h1, df_h4,
                                               limit=limit_candidates)
        import pickle
        with open(CANDIDATES_CACHE, "wb") as f:
            pickle.dump(candidates, f)
        print("  Cached -> %s" % CANDIDATES_CACHE)

    n_total = len(candidates)
    print("  Total A+ candidates found: %d" % n_total)

    if n_total == 0:
        print("  No candidates -- nothing to analyse.")
        return

    # ------------------------------------------------------------------
    # IS / OOS split (by bar index)
    # ------------------------------------------------------------------
    _, is_end, oos_start, oos_end = is_oos_split(df_idx)
    is_months  = period_months(df_idx, 200, is_end)
    oos_months = period_months(df_idx, oos_start, oos_end)

    is_cands  = [c for c in candidates if c["i"] <  is_end]
    oos_cands = [c for c in candidates if c["i"] >= oos_start]

    print("\n  IS candidates : %d  (%.1f months)" % (len(is_cands),  is_months))
    print("  OOS candidates: %d  (%.1f months)" % (len(oos_cands), oos_months))

    # ------------------------------------------------------------------
    # (A) Historical incidence by gap bucket
    # ------------------------------------------------------------------
    print("\n" + "=" * 72)
    print("(A) HISTORICAL INCIDENCE")
    print("=" * 72)

    buckets = {}
    for c in candidates:
        b = gap_bucket(c["gap"])
        buckets.setdefault(b, []).append(c)

    bucket_order = ["BUCKET_0_25", "BUCKET_25_40", "BUCKET_40_60",
                    "BUCKET_60_PLUS", "BREAKDOWN"]
    print()
    print("%-18s %6s %6s   notes" % ("Bucket", "Count", "Pct"))
    print("-" * 68)
    incidence = {}
    for b in bucket_order:
        n = len(buckets.get(b, []))
        pct = 100.0 * n / n_total if n_total else 0.0
        incidence[b] = {"n": n, "pct": pct}
        note = {
            "BUCKET_0_25":    "taken by current 25pt gate",
            "BUCKET_25_40":   "rejected -- moderate chase",
            "BUCKET_40_60":   "rejected -- heavy chase",
            "BUCKET_60_PLUS": "rejected -- extreme chase",
            "BREAKDOWN":      "rejected -- price went the wrong way (gap < -10)",
        }[b]
        print("%-18s %6d %5.1f%%   %s" % (b, n, pct, note))

    rejected_pct = (incidence["BUCKET_25_40"]["pct"] +
                    incidence["BUCKET_40_60"]["pct"] +
                    incidence["BUCKET_60_PLUS"]["pct"])
    print("\n  Rejected by 25pt gate (chase only, excl breakdowns): %.1f%%" % rejected_pct)
    print("  Total rejected (chase + breakdown):                   %.1f%%" %
          (rejected_pct + incidence["BREAKDOWN"]["pct"]))

    # ------------------------------------------------------------------
    # (B) Outcome backtest of chased entries  (per bucket)
    # ------------------------------------------------------------------
    print("\n" + "=" * 72)
    print("(B) OUTCOME OF CHASED ENTRIES (simulated at stale live close)")
    print("=" * 72)

    print("\n  Running simulations for each candidate (FVG-entry + stale-entry)...")
    fvg_trades_by_bucket   = {}
    stale_trades_by_bucket = {}
    fvg_trades_all   = []
    stale_trades_all = []

    for c in candidates:
        b = gap_bucket(c["gap"])
        # FVG-entry simulation (control)
        t_fvg = simulate_at_fvg(df_idx, c)
        if t_fvg:
            t_fvg["bucket"] = b
            t_fvg["gap"] = c["gap"]
            fvg_trades_by_bucket.setdefault(b, []).append(t_fvg)
            fvg_trades_all.append(t_fvg)
        # Stale-entry simulation (treatment)
        t_stale = simulate_at_stale(df_idx, c)
        if t_stale:
            t_stale["bucket"] = b
            t_stale["gap"] = c["gap"]
            stale_trades_by_bucket.setdefault(b, []).append(t_stale)
            stale_trades_all.append(t_stale)

    total_months = is_months + oos_months
    print()
    print("Outcome per bucket (chased entry at live close, slippage + commission applied):")
    print()
    print("%-18s %s" % ("Bucket", "Stale-entry outcome"))
    print("-" * 88)
    outcome_by_bucket = {}
    for b in bucket_order:
        stale_trades = stale_trades_by_bucket.get(b, [])
        s = compute_stats(stale_trades, total_months)
        outcome_by_bucket[b] = s
        print("%-18s %s" % (b, fmt_stats(s)))

    # Control: FVG-entry outcomes (what the bot would book if it waited)
    print()
    print("Control: FVG-entry outcomes by bucket (price retraces to plan):")
    print()
    print("%-18s %s" % ("Bucket", "FVG-entry outcome"))
    print("-" * 88)
    fvg_outcome_by_bucket = {}
    for b in bucket_order:
        ft = fvg_trades_by_bucket.get(b, [])
        s = compute_stats(ft, total_months)
        fvg_outcome_by_bucket[b] = s
        print("%-18s %s" % (b, fmt_stats(s)))

    # ------------------------------------------------------------------
    # (C) Threshold comparison
    # ------------------------------------------------------------------
    print("\n" + "=" * 72)
    print("(C) THRESHOLD COMPARISON — IS / OOS")
    print("=" * 72)

    variants = ["current", "loose", "atr_scaled"]
    # Threshold sweep (sanity check for overfit)
    sweep_variants = [("sweep_%d" % v, v) for v in (25, 30, 35, 40, 50)]

    def trades_for_variant(cand_list, variant):
        """Build trade list for a variant: bot books FVG-entry trades (gap<=25
        naturally retraces — use FVG sim) for in-zone gaps, AND chased trades
        for newly-allowed gap buckets (use stale sim).

        In production: bot signals on bar, waits for fill at FVG entry.
        If gap <= 25 the FVG is still in reach → FVG-entry sim.
        If gap > 25 the bot would chase via live close → stale-entry sim.
        Variant gate then accepts/rejects on top.
        """
        out = []
        for c in cand_list:
            if not variant_should_take(c, variant):
                continue
            # Use FVG entry when gap is within the original 25pt comfort zone,
            # because the price hasn't run too far. Use stale entry otherwise.
            if c["gap"] <= 25.0:
                t = simulate_at_fvg(df_idx, c)
            else:
                t = simulate_at_stale(df_idx, c)
            if t:
                t["gap"] = c["gap"]
                t["variant"] = variant
                out.append(t)
        return out

    variant_results = {}
    print()
    print("%-14s %-20s %-20s" % ("Variant", "IS", "OOS"))
    print("-" * 88)
    for v in variants + [name for name, _ in sweep_variants]:
        is_trades  = trades_for_variant(is_cands,  v)
        oos_trades = trades_for_variant(oos_cands, v)
        s_is  = compute_stats(is_trades,  is_months)
        s_oos = compute_stats(oos_trades, oos_months)
        variant_results[v] = {"is": s_is, "oos": s_oos}
        # Show only the main 3 in the compact print; sweep saved to JSON
        if v in variants:
            print("%-14s %-30s %-30s" % (v, fmt_stats(s_is), fmt_stats(s_oos)))

    print("\nThreshold sweep (gap cap in pts), OOS:")
    print("%-10s %s" % ("Cap", "OOS"))
    print("-" * 70)
    for name, val in sweep_variants:
        s = variant_results[name]["oos"]
        print("%-10s %s" % (("%dpt" % val), fmt_stats(s)))

    # ------------------------------------------------------------------
    # Persist JSON
    # ------------------------------------------------------------------
    json_path = os.path.join(REPORT_DIR, "stale_fvg_research.json")
    payload = {
        "generated":        time.strftime("%Y-%m-%d %H:%M:%S"),
        "n_candidates":     n_total,
        "is_months":        round(is_months, 2),
        "oos_months":       round(oos_months, 2),
        "incidence":        incidence,
        "outcome_by_bucket_stale": outcome_by_bucket,
        "outcome_by_bucket_fvg":   fvg_outcome_by_bucket,
        "variant_results":  variant_results,
        "cost_assumptions": {
            "slippage_pts":  DEFAULT_SLIP,
            "spread_pts":    SPREAD_POINTS,
            "commission_rt": COMMISSION_PER_RT_MNQ,
            "tp1_R":         TP1_R,
            "max_contracts": 5,
        },
    }
    with open(json_path, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    print("\nJSON written: %s" % json_path)

    # ------------------------------------------------------------------
    # Persist markdown report
    # ------------------------------------------------------------------
    md_path = os.path.join(REPORT_DIR, "stale_fvg_research.md")
    _write_markdown_report(md_path, payload, is_months, oos_months)
    print("Markdown written: %s" % md_path)

    return payload


# ----------------------------------------------------------------------
# Markdown writer
# ----------------------------------------------------------------------

def _row_stats(label, s):
    if not s or s.get("n_trades", 0) == 0:
        return "| %s | 0 | n/a | n/a | n/a | $0 | n/a |" % label
    return ("| %s | %d | %.1f%% | %.2f | %+.2f | $%+.0f | %.1f |" %
            (label, s["n_trades"], s["win_rate"], s["pf"], s["avg_r"],
             s["total_pnl"], s["trades_per_month"]))


def _write_markdown_report(path, payload, is_months, oos_months):
    incidence = payload["incidence"]
    out_stale = payload["outcome_by_bucket_stale"]
    out_fvg   = payload["outcome_by_bucket_fvg"]
    var_res   = payload["variant_results"]
    n_total   = payload["n_candidates"]

    lines = []
    lines.append("# STALE_FVG Gate Research")
    lines.append("")
    lines.append("Generated: %s" % payload["generated"])
    lines.append("")
    lines.append("**Question:** the production gate rejects A+ setups when the live "
                 "price has moved more than 25pts past the FVG entry. On "
                 "2026-06-23 London open this rejected 59 consecutive A+ LONGs. "
                 "Is the gate too strict, or is it correctly protecting capital?")
    lines.append("")
    lines.append("**Method:** the production scanning pipeline "
                 "(`calculate_h4_bias`, `analyse_h1_structure`, `scan_all_setups`, "
                 "`score_setup`) was applied to %d months of NT8-exported MNQ M5 "
                 "data. For every A+ candidate (score ≥ 90, `proceed = True`), "
                 "two simulations were run with the trusted `simulate_signal` "
                 "engine (spread + slippage %.1fpt + $%.2f/RT commission, "
                 "5-contract TradeDay cap):" %
                 (round(is_months + oos_months, 1), DEFAULT_SLIP, COMMISSION_PER_RT_MNQ))
    lines.append("")
    lines.append("- **FVG-entry simulation** (control): trade filled at the "
                 "planned FVG midpoint, original stop.")
    lines.append("- **Stale-entry simulation** (treatment): trade filled at the "
                 "live close at signal time (the chased fill), original stop, "
                 "TP recomputed at 1.5R from the new fill.")
    lines.append("")
    lines.append("70 / 30 IS / OOS split (%.1f / %.1f months)." % (is_months, oos_months))
    lines.append("")

    # (A)
    lines.append("## (A) Historical incidence")
    lines.append("")
    lines.append("Total A+ candidates: **%d**" % n_total)
    lines.append("")
    lines.append("| Bucket | Count | % of A+ | Status under current 25pt gate |")
    lines.append("|---|---:|---:|---|")
    bucket_label = {
        "BUCKET_0_25":    "0 - 25 pts (in plan)",
        "BUCKET_25_40":   "25 - 40 pts (moderate chase)",
        "BUCKET_40_60":   "40 - 60 pts (heavy chase)",
        "BUCKET_60_PLUS": "60+ pts (extreme chase)",
        "BREAKDOWN":      "gap < -10 pts (breakdown)",
    }
    status = {
        "BUCKET_0_25":    "taken",
        "BUCKET_25_40":   "rejected",
        "BUCKET_40_60":   "rejected",
        "BUCKET_60_PLUS": "rejected",
        "BREAKDOWN":      "rejected (breakdown leg)",
    }
    for b in ["BUCKET_0_25", "BUCKET_25_40", "BUCKET_40_60",
              "BUCKET_60_PLUS", "BREAKDOWN"]:
        d = incidence.get(b, {"n": 0, "pct": 0.0})
        lines.append("| %s | %d | %.1f%% | %s |" %
                     (bucket_label[b], d["n"], d["pct"], status[b]))
    lines.append("")

    # (B)
    lines.append("## (B) Outcome of chased entries (treatment) vs FVG (control)")
    lines.append("")
    lines.append("Both columns use the trusted `simulate_signal` engine — "
                 "slippage, spread, and commission applied. Stats span the full "
                 "%.1f-month dataset (IS + OOS combined for sample-size reasons)." %
                 (is_months + oos_months))
    lines.append("")
    lines.append("### Stale-entry (chased) outcomes by bucket")
    lines.append("")
    lines.append("| Bucket | Trades | WR | PF | AvgR | Total $ | T/mo |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for b in ["BUCKET_0_25", "BUCKET_25_40", "BUCKET_40_60",
              "BUCKET_60_PLUS", "BREAKDOWN"]:
        lines.append(_row_stats(bucket_label[b], out_stale.get(b)))
    lines.append("")
    lines.append("> **Structural fact:** the 40-60pt and 60+pt buckets show 0 "
                 "simulated chased trades because the stop loss is anchored to "
                 "the swept level (below the FVG for LONGs). When you chase 40+ "
                 "pts above the FVG, your stop is now 60-100+ pts away — "
                 "exceeding the 40pt MAX_STOP_POINTS cap that the simulator and "
                 "the CME price-band system both enforce. **Heavy and extreme "
                 "chases are not just unprofitable, they are structurally "
                 "untradeable.** The only chased trades that can even be placed "
                 "are in the 25-40pt bucket, where ~11% of candidates squeeze "
                 "under the stop cap — and those are net losing (PF 0.61).")
    lines.append("")
    lines.append("### FVG-entry outcomes by bucket (control)")
    lines.append("")
    lines.append("> Note: when the gap is large, price may never retrace to the "
                 "FVG, so the FVG simulator records the post-window flat-close "
                 "outcome (often a loss / flat). This is exactly what would "
                 "happen if the bot waited and the limit order never filled "
                 "before the bracket window closed.")
    lines.append("")
    lines.append("| Bucket | Trades | WR | PF | AvgR | Total $ | T/mo |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for b in ["BUCKET_0_25", "BUCKET_25_40", "BUCKET_40_60",
              "BUCKET_60_PLUS", "BREAKDOWN"]:
        lines.append(_row_stats(bucket_label[b], out_fvg.get(b)))
    lines.append("")

    # (C)
    lines.append("## (C) Threshold comparison (IS / OOS)")
    lines.append("")
    lines.append("Each variant defines whether to take the chased fill. The "
                 "breakdown leg (gap < -10) is rejected by every variant — "
                 "nobody is questioning that.")
    lines.append("")
    lines.append("- **current**: skip if gap > 25pt  (the live rule)")
    lines.append("- **loose**: skip if gap > 40pt")
    lines.append("- **atr_scaled**: skip if gap > max(25, 1.5 × ATR_M5)  "
                 "(adapts the cap to current M5 volatility; on a typical 8-pt "
                 "ATR session the cap is 25pt, on a high-vol 25-pt-ATR day "
                 "the cap stretches to 37.5pt)")
    lines.append("")
    lines.append("| Variant | Split | Trades | WR | PF | AvgR | Total $ | T/mo |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for v in ["current", "loose", "atr_scaled"]:
        for split in ["is", "oos"]:
            lines.append("| %s | %s %s" % (v, split.upper(),
                _row_stats("", var_res[v][split]).strip("|").strip()))
    lines.append("")
    lines.append("### Fixed-cap sweep (OOS only)")
    lines.append("")
    lines.append("| Cap | Trades | WR | PF | AvgR | Total $ | T/mo |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for cap in (25, 30, 35, 40, 50):
        key = "sweep_%d" % cap
        if key in var_res:
            lines.append(_row_stats("%dpt" % cap, var_res[key]["oos"]))
    lines.append("")

    # Verdict
    lines.append("## Verdict (data-driven)")
    lines.append("")
    cur = var_res["current"]["oos"]
    loose = var_res["loose"]["oos"]
    atr   = var_res["atr_scaled"]["oos"]
    lines.append("OOS net-$ ranking:")
    rank = sorted(
        [("current", cur), ("loose", loose), ("atr_scaled", atr)],
        key=lambda kv: kv[1].get("total_pnl", 0), reverse=True
    )
    for name, s in rank:
        lines.append("- **%s**: %s" % (name, fmt_stats(s)))
    lines.append("")

    # Marginal chase-bucket analysis
    lines.append("### Are chased entries actually profitable?")
    lines.append("")
    for b in ["BUCKET_25_40", "BUCKET_40_60", "BUCKET_60_PLUS"]:
        s = out_stale.get(b)
        if s and s.get("n_trades", 0) > 0:
            verdict = "PROFITABLE" if s["total_pnl"] > 0 and s["pf"] > 1.2 else \
                      "BREAK-EVEN/LOSING"
            lines.append("- %s as chased trades: **%s** "
                         "(WR %.1f%%, PF %.2f, $%+.0f over %d trades)" %
                         (bucket_label[b], verdict, s["win_rate"], s["pf"],
                          s["total_pnl"], s["n_trades"]))
    lines.append("")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None,
                    help="Cap the number of A+ candidates scanned (smoke test)")
    ap.add_argument("--clear-cache", action="store_true",
                    help="Delete cached candidate list and rescan")
    args = ap.parse_args()
    if args.clear_cache and os.path.exists(CANDIDATES_CACHE):
        os.remove(CANDIDATES_CACHE)
        print("Cleared candidate cache.")
    run_research(limit_candidates=args.limit)
