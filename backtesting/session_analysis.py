"""
Per-session performance analysis on the corrected backtest engine.

Runs two passes on the full NT8 dataset:
  Pass A: slippage=0.0  (approximates old no-slippage numbers)
  Pass B: slippage=1.5  (corrected: regime-aware latency slippage)

Both passes:
  - Spread still modeled (SPREAD_POINTS=0.25 each side, always was)
  - AFTERNOON session force-enabled for this analysis only
  - MFFU disabled (full dataset scan)
  - Sweep-only (EMA_BOUNCE off)
  - Confluence threshold = 90

Per session reported:
  - trades, trades/month, WR, PF, avg_R, total $, max loss streak
  - AI-gated subset (ema_matches_bias proxy)
  - Slow-regime subset (slip_mult < 0.8 = bar_range < 0.8xATR)

Run: python backtesting/session_analysis.py
"""

import sys
import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

# ── Force-enable afternoon session FOR THIS ANALYSIS ONLY ──────────────────
import config as _cfg
_orig_afternoon = _cfg.AFTERNOON_SESSION_ENABLED
_cfg.AFTERNOON_SESSION_ENABLED = True

import pandas as pd
from backtesting.backtest_engine import NinjaKingBacktester, load_nt8_export

# ── Load NT8 data ──────────────────────────────────────────────────────────
print()
print("  SESSION PERFORMANCE ANALYSIS -- CORRECTED BACKTEST ENGINE")
print("  " + "=" * 60)

folder = PROJECT_ROOT + "/backtesting"
print()
data = load_nt8_export(folder)
df_m5 = data["df_m5"]
df_h1 = data["df_h1"]
df_h4 = data["df_h4"]

start  = df_m5["time"].min()
end    = df_m5["time"].max()
months = max(1, (pd.to_datetime(end) - pd.to_datetime(start)).days / 30.44)

print()
print("  Dataset: %s to %s  (%.1f months)" % (
    str(start)[:10], str(end)[:10], months))

# ── Run backtests ──────────────────────────────────────────────────────────

def run_pass(slippage, label):
    print()
    print("  --- Pass: %s (slippage=%.1fpt) ---" % (label, slippage))
    bt = NinjaKingBacktester(
        start_date=start, end_date=end,
        starting_balance=50000, min_confluence=90,
        disable_mffu=True, include_ema_bounce=False,
        slippage_pts=slippage,
    )
    bt.df_m5 = df_m5.copy()
    bt.df_h1 = df_h1.copy()
    bt.df_h4 = df_h4.copy()
    bt.start_date = pd.to_datetime(start)
    bt.end_date   = pd.to_datetime(end)
    bt.run()
    return bt.trades


trades_noSlip = run_pass(0.0,  "No-slippage  (old approximation)")
trades_correc = run_pass(1.5,  "1.5pt slippage (corrected)")

# ── Analysis helpers ───────────────────────────────────────────────────────

SESSION_ORDER = ["LONDON", "PRE_NY", "NY_OPEN", "AFTERNOON"]

def _pf(wins_usd, losses_usd):
    if losses_usd <= 0:
        return 9999.0
    return wins_usd / losses_usd

def _max_streak(trades):
    ms, cur = 0, 0
    for t in trades:
        if t["pnl_dollars"] < 0:
            cur += 1
            ms = max(ms, cur)
        else:
            cur = 0
    return ms

def session_stats(trades, base_slip):
    """Return per-session metric dict."""
    by_sess = {}
    for t in trades:
        s = t.get("session", "UNKNOWN")
        by_sess.setdefault(s, []).append(t)

    out = {}
    for sess in SESSION_ORDER:
        grp = by_sess.get(sess, [])
        if not grp:
            out[sess] = None
            continue

        wins   = [t for t in grp if t["pnl_dollars"] > 0]
        losses = [t for t in grp if t["pnl_dollars"] < 0]
        wl     = len(wins) + len(losses)
        wr     = (len(wins) / wl * 100) if wl > 0 else 0.0
        gw     = sum(t["pnl_dollars"] for t in wins)
        gl     = abs(sum(t["pnl_dollars"] for t in losses))
        pf     = _pf(gw, gl)
        avg_r  = sum(t["pnl_r"] for t in grp) / len(grp)
        total_usd = sum(t["pnl_dollars"] for t in grp)
        streak = _max_streak(grp)

        # ── AI-gated (ema_matches_bias proxy) ──────────────────────────
        ai = [t for t in grp if t.get("ema_matches_bias")]
        ai_w = [t for t in ai if t["pnl_dollars"] > 0]
        ai_l = [t for t in ai if t["pnl_dollars"] < 0]
        ai_wl = len(ai_w) + len(ai_l)
        ai_wr = (len(ai_w) / ai_wl * 100) if ai_wl > 0 else 0.0
        ai_gw = sum(t["pnl_dollars"] for t in ai_w)
        ai_gl = abs(sum(t["pnl_dollars"] for t in ai_l))
        ai_pf = _pf(ai_gw, ai_gl)
        ai_pnl = sum(t["pnl_dollars"] for t in ai)
        ai_avg_r = sum(t["pnl_r"] for t in ai) / len(ai) if ai else 0.0

        # ── Slow regime (slip_mult < 0.8 when base>0; else use ATR proxy) ──
        # slip_mult = slippage_pts / base_slip  →  slow if slip_mult < 0.8
        # When base_slip=0, slippage_pts=0 for all; use ema_aligned as rough proxy.
        if base_slip > 0:
            slow = [t for t in grp
                    if t.get("slippage_pts", 999) < base_slip * 0.8]
        else:
            # No regime signal from slippage; skip slow-regime for this pass
            slow = []

        sl_w  = [t for t in slow if t["pnl_dollars"] > 0]
        sl_l  = [t for t in slow if t["pnl_dollars"] < 0]
        sl_wl = len(sl_w) + len(sl_l)
        sl_wr = (len(sl_w) / sl_wl * 100) if sl_wl > 0 else 0.0
        sl_gw = sum(t["pnl_dollars"] for t in sl_w)
        sl_gl = abs(sum(t["pnl_dollars"] for t in sl_l))
        sl_pf = _pf(sl_gw, sl_gl)

        out[sess] = {
            # All trades
            "n":        len(grp),
            "pm":       len(grp) / months,
            "wr":       wr,
            "pf":       pf,
            "avg_r":    avg_r,
            "total$":   total_usd,
            "streak":   streak,
            # AI-gated
            "ai_n":    len(ai),
            "ai_pm":   len(ai) / months,
            "ai_wr":   ai_wr,
            "ai_pf":   ai_pf,
            "ai_pnl":  ai_pnl,
            "ai_avg_r": ai_avg_r,
            # Slow regime
            "slow_n":  len(slow),
            "slow_pm": len(slow) / months,
            "slow_wr": sl_wr,
            "slow_pf": sl_pf,
        }
    return out

stats_noSlip = session_stats(trades_noSlip, base_slip=0.0)
stats_correc = session_stats(trades_correc, base_slip=1.5)

# ── Print helpers ──────────────────────────────────────────────────────────

def pf_str(v):
    return "%.2f" % v if v < 9999 else ">999"

def sep():
    print("  " + "-" * 76)

def hdr(title):
    print()
    print("  " + "=" * 76)
    print("  %s" % title)
    print("  " + "=" * 76)

# ── TABLE 1: Before vs After per session (slippage impact) ────────────────
hdr("TABLE 1 — Before vs After Slippage  (all trades, spread always on)")

COL = "  %-12s %5s %6s %7s %6s %9s %7s"
print(COL % ("SESSION", "N", "N/mo", "WR%", "PF", "Total$", "MaxStr"))
sep()

for sess in SESSION_ORDER:
    ns = stats_noSlip[sess]
    co = stats_correc[sess]
    if ns is None and co is None:
        continue
    label = sess + " (0pt)"
    row   = ns or {"n":0,"pm":0,"wr":0,"pf":0,"total$":0,"streak":0}
    print(COL % (
        label, row["n"], "%.1f" % row["pm"],
        "%.1f%%" % row["wr"], pf_str(row["pf"]),
        "$%+.0f" % row["total$"], row["streak"]
    ))
    label2 = sess + " (1.5pt)"
    row2   = co or {"n":0,"pm":0,"wr":0,"pf":0,"total$":0,"streak":0}
    print(COL % (
        label2, row2["n"], "%.1f" % row2["pm"],
        "%.1f%%" % row2["wr"], pf_str(row2["pf"]),
        "$%+.0f" % row2["total$"], row2["streak"]
    ))
    sep()

# ── TABLE 2: Corrected-engine session deep dive ───────────────────────────
hdr("TABLE 2 — CORRECTED ENGINE (1.5pt slippage)  Full session breakdown")

print(COL % ("SESSION", "N", "N/mo", "WR%", "PF", "Total$", "AvgR"))
sep()

for sess in SESSION_ORDER:
    s = stats_correc[sess]
    if s is None:
        print("  %-12s  --- no trades ---" % sess)
        continue
    print(COL % (
        sess, s["n"], "%.1f" % s["pm"],
        "%.1f%%" % s["wr"], pf_str(s["pf"]),
        "$%+.0f" % s["total$"], "%.2fR" % s["avg_r"]
    ))

# ── TABLE 3: AI-gated (ema_matches_bias) ──────────────────────────────────
hdr("TABLE 3 — AI-GATED (ema_matches_bias, 1.5pt slippage)")
print("  (Subset of trades where H4 EMA stack + RSI aligned with trade direction)")
print()

COL2 = "  %-12s %5s %6s %7s %6s %9s %7s"
print(COL2 % ("SESSION", "N(ai)", "N/mo", "WR%", "PF", "Total$", "AvgR"))
sep()

for sess in SESSION_ORDER:
    s = stats_correc[sess]
    if s is None:
        print("  %-12s  --- no trades ---" % sess)
        continue
    print(COL2 % (
        sess,
        s["ai_n"], "%.1f" % s["ai_pm"],
        "%.1f%%" % s["ai_wr"], pf_str(s["ai_pf"]),
        "$%+.0f" % s["ai_pnl"], "%.2fR" % s["ai_avg_r"]
    ))

# ── TABLE 4: Slow-regime subset (slippage-based, 1.5pt run only) ─────────
hdr("TABLE 4 — SLOW-REGIME TRADES (1.5pt run, slip_mult < 0.8 = bar_range < 0.8*ATR)")
print("  (Quiet market conditions; most dangerous regime for sweep setups)")
print()

COL3 = "  %-12s %8s %8s %7s %6s"
print(COL3 % ("SESSION", "N(slow)", "N/mo", "WR%", "PF"))
sep()

for sess in SESSION_ORDER:
    s = stats_correc[sess]
    if s is None:
        print("  %-12s  --- no trades ---" % sess)
        continue
    if s["slow_n"] == 0:
        print("  %-12s  0 slow-regime trades" % sess)
        continue
    print(COL3 % (
        sess, s["slow_n"], "%.1f" % s["slow_pm"],
        "%.1f%%" % s["slow_wr"], pf_str(s["slow_pf"])
    ))

# ── Summary answers ────────────────────────────────────────────────────────
hdr("SUMMARY — direct answers to the four questions")

co = stats_correc
ns = stats_noSlip

print()
print("  Q1. Was NY_OPEN actually worse than London/PRE_NY, or did no-slippage")
print("      make it look worse?")
print()
for sess in ["LONDON", "PRE_NY", "NY_OPEN"]:
    n0 = ns[sess]
    n1 = co[sess]
    if not n0 or not n1:
        continue
    pf_delta = (n1["pf"] - n0["pf"]) if n0["pf"] < 9999 and n1["pf"] < 9999 else 0
    print("    %-10s  0pt: WR=%.1f%% PF=%s  |  1.5pt: WR=%.1f%% PF=%s  (delta PF %+.2f)" % (
        sess,
        n0["wr"], pf_str(n0["pf"]),
        n1["wr"], pf_str(n1["pf"]),
        pf_delta
    ))

print()
print("  Q2. If NY_OPEN added back: how many more trades/month?")
ny = co["NY_OPEN"]
if ny:
    total_cur = sum(co[s]["pm"] for s in ["LONDON","PRE_NY"] if co[s])
    ny_ai_pm  = ny["ai_pm"]
    ny_slow_pm = ny["slow_pm"]
    print("    NY_OPEN (all):         +%.1f trades/month" % ny["pm"])
    print("    NY_OPEN (AI-gated):    +%.1f trades/month" % ny_ai_pm)
    print("    NY_OPEN (slow-regime): +%.1f trades/month (subset of above)" % ny_slow_pm)
    print("    Current London+PRE_NY: %.1f trades/month" % total_cur)
    print("    Combined if NY added:  %.1f trades/month" % (total_cur + ny["pm"]))

print()
print("  Q3. Does NY_OPEN stay above deployable bar (PF 4+) after slippage?")
if ny:
    verdict = "YES" if ny["pf"] >= 4.0 else "NO"
    ai_v    = "YES" if ny["ai_pf"] >= 4.0 else "NO"
    print("    NY_OPEN (all):      PF=%-6s  -- %s" % (pf_str(ny["pf"]),  verdict))
    print("    NY_OPEN (AI-gated): PF=%-6s  -- %s" % (pf_str(ny["ai_pf"]), ai_v))

print()
print("  Q4. Afternoon session -- PF4+ bar?")
aft = co["AFTERNOON"]
if aft:
    verdict = "YES" if aft["pf"] >= 4.0 else "NO"
    ai_v    = "YES" if aft["ai_pf"] >= 4.0 else "NO"
    print("    AFTERNOON (all):      n=%d  WR=%.1f%%  PF=%s  -- %s" % (
        aft["n"], aft["wr"], pf_str(aft["pf"]), verdict))
    print("    AFTERNOON (AI-gated): n=%d  WR=%.1f%%  PF=%s  -- %s" % (
        aft["ai_n"], aft["ai_wr"], pf_str(aft["ai_pf"]), ai_v))
    print("    NOTE: Afternoon overlaps FOMC/EIA windows. Even if PF4+,")
    print("    event-gate exposure requires manual approval before enabling.")
else:
    print("    AFTERNOON: no trades in dataset (session was force-enabled but no setups cleared)")

print()
print("  " + "=" * 76)

# Restore config
_cfg.AFTERNOON_SESSION_ENABLED = _orig_afternoon
