"""
Strategy Research Framework -- Intensive multi-candidate backtesting.

PURPOSE
  Test 12 candidate strategies against 16 months of MNQ data under a uniform,
  cost-modeled simulator with rigorous in-sample / out-of-sample split.

HARD RULES (per user spec)
  - Slippage + per-contract commission ALWAYS applied (no frictionless tests)
  - Out-of-sample split: first 70% IS for tuning, last 30% OOS for validation
  - AI directional gate proxy (rsi+ema) reported alongside ungated
  - 5-contract cap (TradeDay 5/50 rule) on every position
  - Slow-regime breakout: trades/mo in months where current sweep is quiet

ARCHITECTURE
  - Load NT8 export once, pickle-cache for re-runs
  - Precompute M5 indicators (ATR, EMA20/50, RSI14, session VWAP)
  - Precompute H4 bias snapshot per bar (EMA20/50/200 stack + RSI14)
  - Each candidate = a scanner(df, i, ctx) -> Signal | None
  - Single simulator iterates forward bars to exit (TP1 or stop)
  - IS/OOS split, gated/ungated stats, persist per-candidate report

USAGE
  python -m backtesting.strategy_research [--candidate N] [--all]

OUTPUT
  shared/reports/strategy_research/cand_<N>_<name>.json + .md
  shared/reports/strategy_research_final.md  (aggregated ranking)
"""

import argparse
import json
import os
import pickle
import sys
import time
from datetime import timedelta

import numpy as np
import pandas as pd
import pytz

# Make project importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import (
    MNQ_POINT_VALUE, MES_POINT_VALUE,
    COMMISSION_PER_RT_MNQ, COMMISSION_PER_RT_MES,
    LATENCY_SLIPPAGE_POINTS, MAX_CONTRACTS_MNQ, RISK_PCT,
    TP1_R,
)

EASTERN     = pytz.timezone("America/New_York")
SPREAD_POINTS = 0.25  # MNQ spread per side

# Slippage default mirrors the engine. The slippage sensitivity tests override.
DEFAULT_SLIP = LATENCY_SLIPPAGE_POINTS  # 1.5 pts

# IS/OOS split: 70/30. Standard walk-forward proportion.
OOS_FRACTION = 0.30

# 5-contract hard cap (TradeDay 5/50 rule)
MAX_CONTRACTS = MAX_CONTRACTS_MNQ  # 5

# Starting balance for sizing reference
STARTING_BALANCE = 50000.0

# Kill-zone windows in ET minutes-from-midnight (matches engine)
KILL_ZONES = [
    (3 * 60,  5 * 60),       # London open
    (6 * 60 + 30, 9 * 60 + 30),   # Pre-NY
    (9 * 60 + 30, 11 * 60 + 30),  # NY open
    (13 * 60 + 30, 15 * 60 + 30), # Afternoon (we INCLUDE here — research broader)
]

REPORT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "shared", "reports", "strategy_research"
)
os.makedirs(REPORT_DIR, exist_ok=True)

CACHE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "backtesting", ".cache"
)
os.makedirs(CACHE_DIR, exist_ok=True)


# ------------------------------------------------------------------
# DATA LOADING & PRE-COMPUTATION
# ------------------------------------------------------------------

def load_data(force_reload=False):
    """Load 16-month NT8 export. Cached to pickle for fast re-runs."""
    cache_path = os.path.join(CACHE_DIR, "nt8_data.pkl")
    if not force_reload and os.path.exists(cache_path):
        with open(cache_path, "rb") as f:
            return pickle.load(f)

    from backtesting.backtest_engine import load_nt8_export
    folder = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "backtesting"
    )
    data = load_nt8_export(folder)
    with open(cache_path, "wb") as f:
        pickle.dump(data, f)
    return data


def precompute_indicators(df_m5, df_h1, df_h4, verbose=True):
    """
    Add columns to df_m5 the scanners need every bar.
    All computed ONCE (not per-bar), then accessed by integer index.

    verbose=True prints the "Precomputing.../Indicators ready" banner (fine for a
    one-shot backtest). Live runners scan every few seconds -- pass verbose=False
    so the console isn't flooded with the same banner on every cycle.

    Adds to M5:
      ema20, ema50, ema200, atr14, rsi14, vwap_session, session_high, session_low,
      prev_day_high, prev_day_low, dist_vwap_pts, range_5, range_20,
      body_ratio, is_kill_zone, et_minute, et_date,
      tf_h4_bullish, tf_h4_bearish, tf_h4_neutral,
      h4_ema_stack_bull, h4_ema_stack_bear, h4_rsi_bull,
      ema20_slope_pts_per_bar
    """
    if verbose:
        print("  Precomputing indicators on %d M5 bars..." % len(df_m5))
    df = df_m5.copy().reset_index(drop=True)
    df["time"] = pd.to_datetime(df["time"])

    close = df["close"]
    high  = df["high"]
    low   = df["low"]

    # EMAs
    df["ema20"]  = close.ewm(span=20,  adjust=False).mean()
    df["ema50"]  = close.ewm(span=50,  adjust=False).mean()
    df["ema200"] = close.ewm(span=200, adjust=False).mean()

    # ATR-14 on M5
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low  - prev_close).abs(),
    ], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(window=14, min_periods=1).mean()

    # RSI-14 on M5
    delta = close.diff()
    gain  = delta.clip(lower=0)
    loss  = (-delta).clip(lower=0)
    avg_gain = gain.ewm(com=13, adjust=False).mean()
    avg_loss = loss.ewm(com=13, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    df["rsi14"] = (100.0 - 100.0 / (1.0 + rs)).fillna(50.0)

    # ET date and minute
    df["et_date"]   = df["time"].dt.date
    df["et_minute"] = df["time"].dt.hour * 60 + df["time"].dt.minute
    df["et_weekday"] = df["time"].dt.weekday

    # Kill-zone flag
    def _in_kz(m):
        return any(s <= m < e for s, e in KILL_ZONES)
    df["is_kill_zone"] = df["et_minute"].map(_in_kz)

    # Session VWAP (resets at 09:30 ET).
    # We approximate by anchoring at start-of-day (since NY session dominates volume).
    # For overnight bars we still compute VWAP — those just won't be entered (no kill zone).
    tp      = (high + low + close) / 3.0
    tpv     = tp * df["volume"]
    et_date = df["et_date"]
    groups  = df.groupby("et_date")   # reused below for session_high / session_low
    # Vectorized per-session cumulative VWAP. Grouping the Series directly (not
    # groupby.apply) keeps the result index-aligned to df and is stable across
    # pandas versions -- the old groupby.apply(...).reset_index path returned a
    # DataFrame on newer pandas, so the single-column assignment raised
    # "Columns must be same length as key".
    cum_tpv = tpv.groupby(et_date).cumsum()
    cum_vol = df["volume"].groupby(et_date).cumsum()
    df["vwap_session"] = (cum_tpv / cum_vol.replace(0, np.nan)).ffill().fillna(close)

    # Distance from VWAP in points
    df["dist_vwap_pts"] = close - df["vwap_session"]

    # Body ratio (for volatility-expansion + momentum scanners)
    body   = (close - df["open"]).abs()
    rng    = (high - low).replace(0, np.nan)
    df["body_ratio"] = (body / rng).fillna(0.0)

    # Rolling range (compression / expansion detection)
    df["range_5"]  = (high.rolling(5).max() - low.rolling(5).min())
    df["range_20"] = (high.rolling(20).max() - low.rolling(20).min())

    # EMA20 slope per bar (trend strength proxy)
    df["ema20_slope"] = df["ema20"].diff(5)

    # Prev-day H/L: per-row lookup (the high/low of the prior trading day).
    daily = df.groupby("et_date").agg(d_high=("high", "max"),
                                       d_low =("low",  "min")).reset_index()
    daily["prev_high"] = daily["d_high"].shift(1)
    daily["prev_low"]  = daily["d_low"].shift(1)
    pd_map = daily.set_index("et_date")[["prev_high", "prev_low"]].to_dict("index")
    df["prev_day_high"] = df["et_date"].map(lambda d: pd_map.get(d, {}).get("prev_high", np.nan))
    df["prev_day_low"]  = df["et_date"].map(lambda d: pd_map.get(d, {}).get("prev_low",  np.nan))

    # Session high/low so far (today's H/L up to and INCLUDING current bar).
    df["session_high"] = groups["high"].cummax()
    df["session_low"]  = groups["low"].cummin()

    # H4 context: For each M5 bar, find the most recent COMPLETED H4 bar and
    # the ema20/ema50/rsi14 on H4 at that point. Vectorized via merge_asof.
    h4 = df_h4.copy().reset_index(drop=True)
    h4["time"] = pd.to_datetime(h4["time"])
    h4_close = h4["close"]
    h4["h4_ema20"]  = h4_close.ewm(span=20,  adjust=False).mean()
    h4["h4_ema50"]  = h4_close.ewm(span=50,  adjust=False).mean()
    delta = h4_close.diff()
    g = delta.clip(lower=0).ewm(com=13, adjust=False).mean()
    l = (-delta).clip(lower=0).ewm(com=13, adjust=False).mean()
    rs = g / l.replace(0, np.nan)
    h4["h4_rsi"] = (100.0 - 100.0 / (1.0 + rs)).fillna(50.0)
    h4["h4_close_at"] = h4_close

    df = df.sort_values("time").reset_index(drop=True)
    h4 = h4.sort_values("time").reset_index(drop=True)
    df = pd.merge_asof(df, h4[["time", "h4_ema20", "h4_ema50", "h4_rsi", "h4_close_at"]],
                       on="time", direction="backward")

    df["h4_ema_stack_bull"] = (df["h4_close_at"] > df["h4_ema20"]) & (df["h4_ema20"] > df["h4_ema50"])
    df["h4_ema_stack_bear"] = (df["h4_close_at"] < df["h4_ema20"]) & (df["h4_ema20"] < df["h4_ema50"])
    df["h4_rsi_bull"]       = df["h4_rsi"] >= 50.0

    # H4 bias (simple, matches engine's structural detector closely enough):
    df["tf_h4_bullish"] = df["h4_ema_stack_bull"] & df["h4_rsi_bull"]
    df["tf_h4_bearish"] = df["h4_ema_stack_bear"] & (~df["h4_rsi_bull"])
    df["tf_h4_neutral"] = ~(df["tf_h4_bullish"] | df["tf_h4_bearish"])

    if verbose:
        print("  Indicators ready. Sample row:")
        if len(df) > 0:
            # Sample a representative row; live frames have only a few hundred bars,
            # backtests have thousands -- pick the last so both work.
            print("   ", df.iloc[-1][["time", "close", "ema20", "atr14", "rsi14",
                                       "vwap_session", "tf_h4_bullish", "tf_h4_bearish"]].to_dict())
    return df


# ------------------------------------------------------------------
# IS / OOS SPLIT
# ------------------------------------------------------------------

def is_oos_split(df_m5):
    """
    Return (is_start_idx, is_end_idx, oos_start_idx, oos_end_idx) by bar count.
    First 70% = IS, last 30% = OOS.
    """
    n = len(df_m5)
    split = int(n * (1.0 - OOS_FRACTION))
    print("  IS: %d bars (%s to %s)" % (split,
        df_m5.iloc[0]["time"], df_m5.iloc[split-1]["time"]))
    print("  OOS: %d bars (%s to %s)" % (n - split,
        df_m5.iloc[split]["time"], df_m5.iloc[-1]["time"]))
    return 0, split, split, n


# ------------------------------------------------------------------
# UNIFIED SIMULATOR
# ------------------------------------------------------------------

def size_contracts(balance, entry_px, stop_px, point_value=MNQ_POINT_VALUE):
    """Position sizing: 0.5% risk, capped at 5 contracts (TradeDay rule)."""
    stop_dist = abs(entry_px - stop_px)
    if stop_dist <= 0:
        return 0
    risk_dollars = balance * RISK_PCT
    raw = risk_dollars / (stop_dist * point_value)
    contracts = max(1, int(np.floor(raw)))
    return min(contracts, MAX_CONTRACTS)


def simulate_signal(df, i, signal, slip_pts=DEFAULT_SLIP, max_bars=60,
                    point_value=MNQ_POINT_VALUE,
                    commission_rt=COMMISSION_PER_RT_MNQ,
                    balance=STARTING_BALANCE):
    """
    Run a single signal through the cost-modeled simulator.

    signal: dict with keys: direction (LONG/SHORT), entry_px, stop_px
                            (optional) tp_px override, r_target (TP1_R default)

    Returns trade dict or None if rejected (no contracts / bad stop).
    """
    direction = signal["direction"]
    entry_px  = signal["entry_px"]
    stop_px   = signal["stop_px"]

    # Spread + slippage on entry, adverse to fill
    fill_px = entry_px + (SPREAD_POINTS + slip_pts) if direction == "LONG" \
              else entry_px - (SPREAD_POINTS + slip_pts)

    risk_pts = abs(fill_px - stop_px)
    if risk_pts <= 0 or risk_pts > 40:  # 40-pt MAX_STOP_POINTS cap
        return None

    contracts = size_contracts(balance, fill_px, stop_px, point_value)
    if contracts < 1:
        return None

    # TP at TP1_R (1.5R) measured from the FILL price (engine consistency)
    r_target = signal.get("r_target", TP1_R)
    tp_px = fill_px + risk_pts * r_target if direction == "LONG" \
            else fill_px - risk_pts * r_target

    if "tp_px" in signal:
        tp_px = signal["tp_px"]

    # Walk forward bars looking for tp or stop
    exit_px, exit_reason = stop_px, "STOP_LOSS"
    end_idx = min(len(df), i + 1 + max_bars)
    for j in range(i + 1, end_idx):
        bh = float(df.iloc[j]["high"])
        bl = float(df.iloc[j]["low"])
        if direction == "LONG":
            if bl <= stop_px:
                exit_px, exit_reason = stop_px, "STOP_LOSS"
                break
            if bh >= tp_px:
                exit_px, exit_reason = tp_px, "TP1"
                break
        else:
            if bh >= stop_px:
                exit_px, exit_reason = stop_px, "STOP_LOSS"
                break
            if bl <= tp_px:
                exit_px, exit_reason = tp_px, "TP1"
                break
    else:
        # Flat close at end of window
        exit_px = float(df.iloc[min(end_idx - 1, len(df) - 1)]["close"])
        exit_reason = "FLAT_CLOSE"

    # Gross P&L (spread on entry already in fill_px; SPREAD on exit too)
    if direction == "LONG":
        gross = (exit_px - fill_px - SPREAD_POINTS) * contracts * point_value
    else:
        gross = (fill_px - exit_px - SPREAD_POINTS) * contracts * point_value
    commission = contracts * commission_rt
    net = gross - commission
    pnl_r = net / (risk_pts * contracts * point_value) if risk_pts > 0 else 0.0

    return {
        "i":           i,
        "time":        str(df.iloc[i]["time"]),
        "direction":   direction,
        "entry_px":    round(fill_px, 2),
        "exit_px":     round(exit_px, 2),
        "stop_px":     round(stop_px, 2),
        "tp_px":       round(tp_px, 2),
        "exit_reason": exit_reason,
        "contracts":   contracts,
        "risk_pts":    round(risk_pts, 2),
        "gross_pnl":   round(gross, 2),
        "commission":  round(commission, 2),
        "pnl_dollars": round(net, 2),
        "pnl_r":       round(pnl_r, 3),
        "slip_pts":    slip_pts,
        # Tags for AI gate proxy
        "h4_bullish":  bool(df.iloc[i]["tf_h4_bullish"]),
        "h4_bearish":  bool(df.iloc[i]["tf_h4_bearish"]),
        "h4_neutral":  bool(df.iloc[i]["tf_h4_neutral"]),
        "rsi_aligned": bool(
            (direction == "LONG"  and df.iloc[i]["rsi14"] >= 50) or
            (direction == "SHORT" and df.iloc[i]["rsi14"] <  50)
        ),
        "ema_aligned_bias": bool(
            (direction == "LONG"  and df.iloc[i]["tf_h4_bullish"]) or
            (direction == "SHORT" and df.iloc[i]["tf_h4_bearish"])
        ),
    }


# ------------------------------------------------------------------
# CORE RUN LOOP -- shared by all candidates
# ------------------------------------------------------------------

def run_candidate(df, scanner_fn, label, slip_pts=DEFAULT_SLIP,
                  i_start=200, i_end=None, max_bars_per_trade=60,
                  cooldown_bars=12):
    """
    Walk M5 bars i_start..i_end-1, call scanner_fn(df, i) per bar.
    scanner_fn returns dict {direction, entry_px, stop_px[, tp_px, r_target]}
    or None.

    Applies a cooldown_bars block so we don't double-enter on the same setup.
    Returns list of trade dicts.

    Daily caps applied: max 6 trades/day (matches MAX_SESSION_TRADES).
    Kill-zone enforced.
    """
    if i_end is None:
        i_end = len(df)

    trades = []
    last_entry_i = -10000
    daily_count  = {}

    for i in range(i_start, i_end):
        row = df.iloc[i]
        if not bool(row["is_kill_zone"]):
            continue
        if int(row["et_weekday"]) >= 5:
            continue
        if i - last_entry_i < cooldown_bars:
            continue
        d = row["et_date"]
        if daily_count.get(d, 0) >= 6:
            continue

        sig = scanner_fn(df, i)
        if not sig:
            continue
        trade = simulate_signal(df, i, sig, slip_pts=slip_pts,
                                max_bars=max_bars_per_trade)
        if not trade:
            continue
        trade["candidate"] = label
        trades.append(trade)
        last_entry_i = i
        daily_count[d] = daily_count.get(d, 0) + 1

    return trades


# ------------------------------------------------------------------
# STATS
# ------------------------------------------------------------------

def compute_stats(trades, period_months):
    """Compute summary stats from a list of trade dicts."""
    if not trades:
        return {
            "n_trades": 0, "trades_per_month": 0.0,
            "win_rate": 0.0, "pf": 0.0, "avg_r": 0.0,
            "total_pnl": 0.0, "max_loss_streak": 0,
            "worst_3mo": 0.0, "best_3mo": 0.0,
            "max_dd": 0.0,
        }

    n = len(trades)
    wins = sum(1 for t in trades if t["pnl_dollars"] > 0)
    losses = sum(1 for t in trades if t["pnl_dollars"] < 0)
    gross_win  = sum(t["pnl_dollars"] for t in trades if t["pnl_dollars"] > 0)
    gross_loss = abs(sum(t["pnl_dollars"] for t in trades if t["pnl_dollars"] < 0))
    total = sum(t["pnl_dollars"] for t in trades)
    avg_r = sum(t["pnl_r"] for t in trades) / n

    # Loss streak
    streak = maxstreak = 0
    for t in trades:
        if t["pnl_dollars"] < 0:
            streak += 1
            maxstreak = max(maxstreak, streak)
        else:
            streak = 0

    # Equity curve & max DD
    peak = eq = max_dd = 0.0
    for t in trades:
        eq += t["pnl_dollars"]
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)

    # 3-month rolling (using calendar month buckets)
    df = pd.DataFrame(trades)
    df["t"] = pd.to_datetime(df["time"])
    df["ym"] = df["t"].dt.to_period("M")
    by_month = df.groupby("ym")["pnl_dollars"].sum().sort_index()
    if len(by_month) >= 3:
        rolling = by_month.rolling(3).sum().dropna()
        worst_3 = float(rolling.min()) if not rolling.empty else 0.0
        best_3  = float(rolling.max()) if not rolling.empty else 0.0
    else:
        worst_3 = float(by_month.sum())
        best_3  = worst_3

    return {
        "n_trades":         n,
        "trades_per_month": n / max(period_months, 0.5),
        "win_rate":         100.0 * wins / n,
        "pf":               gross_win / gross_loss if gross_loss > 0 else 9999.0,
        "avg_r":            avg_r,
        "total_pnl":        total,
        "max_loss_streak":  maxstreak,
        "worst_3mo":        worst_3,
        "best_3mo":         best_3,
        "max_dd":           max_dd,
    }


def split_gated(trades, gate="rsi_only"):
    """Split trades by AI gate proxy. gate: rsi_only | tight (rsi+ema)."""
    if gate == "rsi_only":
        return [t for t in trades if t.get("rsi_aligned")]
    return [t for t in trades
            if t.get("rsi_aligned") and t.get("ema_aligned_bias")]


def period_months(df, i_start, i_end):
    t0 = pd.to_datetime(df.iloc[i_start]["time"])
    t1 = pd.to_datetime(df.iloc[max(i_start, i_end - 1)]["time"])
    days = (t1 - t0).total_seconds() / 86400.0
    return max(days / 30.4, 0.5)


def slow_regime_filter(trades, slow_months):
    """Return only trades from months flagged as slow (sweep-quiet)."""
    if not slow_months:
        return []
    s = set(slow_months)
    return [t for t in trades if pd.to_datetime(t["time"]).strftime("%Y-%m") in s]


# ------------------------------------------------------------------
# PERSISTENCE
# ------------------------------------------------------------------

def write_candidate_report(candidate_num, name, results, df, i_split):
    """
    results = {
      "ungated_is": stats, "ungated_oos": stats,
      "gated_rsi_is": stats, "gated_rsi_oos": stats,
      "gated_tight_is": stats, "gated_tight_oos": stats,
      "slow_regime_is": stats, "slow_regime_oos": stats,
      ...optional: slippage_curve_oos: {slip_pts: stats}
    }
    """
    base = "cand_%02d_%s" % (candidate_num, name)
    json_path = os.path.join(REPORT_DIR, base + ".json")
    md_path   = os.path.join(REPORT_DIR, base + ".md")

    with open(json_path, "w") as f:
        json.dump(results, f, indent=2, default=str)

    def _row(label, s):
        if not s or s["n_trades"] == 0:
            return "| %-20s | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |" % label
        return ("| %-20s | %d | %.1f | %.1f%% | %.2f | %+.2f | $%.0f | %d | $%.0f |" %
                (label, s["n_trades"], s["trades_per_month"], s["win_rate"],
                 s["pf"], s["avg_r"], s["total_pnl"], s["max_loss_streak"],
                 s["worst_3mo"]))

    lines = []
    lines.append("# Candidate %d: %s" % (candidate_num, name))
    lines.append("")
    lines.append("Generated: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    lines.append("")
    lines.append("All numbers are cost-modeled: spread + slippage + per-contract commission.")
    lines.append("Slippage: %.1f pt | Commission: $%.2f / RT / contract." % (DEFAULT_SLIP, COMMISSION_PER_RT_MNQ))
    lines.append("")
    lines.append("## Headline (Out-of-Sample, ungated)")
    s = results.get("ungated_oos") or {}
    if s and s.get("n_trades"):
        lines.append("- Trades/mo: **%.1f**" % s["trades_per_month"])
        lines.append("- WR: **%.1f%%**" % s["win_rate"])
        lines.append("- PF: **%.2f**" % s["pf"])
        lines.append("- Total P&L (OOS): **$%.0f**" % s["total_pnl"])
        lines.append("- Max loss streak: %d" % s["max_loss_streak"])
    else:
        lines.append("- No OOS trades generated.")
    lines.append("")
    lines.append("## Full table")
    lines.append("")
    lines.append("| Split | Trades | T/mo | WR | PF | AvgR | Total $ | Max LossStrk | Worst 3mo |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for label, key in [
        ("Ungated IS",   "ungated_is"),
        ("Ungated OOS",  "ungated_oos"),
        ("RSI-gated IS", "gated_rsi_is"),
        ("RSI-gated OOS","gated_rsi_oos"),
        ("Tight-gate IS","gated_tight_is"),
        ("Tight-gate OOS","gated_tight_oos"),
        ("Slow regime IS","slow_regime_is"),
        ("Slow regime OOS","slow_regime_oos"),
    ]:
        lines.append(_row(label, results.get(key)))
    lines.append("")

    # Slippage sensitivity (HF only)
    if "slippage_curve_oos" in results:
        lines.append("## Slippage sensitivity (OOS, ungated)")
        lines.append("")
        lines.append("| Slip pts | Trades | WR | PF | AvgR | Total $ |")
        lines.append("|---|---|---|---|---|---|")
        for slip, s in sorted(results["slippage_curve_oos"].items(), key=lambda x: float(x[0])):
            if not s or s["n_trades"] == 0:
                lines.append("| %s | 0 | n/a | n/a | n/a | $0 |" % slip)
                continue
            lines.append("| %s | %d | %.1f%% | %.2f | %+.2f | $%.0f |" %
                         (slip, s["n_trades"], s["win_rate"], s["pf"],
                          s["avg_r"], s["total_pnl"]))
        lines.append("")

    if "honesty_check" in results:
        lines.append("## Honesty check")
        lines.append("")
        for k in results["honesty_check"]:
            lines.append("- " + k)
        lines.append("")

    with open(md_path, "w") as f:
        f.write("\n".join(lines))
    print("  Wrote: %s" % md_path)


# ------------------------------------------------------------------
# CANDIDATE 1: VWAP REVERSION
# ------------------------------------------------------------------

def scan_vwap_reversion(df, i):
    """
    Fade extreme deviations from session VWAP.
    Trigger: |close - vwap| > 1.5 * ATR14 AND opposite rejection candle present.
    LONG when close >> below VWAP and current bar closes above its midpoint (reversal).
    SHORT when close >> above VWAP and current bar closes below its midpoint.
    Stop: 1.0 * ATR beyond entry. Target: 1.5R (back toward VWAP).
    """
    row = df.iloc[i]
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    dist = float(row["dist_vwap_pts"])
    threshold = 1.5 * atr
    if abs(dist) < threshold:
        return None

    o = float(row["open"]); h = float(row["high"])
    l = float(row["low"]); c = float(row["close"])
    body_mid = (o + c) / 2.0
    bar_mid  = (h + l) / 2.0

    if dist < 0:
        # Price below VWAP; LONG fade. Need bullish rejection (close > bar mid, close > open)
        if c <= o or c <= bar_mid:
            return None
        entry_px = c
        stop_px  = l - max(2.0, 0.25 * atr)
        return {"direction": "LONG", "entry_px": entry_px, "stop_px": stop_px}
    else:
        if c >= o or c <= bar_mid:  # close < bar_mid for short rejection
            return None
        if c >= bar_mid:
            return None
        entry_px = c
        stop_px  = h + max(2.0, 0.25 * atr)
        return {"direction": "SHORT", "entry_px": entry_px, "stop_px": stop_px}


# ------------------------------------------------------------------
# CANDIDATE 2: OPENING-RANGE BREAKOUT (NY)
# ------------------------------------------------------------------

def scan_orb(df, i):
    """
    NY 09:30-09:35 opening range. Trade break of range WITH trend (H4 bias).
    Window: 09:35 ET to 10:30 ET (must trigger by 10:30).
    Stop: opposite side of OR. Target: 1.5R.
    """
    row = df.iloc[i]
    minute = int(row["et_minute"])
    if minute < 9*60 + 35 or minute > 10*60 + 30:
        return None
    # Find today's 09:30 bar (first session bar after 09:30 sharp)
    d = row["et_date"]
    day_mask = df["et_date"] == d
    day_df = df[day_mask]
    or_bars = day_df[(day_df["et_minute"] >= 9*60 + 30) &
                     (day_df["et_minute"] <  9*60 + 35)]
    if or_bars.empty:
        return None
    or_high = float(or_bars["high"].max())
    or_low  = float(or_bars["low"].min())
    or_range = or_high - or_low
    if or_range < 5 or or_range > 80:
        return None

    c = float(row["close"]); o = float(row["open"]); h = float(row["high"]); l = float(row["low"])
    # Trigger: this bar's close breaks beyond OR
    if c > or_high and o <= or_high and row["tf_h4_bullish"]:
        stop_px  = or_low - 1.0
        return {"direction": "LONG", "entry_px": c, "stop_px": stop_px}
    if c < or_low and o >= or_low and row["tf_h4_bearish"]:
        stop_px  = or_high + 1.0
        return {"direction": "SHORT", "entry_px": c, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 3: OB RETEST (H1 order block retest in H4 bias)
# ------------------------------------------------------------------

def scan_ob_retest(df, i):
    """
    Look back 20 bars for a "displacement" candle (body >= 60% range, large move).
    The bar BEFORE the displacement is the order block.
    Enter when current bar retests the OB midpoint with rejection.
    """
    if i < 25:
        return None
    row = df.iloc[i]
    if not (row["tf_h4_bullish"] or row["tf_h4_bearish"]):
        return None
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    look = df.iloc[i-25:i]
    # Largest displacement candle within window
    bodies = (look["close"] - look["open"]).abs()
    if bodies.max() < max(8.0, atr * 1.2):
        return None
    j = int(bodies.idxmax())  # absolute index
    j_loc = j - (i - 25)
    if j_loc < 1 or j_loc >= len(look):
        return None
    disp = df.iloc[j]
    body_ratio = abs(float(disp["close"]) - float(disp["open"])) / max(float(disp["high"]) - float(disp["low"]), 0.01)
    if body_ratio < 0.6:
        return None
    ob = df.iloc[j - 1]
    ob_mid = (float(ob["high"]) + float(ob["low"])) / 2.0
    ob_top = float(ob["high"]); ob_bot = float(ob["low"])

    c = float(row["close"]); o = float(row["open"]); l = float(row["low"]); h = float(row["high"])
    bullish_disp = float(disp["close"]) > float(disp["open"])

    if bullish_disp and row["tf_h4_bullish"]:
        # OB is the last bearish candle before bullish push -> bull continuation retest
        if l <= ob_top and c > o and c > ob_mid:
            entry_px = c
            stop_px  = ob_bot - max(2.0, 0.25 * atr)
            return {"direction": "LONG", "entry_px": entry_px, "stop_px": stop_px}
    if (not bullish_disp) and row["tf_h4_bearish"]:
        if h >= ob_bot and c < o and c < ob_mid:
            entry_px = c
            stop_px  = ob_top + max(2.0, 0.25 * atr)
            return {"direction": "SHORT", "entry_px": entry_px, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 4: STRICT EMA PULLBACK (the "EMA bounce done right")
# ------------------------------------------------------------------

def scan_ema_pullback_strict(df, i):
    """
    Stricter version of EMA bounce:
      - H4 bias required (not just M5 EMAs)
      - Bar must touch EMA20 on M5 (low<=ema20<=high)
      - Bar must close back in bias direction by at least 0.5 * ATR (displacement)
      - Confirmation: next bar's NOT YET — we use this bar as entry trigger
        but only if body_ratio >= 0.5 and EMA20 slope agrees with bias
      - Stop: 1.0 * ATR beyond entry, on opposite side
    """
    row = df.iloc[i]
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    if not (row["tf_h4_bullish"] or row["tf_h4_bearish"]):
        return None
    ema = float(row["ema20"])
    h = float(row["high"]); l = float(row["low"])
    c = float(row["close"]); o = float(row["open"])
    if not (l <= ema <= h):
        return None
    body_ratio = float(row["body_ratio"])
    if body_ratio < 0.5:
        return None
    slope = float(row["ema20_slope"])
    bounce_pts = abs(c - ema)
    min_bounce = max(3.0, 0.5 * atr)
    if bounce_pts < min_bounce:
        return None

    if row["tf_h4_bullish"] and c > o and slope > 0:
        entry_px = c
        stop_px  = l - max(2.0, 0.25 * atr)
        return {"direction": "LONG", "entry_px": entry_px, "stop_px": stop_px}
    if row["tf_h4_bearish"] and c < o and slope < 0:
        entry_px = c
        stop_px  = h + max(2.0, 0.25 * atr)
        return {"direction": "SHORT", "entry_px": entry_px, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 5: LIQUIDITY SWEEP WITHOUT H4 BIAS REQUIREMENT
# ------------------------------------------------------------------

def scan_sweep_no_h4(df, i):
    """
    Sweep of session_high or session_low or prev_day H/L within the last 3 bars.
    Do NOT require H4 bias -- this is the "fill H4_NEUTRAL days" candidate.
    Use local structure (close back inside swept level).
    """
    if i < 10:
        return None
    row = df.iloc[i]
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    # Candidate levels
    levels = []
    sh = float(row["session_high"]); sl = float(row["session_low"])
    pdh = row["prev_day_high"]; pdl = row["prev_day_low"]
    if not np.isnan(pdh):
        levels.append(("HIGH", float(pdh), "PDH"))
        levels.append(("LOW",  float(pdl), "PDL"))
    levels.append(("HIGH", sh, "SH"))
    levels.append(("LOW",  sl, "SL"))

    # Look at the last 3 bars to find a sweep candle
    for ago in range(1, 4):
        bar = df.iloc[i - ago + 1] if ago == 1 else df.iloc[i - ago + 1]
        # we use bars at i, i-1, i-2 — but require confirmation (current bar close beyond level)
    # Simpler: check current bar wick-sweep
    h = float(row["high"]); l = float(row["low"]); c = float(row["close"])
    for side, lvl, _name in levels:
        if lvl <= 0:
            continue
        if side == "HIGH":
            # Sweep above lvl with close back below — SHORT
            wick = h - lvl
            if wick >= 5.0 and c < lvl:
                # Confirmation: at least one prior bar held level
                stop_px = h + max(2.0, 0.25 * atr)
                return {"direction": "SHORT", "entry_px": c, "stop_px": stop_px}
        else:
            wick = lvl - l
            if wick >= 5.0 and c > lvl:
                stop_px = l - max(2.0, 0.25 * atr)
                return {"direction": "LONG", "entry_px": c, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 6: RANGE FADE AT PRIOR SESSION EXTREMES
# ------------------------------------------------------------------

def scan_range_fade(df, i):
    """
    Fade prior-day H/L when:
      - Approach within 5 pts on the wrong side of the level
      - Bar closes back inside (rejection wick > body)
      - No H4 momentum match (we want range conditions)
    Stop: 2 pts beyond rejection wick. Target: 1.5R.
    """
    row = df.iloc[i]
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    pdh = row["prev_day_high"]; pdl = row["prev_day_low"]
    if np.isnan(pdh):
        return None
    pdh = float(pdh); pdl = float(pdl)
    h = float(row["high"]); l = float(row["low"]); c = float(row["close"])
    o = float(row["open"])

    body = abs(c - o)
    wick_top = h - max(c, o)
    wick_bot = min(c, o) - l

    # Long fade of PDL
    if l <= pdl + 2 and c > pdl and wick_bot > body * 1.0:
        stop_px = l - max(2.0, 0.25 * atr)
        return {"direction": "LONG", "entry_px": c, "stop_px": stop_px}
    # Short fade of PDH
    if h >= pdh - 2 and c < pdh and wick_top > body * 1.0:
        stop_px = h + max(2.0, 0.25 * atr)
        return {"direction": "SHORT", "entry_px": c, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 7: MOMENTUM CONTINUATION (with H4 bias)
# ------------------------------------------------------------------

def scan_momentum(df, i):
    """
    Strong displacement candle WITH the H4 bias.
    body_ratio >= 0.7, magnitude >= 1.0 * ATR.
    Enter at close, stop = opposite side wick + buffer.
    """
    row = df.iloc[i]
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    body = abs(float(row["close"]) - float(row["open"]))
    if body < 1.0 * atr:
        return None
    if float(row["body_ratio"]) < 0.7:
        return None
    c = float(row["close"]); o = float(row["open"])
    h = float(row["high"]); l = float(row["low"])

    if c > o and row["tf_h4_bullish"]:
        stop_px = l - max(2.0, 0.25 * atr)
        return {"direction": "LONG", "entry_px": c, "stop_px": stop_px}
    if c < o and row["tf_h4_bearish"]:
        stop_px = h + max(2.0, 0.25 * atr)
        return {"direction": "SHORT", "entry_px": c, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 8: MULTI-TF CONFLUENCE (sweep + momentum + H4 + VWAP-side)
# ------------------------------------------------------------------

def scan_confluence(df, i):
    """
    Take the trade only when sweep_no_h4 AND momentum AND VWAP agree.
    Direction: agreed by all three.
    """
    s1 = scan_sweep_no_h4(df, i)
    s2 = scan_momentum(df, i)
    if not s1 or not s2 or s1["direction"] != s2["direction"]:
        return None
    row = df.iloc[i]
    # VWAP confirms: LONG only when price > VWAP, SHORT when price < VWAP
    if s1["direction"] == "LONG" and float(row["dist_vwap_pts"]) <= 0:
        return None
    if s1["direction"] == "SHORT" and float(row["dist_vwap_pts"]) >= 0:
        return None
    # Use the tighter of the two stops
    if s1["direction"] == "LONG":
        stop_px = max(s1["stop_px"], s2["stop_px"])  # closer to entry
    else:
        stop_px = min(s1["stop_px"], s2["stop_px"])
    return {"direction": s1["direction"], "entry_px": s2["entry_px"], "stop_px": stop_px}


# ------------------------------------------------------------------
# CANDIDATE 10: MICRO MEAN-REVERSION / SCALPING (HF)
# ------------------------------------------------------------------

def scan_micro_meanrev(df, i):
    """
    M5 mean reversion vs short EMA (8-period proxy via ema20 slope).
    Trigger: price extends > 1.0 * ATR from ema20 AND prior bar showed reversal wick.
    Target: 1R (small), stop: 1R = 0.75*ATR.
    Tight, high-frequency.
    """
    if i < 5:
        return None
    row = df.iloc[i]
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    ema = float(row["ema20"])
    c = float(row["close"]); o = float(row["open"]); h = float(row["high"]); l = float(row["low"])
    dist_from_ema = c - ema
    threshold = 1.0 * atr
    prev = df.iloc[i - 1]
    pc = float(prev["close"]); po = float(prev["open"])

    # Stretched above EMA -> SHORT mean revert
    if dist_from_ema > threshold:
        # require prev bar bullish, current bar bearish reversal
        if pc > po and c < o and (h - max(c, o)) > abs(c - o) * 0.5:
            stop_px = h + max(2.0, 0.20 * atr)
            return {"direction": "SHORT", "entry_px": c, "stop_px": stop_px, "r_target": 1.0}
    if dist_from_ema < -threshold:
        if pc < po and c > o and (min(c, o) - l) > abs(c - o) * 0.5:
            stop_px = l - max(2.0, 0.20 * atr)
            return {"direction": "LONG", "entry_px": c, "stop_px": stop_px, "r_target": 1.0}
    return None


# ------------------------------------------------------------------
# CANDIDATE 11: TIME-OF-DAY PATTERNS
# ------------------------------------------------------------------

def scan_time_of_day(df, i):
    """
    Mechanical temporal edge:
      - 09:30 ET (NY open): fade the first 5-min move (reversal hour).
        If 09:30 bar closes > open by >5 pts -> SHORT at 09:35 close
        If 09:30 bar closes < open by >5 pts -> LONG at 09:35 close
      - 10:00 ET: continuation of pre-10am move (mean-revert if very extended).
    """
    row = df.iloc[i]
    minute = int(row["et_minute"])
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    # NY open fade -- the 09:35 close
    if minute == 9*60 + 35:
        # We are AT 09:35 bar (i.e., the 09:30-09:35 bar). Find its components.
        bar0 = row
        o = float(bar0["open"]); c = float(bar0["close"])
        h = float(bar0["high"]); l = float(bar0["low"])
        move = c - o
        if move > 5:
            stop_px = h + max(3.0, 0.3 * atr)
            return {"direction": "SHORT", "entry_px": c, "stop_px": stop_px}
        if move < -5:
            stop_px = l - max(3.0, 0.3 * atr)
            return {"direction": "LONG", "entry_px": c, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 12: VOL EXPANSION BREAKOUT
# ------------------------------------------------------------------

def scan_vol_expansion(df, i):
    """
    Detect compression (range_5 < 0.5 * range_20) then trade the breakout.
    Enter when current bar closes outside the compression range.
    Stop: other side of compression. Target: 1.5R.
    """
    if i < 25:
        return None
    row = df.iloc[i]
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    r5 = float(row["range_5"]); r20 = float(row["range_20"])
    if r20 <= 0:
        return None
    if r5 > 0.45 * r20:
        return None  # not compressed enough
    look = df.iloc[i-5:i]
    comp_high = float(look["high"].max())
    comp_low  = float(look["low"].min())
    if comp_high - comp_low > 20:
        return None  # compression too wide
    c = float(row["close"])
    if c > comp_high:
        stop_px = comp_low - max(2.0, 0.2 * atr)
        return {"direction": "LONG", "entry_px": c, "stop_px": stop_px}
    if c < comp_low:
        stop_px = comp_high + max(2.0, 0.2 * atr)
        return {"direction": "SHORT", "entry_px": c, "stop_px": stop_px}
    return None


# ------------------------------------------------------------------
# CANDIDATE 9: STAT-ARB MNQ vs MES -- NOT POSSIBLE (no MES data)
# ------------------------------------------------------------------

def scan_stat_arb_placeholder(df, i):
    return None


CANDIDATES = [
    (1,  "vwap_reversion",      scan_vwap_reversion,      False),
    (2,  "opening_range_break", scan_orb,                 False),
    (3,  "ob_retest",           scan_ob_retest,           False),
    (4,  "ema_pullback_strict", scan_ema_pullback_strict, False),
    (5,  "sweep_no_h4",         scan_sweep_no_h4,         False),
    (6,  "range_fade",          scan_range_fade,          False),
    (7,  "momentum_continuation", scan_momentum,          False),
    (8,  "multi_tf_confluence", scan_confluence,          False),
    (9,  "stat_arb_mnq_mes",    scan_stat_arb_placeholder, True),
    (10, "micro_meanrev",       scan_micro_meanrev,       True),
    (11, "time_of_day",         scan_time_of_day,         True),
    (12, "vol_expansion",       scan_vol_expansion,       True),
]


# ------------------------------------------------------------------
# SLOW-REGIME LABELING
# Use months where the CURRENT sweep produces < 5 trades as "slow".
# We approximate this from the existing system's historical performance.
# ------------------------------------------------------------------

def compute_slow_months(df):
    """
    Slow regime = months where ATR(M5) median is in the bottom 33% across all
    months in the dataset. Proxy for low-volatility regimes where sweep underfires.
    """
    df = df.copy()
    df["ym"] = pd.to_datetime(df["time"]).dt.to_period("M")
    monthly_atr = df.groupby("ym")["atr14"].median()
    threshold = monthly_atr.quantile(0.33)
    slow = monthly_atr[monthly_atr <= threshold].index
    return sorted([str(m) for m in slow])


# ------------------------------------------------------------------
# MAIN RUNNER
# ------------------------------------------------------------------

def run_single_candidate(df, num, name, scanner, hf):
    print("=" * 70)
    print("CANDIDATE %d: %s%s" % (num, name, "  [HF]" if hf else ""))
    print("=" * 70)

    if num == 9:
        # No MES data available -> we cannot honestly test stat-arb
        results = {
            "ungated_is": None, "ungated_oos": None,
            "honesty_check": [
                "STAT-ARB MNQ/MES CANNOT BE TESTED: no MES contract data file in backtesting/ folder.",
                "To run: export MES 1-min bars from NT8 in the same format (MES MM-YY.Last.txt) "
                "into backtesting/. Then re-run this script. The stat-arb scanner would compute "
                "rolling correlation between MNQ and MES, detect divergences > 2 sigma, and fade.",
                "Result: SKIPPED -- not a winner or loser, just untestable with current data.",
            ],
        }
        write_candidate_report(num, name, results, df, 0)
        return results

    n = len(df)
    i_split = int(n * (1.0 - OOS_FRACTION))
    print("  Walking IS bars %d..%d" % (200, i_split))
    is_trades = run_candidate(df, scanner, name, slip_pts=DEFAULT_SLIP,
                              i_start=200, i_end=i_split)
    print("  IS trades: %d" % len(is_trades))
    print("  Walking OOS bars %d..%d" % (i_split, n))
    oos_trades = run_candidate(df, scanner, name, slip_pts=DEFAULT_SLIP,
                               i_start=i_split, i_end=n)
    print("  OOS trades: %d" % len(oos_trades))

    is_months  = period_months(df, 200, i_split)
    oos_months = period_months(df, i_split, n)
    slow_ms    = compute_slow_months(df)

    results = {
        "is_months":  round(is_months,  2),
        "oos_months": round(oos_months, 2),
        "ungated_is":     compute_stats(is_trades, is_months),
        "ungated_oos":    compute_stats(oos_trades, oos_months),
        "gated_rsi_is":   compute_stats(split_gated(is_trades,  "rsi_only"), is_months),
        "gated_rsi_oos":  compute_stats(split_gated(oos_trades, "rsi_only"), oos_months),
        "gated_tight_is":  compute_stats(split_gated(is_trades,  "tight"), is_months),
        "gated_tight_oos": compute_stats(split_gated(oos_trades, "tight"), oos_months),
        "slow_regime_is":  compute_stats(slow_regime_filter(is_trades,  slow_ms),
                                          max(is_months  * 0.33, 0.5)),
        "slow_regime_oos": compute_stats(slow_regime_filter(oos_trades, slow_ms),
                                          max(oos_months * 0.33, 0.5)),
    }

    # Slippage sensitivity for HF candidates
    if hf:
        print("  Running slippage sensitivity on OOS...")
        curve = {}
        for slip in [0.5, 1.0, 2.0, 3.0, 4.0]:
            oos_t = run_candidate(df, scanner, name, slip_pts=slip,
                                  i_start=i_split, i_end=n)
            curve[str(slip)] = compute_stats(oos_t, oos_months)
            print("    slip=%.1f -> %d trades, WR %.1f%%, $%.0f" %
                  (slip, curve[str(slip)]["n_trades"],
                   curve[str(slip)]["win_rate"],
                   curve[str(slip)]["total_pnl"]))
        results["slippage_curve_oos"] = curve

    write_candidate_report(num, name, results, df, i_split)
    # Save raw trades for later combination analysis
    trades_path = os.path.join(REPORT_DIR, "cand_%02d_%s_trades.json" % (num, name))
    with open(trades_path, "w") as f:
        json.dump({"is": is_trades, "oos": oos_trades}, f, default=str)

    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", type=int, default=None,
                        help="Run only one candidate (1-12)")
    parser.add_argument("--reload", action="store_true",
                        help="Force re-load NT8 data from .txt files")
    args = parser.parse_args()

    print("Loading 16-month NT8 export...")
    data = load_data(force_reload=args.reload)
    df_m5_raw = data["df_m5"]
    df_h1     = data["df_h1"]
    df_h4     = data["df_h4"]
    print("  M5 bars: %d (%s to %s)" % (
        len(df_m5_raw), df_m5_raw.iloc[0]["time"], df_m5_raw.iloc[-1]["time"]))

    df = precompute_indicators(df_m5_raw, df_h1, df_h4)

    if args.candidate:
        for num, name, scanner, hf in CANDIDATES:
            if num == args.candidate:
                run_single_candidate(df, num, name, scanner, hf)
                return
        print("Candidate %d not found" % args.candidate)
        return

    print("\nRunning all candidates...\n")
    all_results = {}
    for num, name, scanner, hf in CANDIDATES:
        try:
            r = run_single_candidate(df, num, name, scanner, hf)
            all_results[num] = {"name": name, **r}
        except Exception as e:
            import traceback
            print("CANDIDATE %d FAILED: %s" % (num, e))
            traceback.print_exc()
            all_results[num] = {"name": name, "error": str(e)}

    summary_path = os.path.join(REPORT_DIR, "_summary_all.json")
    with open(summary_path, "w") as f:
        json.dump(all_results, f, indent=2, default=str)
    print("\nAll candidate runs complete. Summary: %s" % summary_path)


if __name__ == "__main__":
    main()
