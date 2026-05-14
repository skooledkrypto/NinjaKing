"""
NinjaKing Parameter Optimization — Sprint 8+
Uses the existing NinjaKingBacktester engine (with its fast H4/H1 caching)
and patches config/functions between runs for each test variant.

Run: python backtesting/optimize.py
"""

import os, sys, re, importlib
from datetime import datetime
import pandas as pd

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
os.chdir(PROJECT_ROOT)

import logging
logging.basicConfig(level=logging.ERROR)   # suppress h4_bias warnings during opt

# ── Load NT8 data once ────────────────────────────────────────────────────────
from backtesting.backtest_engine import load_nt8_export, NinjaKingBacktester
from monitoring.performance import compute_summary

FOLDER = os.path.join(PROJECT_ROOT, "backtesting")

print()
print("=" * 70)
print("  NINJAKNG PARAMETER OPTIMIZATION")
print("  Loading NT8 data (all contracts)...")
print("=" * 70)

data  = load_nt8_export(FOLDER)
df_m5 = data["df_m5"]
df_h1 = data["df_h1"]
df_h4 = data["df_h4"]

start  = pd.to_datetime(df_m5["time"].min())
end    = pd.to_datetime(df_m5["time"].max())
months = max(1.0, (end - start).days / 30.44)

print()
print(f"  Period : {str(start)[:10]}  ->  {str(end)[:10]}  ({months:.1f} months)")
print(f"  M5: {len(df_m5):,}  |  H1: {len(df_h1):,}  |  H4: {len(df_h4):,}")
print()


# ── Core runner ───────────────────────────────────────────────────────────────

def run_with(label, threshold=90, patch_fn=None, unpatch_fn=None):
    """
    Run a full backtest on the pre-loaded NT8 data.
    patch_fn / unpatch_fn: called before / after the run to toggle param changes.
    Returns (NinjaKingBacktester, summary_dict).
    """
    if patch_fn:
        patch_fn()

    # Force re-import of modules that read config at function call time
    import analysis.m5_entry as m5mod
    import analysis.confluence_scorer as cfmod
    importlib.reload(m5mod)
    importlib.reload(cfmod)

    bt = NinjaKingBacktester(
        start_date=start, end_date=end,
        starting_balance=50000, min_confluence=threshold,
        disable_mffu=True,
    )
    bt.df_m5 = df_m5.copy()
    bt.df_h1 = df_h1.copy()
    bt.df_h4 = df_h4.copy()
    bt.start_date = start
    bt.end_date   = end

    print(f"  [{label}] running...", flush=True)
    try:
        bt.run()
    except Exception as e:
        print(f"    ERROR: {e}")
        import traceback; traceback.print_exc()

    s = compute_summary(bt.trades)
    s["trades_mo"]  = s["total_trades"] / months
    s["mo_pnl"]     = s["total_pnl_dollars"] / months

    pf_str = "N/A" if s["profit_factor"] >= 9999 else f"{s['profit_factor']:.2f}"
    print(f"    -> {s['total_trades']} trades  |  {s['win_rate_pct']:.1f}% WR  |  "
          f"${s['mo_pnl']:.0f}/mo  |  PF {pf_str}",
          flush=True)

    if unpatch_fn:
        unpatch_fn()

    return bt, s


# ── Config patchers ───────────────────────────────────────────────────────────

import config as cfg_mod

def _patch_wick(val):
    def patch():
        cfg_mod.SWEEP_WICK_MIN_POINTS = val
    def unpatch():
        cfg_mod.SWEEP_WICK_MIN_POINTS = 5
    return patch, unpatch

def _patch_disp_window(val):
    """
    Patch the displacement window by monkey-patching detect_displacement
    in the m5_entry module to use a wider scan window.
    """
    import analysis.m5_entry as m5mod
    _orig = m5mod.detect_displacement

    def patched_detect_displacement(df_m5, sweep):
        from config import (
            DISPLACEMENT_BODY_RATIO_MIN, DISPLACEMENT_CANDLE_COUNT_MIN,
            DISPLACEMENT_POINTS_MIN, ATR_DISPLACEMENT_MIN,
        )
        from analysis.technical_indicators import calculate_atr, calculate_volume_ratio

        result = {
            "detected": False, "direction": "NONE",
            "magnitude_points": 0.0, "candle_count": 0,
            "volume_confirmed": False, "atr_validated": False,
        }
        if not sweep.get("detected") or df_m5 is None or len(df_m5) < 10:
            return result

        sweep_type  = sweep["type"]
        expected    = "BEARISH" if sweep_type == "SWEEP_HIGH" else "BULLISH"
        candles_ago = sweep.get("candles_ago", 1)
        window_start = max(0, len(df_m5) - candles_ago - val)   # <-- patched
        window = df_m5.iloc[window_start:len(df_m5)].copy()

        if len(window) < 2:
            return result

        sweep_extreme = float(
            df_m5.iloc[-candles_ago]["high"] if sweep_type == "SWEEP_HIGH"
            else df_m5.iloc[-candles_ago]["low"]
        )
        current_close = float(df_m5.iloc[-1]["close"])
        total_move = (sweep_extreme - current_close) if expected == "BEARISH" else (current_close - sweep_extreme)

        qualifying = []
        for idx in window.index:
            bar  = window.loc[idx]
            body = abs(float(bar["close"]) - float(bar["open"]))
            rng  = float(bar["high"]) - float(bar["low"])
            if rng == 0:
                continue
            ratio  = body / rng
            is_b   = float(bar["close"]) > float(bar["open"])
            is_br  = float(bar["close"]) < float(bar["open"])
            q = (ratio >= DISPLACEMENT_BODY_RATIO_MIN and
                 ((expected == "BULLISH" and is_b) or (expected == "BEARISH" and is_br)))
            ss = ratio >= 0.75 and body >= DISPLACEMENT_POINTS_MIN
            if q or ss:
                qualifying.append(idx)

        if not qualifying:
            return result

        vol_ratio     = calculate_volume_ratio(df_m5, 20)
        atr_series    = calculate_atr(df_m5, 14)
        atr_val       = float(atr_series.iloc[-1]) if not atr_series.empty else 0.0

        single_strong = any(
            abs(float(df_m5.loc[i, "close"]) - float(df_m5.loc[i, "open"])) >= DISPLACEMENT_POINTS_MIN and
            abs(float(df_m5.loc[i, "close"]) - float(df_m5.loc[i, "open"])) /
            max(float(df_m5.loc[i, "high"]) - float(df_m5.loc[i, "low"]), 0.01) >= 0.75
            for i in qualifying
        ) if qualifying else False

        detected = (
            (len(qualifying) >= DISPLACEMENT_CANDLE_COUNT_MIN or single_strong) and
            total_move >= DISPLACEMENT_POINTS_MIN
        )
        result.update({
            "detected": detected, "direction": expected if detected else "NONE",
            "magnitude_points": total_move, "candle_count": len(qualifying),
            "volume_confirmed": vol_ratio >= 1.2,
            "atr_validated": atr_val > 0 and total_move >= atr_val * ATR_DISPLACEMENT_MIN,
        })
        return result

    def patch():
        m5mod.detect_displacement = patched_detect_displacement

    def unpatch():
        m5mod.detect_displacement = _orig

    return patch, unpatch


def _patch_prev_session_levels():
    """
    Add previous-day H/L and weekly open as sweep targets.
    Patches detect_liquidity_sweep to include these levels.
    """
    import analysis.m5_entry as m5mod
    import pytz
    from datetime import timedelta
    EASTERN = pytz.timezone("America/New_York")
    _orig = m5mod.detect_liquidity_sweep

    def patched_sweep(df_m5, overnight_range, orb_high=0.0, orb_low=0.0):
        # Run original first
        result = _orig(df_m5, overnight_range, orb_high, orb_low)
        if result["detected"]:
            return result  # already found something

        from config import SWEEP_WICK_MIN_POINTS, SWEEP_WICK_STRONG
        if df_m5 is None or len(df_m5) < 4:
            return result

        # Compute prev day H/L and weekly open from the M5 slice
        try:
            df = df_m5.copy()
            df["time"] = pd.to_datetime(df["time"])
            if df["time"].dt.tz is None:
                df["time"] = df["time"].dt.tz_localize("America/New_York",
                                                        ambiguous="NaT", nonexistent="NaT")
            df = df.dropna(subset=["time"])
            if df.empty:
                return result

            last_ts   = df["time"].iloc[-1]
            yesterday = (last_ts - timedelta(days=1)).date()
            week_start = (last_ts - timedelta(days=last_ts.weekday())).date()

            prev_bars = df[df["time"].dt.date == yesterday]
            week_bars = df[df["time"].dt.date >= week_start]

            extra = []
            if not prev_bars.empty:
                extra.append(("SWEEP_HIGH", float(prev_bars["high"].max()), "PREV_DAY_HIGH", False))
                extra.append(("SWEEP_LOW",  float(prev_bars["low"].min()),  "PREV_DAY_LOW",  False))
            if not week_bars.empty:
                wo = float(week_bars.iloc[0]["open"])
                extra.append(("SWEEP_HIGH", wo, "WEEKLY_OPEN", False))
                extra.append(("SWEEP_LOW",  wo, "WEEKLY_OPEN", False))

            for candles_ago in range(1, 4):
                if candles_ago >= len(df_m5):
                    break
                bar = df_m5.iloc[-candles_ago]
                for sweep_type, level, ttype, is_orb in extra:
                    if level <= 0:
                        continue
                    if sweep_type == "SWEEP_HIGH":
                        wick = float(bar["high"]) - level
                        if wick >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) < level:
                            return {
                                "detected": True, "type": "SWEEP_HIGH",
                                "swept_level": level, "wick_points": wick,
                                "candles_ago": candles_ago,
                                "strength": "STRONG" if wick >= SWEEP_WICK_STRONG else "MODERATE",
                                "target_type": ttype, "orb_bonus": is_orb,
                            }
                    else:
                        wick = level - float(bar["low"])
                        if wick >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) > level:
                            return {
                                "detected": True, "type": "SWEEP_LOW",
                                "swept_level": level, "wick_points": wick,
                                "candles_ago": candles_ago,
                                "strength": "STRONG" if wick >= SWEEP_WICK_STRONG else "MODERATE",
                                "target_type": ttype, "orb_bonus": is_orb,
                            }
        except Exception:
            pass
        return result

    def patch():
        m5mod.detect_liquidity_sweep = patched_sweep

    def unpatch():
        m5mod.detect_liquidity_sweep = _orig

    return patch, unpatch


def _patch_ob_retest():
    """
    Add OB Retest as Pattern 2 by patching scan_all_setups.
    OB Retest: price touches unmitigated H1 OB with rejection candle,
    no sweep required. Scored via custom scorer, threshold 90.
    """
    import analysis.m5_entry as m5mod
    import analysis.h1_structure as h1mod
    _orig_scan = m5mod.scan_all_setups

    def patched_scan(df_m5, h4_bias, overnight_range, tech_context):
        setups = _orig_scan(df_m5, h4_bias, overnight_range, tech_context)
        if setups:
            return setups  # P1 already found, skip P2

        # Pattern 2: OB Retest
        bias = h4_bias.get("bias", "NEUTRAL")
        if bias == "NEUTRAL" or df_m5 is None or len(df_m5) < 10:
            return setups

        from analysis.technical_indicators import calculate_atr
        from config import ATR_STOP_MULTIPLIER

        # We need H1 OBs — re-derive them from the tech_context embedded data
        # (h4_bias is passed but h1_analysis is NOT passed to scan_all_setups)
        # We can't get H1 OBs here without h1_analysis being passed.
        # Workaround: look for OB signals in M5 structure as a proxy.
        # A bullish OB on M5: last bearish candle before 3+ bullish candles in recent bars.
        try:
            atr_val = float(calculate_atr(df_m5, 14).iloc[-1])
        except Exception:
            return setups

        n     = len(df_m5)
        price = float(df_m5.iloc[-1]["close"])

        for i in range(max(1, n-30), n-4):
            c = df_m5.iloc[i]
            body = abs(float(c["close"]) - float(c["open"]))
            rng  = float(c["high"]) - float(c["low"])
            if rng == 0 or body / rng < 0.40:
                continue

            # Bullish OB candidate (bearish candle before bullish impulse)
            if bias == "BULLISH" and float(c["close"]) < float(c["open"]):
                impulse = df_m5.iloc[i+1:min(n, i+6)]
                bull_count = (impulse["close"] > impulse["open"]).sum()
                if bull_count < 3:
                    continue

                ob_h, ob_l = float(c["high"]), float(c["low"])
                ob_mid     = (ob_h + ob_l) / 2

                # Check if current price is touching or inside OB
                curr_low = float(df_m5.iloc[-1]["low"])
                if not (curr_low <= ob_h + 2.0 and curr_low >= ob_l - 5.0):
                    continue

                # Rejection: wick into OB, close above mid
                rej_wick = ob_h - curr_low
                if rej_wick < 2.0 or price <= ob_mid:
                    continue

                entry_px   = ob_mid + (ob_h - ob_mid) * 0.25
                stop_loss  = ob_l - atr_val * ATR_STOP_MULTIPLIER
                risk_pts   = entry_px - stop_loss
                if risk_pts <= 0:
                    continue

                # Build a synthetic setup that the confluence scorer can handle
                # Map as: sweep=detected(OB touch), displacement=rejection candle
                fake_sweep = {
                    "detected": True, "type": "SWEEP_LOW",
                    "swept_level": ob_l, "wick_points": rej_wick,
                    "candles_ago": 1, "strength": "STRONG" if rej_wick >= 7 else "MODERATE",
                    "target_type": "OB_LEVEL", "orb_bonus": False,
                }
                fake_disp = {
                    "detected": True, "direction": "BULLISH",
                    "magnitude_points": rej_wick, "candle_count": 1,
                    "volume_confirmed": True, "atr_validated": True,
                }
                from config import ATR_STOP_MULTIPLIER as ASM, TP1_R, TP2_R, TP3_R
                fake_fvg = {
                    "found": True, "entry_price": round(entry_px, 2),
                    "stop_loss": round(stop_loss, 2), "fvg_high": ob_h,
                    "fvg_low": ob_l, "risk_points": round(risk_pts, 2),
                    "rr_to_tp1": round(entry_px + risk_pts * TP1_R, 2),
                    "rr_to_tp2": round(entry_px + risk_pts * TP2_R, 2),
                    "rr_to_tp3": round(entry_px + risk_pts * TP3_R, 2),
                    "method": "OB_RETEST",
                }
                setups.append({
                    "sweep": fake_sweep, "displacement": fake_disp,
                    "entry_fvg": fake_fvg,
                    "pattern": "OB_RETEST", "entry_method": "OB_RETEST",
                })
                return setups

            # Bearish OB candidate (bullish candle before bearish impulse)
            elif bias == "BEARISH" and float(c["close"]) > float(c["open"]):
                impulse = df_m5.iloc[i+1:min(n, i+6)]
                bear_count = (impulse["close"] < impulse["open"]).sum()
                if bear_count < 3:
                    continue

                ob_h, ob_l = float(c["high"]), float(c["low"])
                ob_mid     = (ob_h + ob_l) / 2

                curr_high = float(df_m5.iloc[-1]["high"])
                if not (curr_high >= ob_l - 2.0 and curr_high <= ob_h + 5.0):
                    continue

                rej_wick = curr_high - ob_l
                if rej_wick < 2.0 or price >= ob_mid:
                    continue

                entry_px  = ob_mid - (ob_mid - ob_l) * 0.25
                stop_loss = ob_h + atr_val * ATR_STOP_MULTIPLIER
                risk_pts  = stop_loss - entry_px
                if risk_pts <= 0:
                    continue

                fake_sweep = {
                    "detected": True, "type": "SWEEP_HIGH",
                    "swept_level": ob_h, "wick_points": rej_wick,
                    "candles_ago": 1, "strength": "STRONG" if rej_wick >= 7 else "MODERATE",
                    "target_type": "OB_LEVEL", "orb_bonus": False,
                }
                fake_disp = {
                    "detected": True, "direction": "BEARISH",
                    "magnitude_points": rej_wick, "candle_count": 1,
                    "volume_confirmed": True, "atr_validated": True,
                }
                from config import TP1_R, TP2_R, TP3_R
                fake_fvg = {
                    "found": True, "entry_price": round(entry_px, 2),
                    "stop_loss": round(stop_loss, 2), "fvg_high": ob_h,
                    "fvg_low": ob_l, "risk_points": round(risk_pts, 2),
                    "rr_to_tp1": round(entry_px - risk_pts * TP1_R, 2),
                    "rr_to_tp2": round(entry_px - risk_pts * TP2_R, 2),
                    "rr_to_tp3": round(entry_px - risk_pts * TP3_R, 2),
                    "method": "OB_RETEST",
                }
                setups.append({
                    "sweep": fake_sweep, "displacement": fake_disp,
                    "entry_fvg": fake_fvg,
                    "pattern": "OB_RETEST", "entry_method": "OB_RETEST",
                })
                return setups

        return setups

    def patch():
        m5mod.scan_all_setups = patched_scan

    def unpatch():
        m5mod.scan_all_setups = _orig_scan

    return patch, unpatch


# ── Run all tests ─────────────────────────────────────────────────────────────

print("  Running 8 tests (this takes a few minutes per config)...")
print()

results = {}

# Baseline
_, s = run_with("Baseline", threshold=90)
results["Baseline"] = s
baseline = s

# Test 1: OB Retest
p1, u1 = _patch_ob_retest()
_, s = run_with("+OB Retest", threshold=90, patch_fn=p1, unpatch_fn=u1)
results["+OB Retest"] = s

# Test 2: 3pt sweep wick
p2, u2 = _patch_wick(3.0)
_, s = run_with("+3pt sweep", threshold=90, patch_fn=p2, unpatch_fn=u2)
results["+3pt sweep"] = s

# Test 3: Prev session levels
p3, u3 = _patch_prev_session_levels()
_, s = run_with("+Prev sess lvls", threshold=90, patch_fn=p3, unpatch_fn=u3)
results["+Prev sess lvls"] = s

# Test 4: 15-candle displacement window
p4, u4 = _patch_disp_window(15)
_, s = run_with("+15c disp win", threshold=90, patch_fn=p4, unpatch_fn=u4)
results["+15c disp win"] = s

# Test 5a: Threshold 87
_, s = run_with("Threshold 87", threshold=87)
results["Threshold 87"] = s

# Test 5b: Threshold 85
_, s = run_with("Threshold 85", threshold=85)
results["Threshold 85"] = s


# ── Determine combined best ───────────────────────────────────────────────────

MIN_WR    = 72.0
MIN_FREQ  = 1.50   # +50%
base_n    = baseline["total_trades"]
base_pnl  = baseline["mo_pnl"]

combined_patches   = []
combined_unpatches = []
combined_labels    = []

# Check each individual test
checks = [
    ("+OB Retest",      p1, u1, "ob_retest"),
    ("+3pt sweep",      p2, u2, "sweep_wick"),
    ("+Prev sess lvls", p3, u3, "prev_sess"),
    ("+15c disp win",   p4, u4, "disp_win"),
]

best_threshold = 90
for label in ["Threshold 87", "Threshold 85"]:
    s = results[label]
    if s["win_rate_pct"] >= MIN_WR and s["mo_pnl"] >= base_pnl:
        best_threshold = int(label.split()[-1])

for label, p, u, tag in checks:
    s = results[label]
    if s["win_rate_pct"] >= MIN_WR and s["mo_pnl"] >= base_pnl:
        combined_patches.append(p)
        combined_unpatches.append(u)
        combined_labels.append(label)

print()
print("  Running Combined Best...")

def combined_patch():
    for fn in combined_patches:
        fn()

def combined_unpatch():
    for fn in reversed(combined_unpatches):
        fn()

_, s_combined = run_with(
    f"Combined (thr={best_threshold})",
    threshold=best_threshold,
    patch_fn=combined_patch if combined_patches else None,
    unpatch_fn=combined_unpatch if combined_unpatches else None,
)
results["Combined best"] = s_combined


# ── Print comparison table ────────────────────────────────────────────────────

def keep_str(label, s):
    if label == "Baseline":
        return "baseline"
    wr_ok   = s["win_rate_pct"] >= MIN_WR
    pnl_ok  = s["mo_pnl"] >= base_pnl
    freq_ok = s["total_trades"] >= base_n * MIN_FREQ
    if wr_ok and pnl_ok and freq_ok:
        return "YES"
    if wr_ok and pnl_ok:
        return "MAYBE (freq low)"
    if not wr_ok:
        return "NO  (WR < 72%)"
    return "NO  (PnL)"

print()
print("=" * 80)
print("  OPTIMIZATION RESULTS")
print(f"  Dataset: {str(start)[:10]} -> {str(end)[:10]}  |  {months:.1f} months")
print(f"  Criteria: WR >= {MIN_WR:.0f}%  |  +50% frequency  |  monthly $ >= baseline")
print("=" * 80)
print()
hdr = f"  {'Setting':<22} {'Trades':>7} {'Trd/Mo':>7} {'WinRate':>8} {'Mo $':>9} {'PF':>6}  Verdict"
print(hdr)
print("  " + "-" * 74)

row_order = [
    "Baseline", "+OB Retest", "+3pt sweep", "+Prev sess lvls",
    "+15c disp win", "Threshold 87", "Threshold 85", "Combined best",
]
for label in row_order:
    s = results.get(label, {})
    pf  = s.get("profit_factor", 0)
    pfs = "N/A " if pf >= 9999 else f"{pf:.2f}"
    verdict = keep_str(label, s)
    print(f"  {label:<22} {s.get('total_trades',0):>7} {s.get('trades_mo',0):>7.1f} "
          f"{s.get('win_rate_pct',0):>7.1f}% ${s.get('mo_pnl',0):>8.0f} {pfs:>6}  {verdict}")

print()

# ── Decision ─────────────────────────────────────────────────────────────────

c = results["Combined best"]
c_wr_ok   = c["win_rate_pct"] >= MIN_WR
c_pnl_ok  = c["mo_pnl"] >= base_pnl
c_freq_ok = c["total_trades"] >= base_n * MIN_FREQ

print("=" * 80)
print("  DECISION")
print("=" * 80)
print()
print(f"  Baseline:      {baseline['total_trades']} trades  |  "
      f"{baseline['win_rate_pct']:.1f}% WR  |  ${baseline['mo_pnl']:.0f}/mo")
print(f"  Combined best: {c['total_trades']} trades  |  "
      f"{c['win_rate_pct']:.1f}% WR  |  ${c['mo_pnl']:.0f}/mo")
print()

if c_wr_ok and c_pnl_ok and c_freq_ok:
    print("  ALL CRITERIA MET -- applying combined best to config.py")
    _apply_config(best_threshold, combined_labels)
else:
    fails = []
    if not c_wr_ok:
        fails.append(f"WR {c['win_rate_pct']:.1f}% < {MIN_WR:.0f}%")
    if not c_freq_ok:
        fails.append(f"freq {c['total_trades']} < {int(base_n * MIN_FREQ)} required (+50%)")
    if not c_pnl_ok:
        fails.append(f"monthly ${c['mo_pnl']:.0f} < baseline ${base_pnl:.0f}")
    print(f"  CRITERIA NOT MET: {', '.join(fails)}")
    print()
    print("  Current settings are OPTIMAL.")
    print("  No changes made to config.py or ARCHITECTURE.md.")

print()
print("=" * 80)


# ── Apply changes ─────────────────────────────────────────────────────────────

def _apply_config(threshold, applied_labels):
    config_path = os.path.join(PROJECT_ROOT, "config.py")
    arch_path   = os.path.join(PROJECT_ROOT, "docs", "ARCHITECTURE.md")

    with open(config_path, "r", encoding="utf-8") as f:
        text = f.read()

    original = text
    changes  = []

    if threshold != 90:
        text = re.sub(
            r"(CONFLUENCE_THRESHOLD_NY\s*=\s*)\d+",
            f"\\g<1>{threshold}",
            text,
        )
        changes.append(f"CONFLUENCE_THRESHOLD_NY: 90 -> {threshold}")

    if "+3pt sweep" in applied_labels:
        text = re.sub(
            r"(SWEEP_WICK_MIN_POINTS\s*=\s*)\d+",
            r"\g<1>3",
            text,
        )
        changes.append("SWEEP_WICK_MIN_POINTS: 5 -> 3")

    if "+15c disp win" in applied_labels:
        if "DISPLACEMENT_CANDLE_WINDOW" not in text:
            text = text.replace(
                "DISPLACEMENT_POINTS_MIN      = 20",
                "DISPLACEMENT_POINTS_MIN      = 20\nDISPLACEMENT_CANDLE_WINDOW   = 15",
            )
        else:
            text = re.sub(r"(DISPLACEMENT_CANDLE_WINDOW\s*=\s*)\d+", r"\g<1>15", text)
        changes.append("DISPLACEMENT_CANDLE_WINDOW: 10 -> 15")

    if text != original:
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"  config.py updated: {', '.join(changes)}")
    else:
        print("  config.py unchanged (settings already match).")

    if "+OB Retest" in applied_labels:
        print("  OB Retest: requires integration of patched scan_all_setups into analysis/m5_entry.py")
    if "+Prev sess lvls" in applied_labels:
        print("  Prev session levels: requires integration of patched detect_liquidity_sweep into analysis/m5_entry.py")

    if os.path.exists(arch_path):
        b = results["Baseline"]
        entry = f"""

## Optimization Run — {datetime.now().strftime('%Y-%m-%d')}

**Dataset**: {str(start)[:10]} to {str(end)[:10]} ({months:.1f} months, NT8 MNQ)

| Setting | Trades/mo | Win Rate | Monthly $ |
|---|---|---|---|
| Baseline | {b['trades_mo']:.1f} | {b['win_rate_pct']:.1f}% | ${b['mo_pnl']:.0f} |
| Combined | {results['Combined best']['trades_mo']:.1f} | {results['Combined best']['win_rate_pct']:.1f}% | ${results['Combined best']['mo_pnl']:.0f} |

**Applied**: {', '.join(changes) if changes else 'none'}
"""
        with open(arch_path, "a", encoding="utf-8") as f:
            f.write(entry)
        print("  ARCHITECTURE.md updated.")
