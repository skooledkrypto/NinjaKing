"""
LLM chart-analysis edge test  (does a multimodal LLM add edge on OUR setups?)

Honest, cheap, leakage-controlled test of the idea "let AI read the chart + be fed
the indicators and judge the trade":

  * Sample real sweep setups from 2026 data (PAST the model's Jan-2026 training
    cutoff -> it cannot 'remember' the outcome).
  * For each, render a candlestick chart of ONLY the bars up to the decision bar
    (no future leakage; date axis stripped so it can't date-match the move) +
    overlay EMA20/50 + VWAP + the swept level.
  * Feed Claude the IMAGE + the structured context (H4 bias, RSI, ATR, VWAP dist,
    stop size, session) and ask for a GO/NO-GO + confidence in strict JSON.
  * Score its calls against the KNOWN outcome (did a 2R trade win?).

The verdict is NOT the model's eloquence -- it is: does its GO subset beat baseline
and is confidence-vs-outcome AUC > 0.50, OUT of sample. If not, the LLM adds no
edge here and we stop (cheaply). If yes, it earns a real build.

Cost: ~N API calls (default 36) -- a few cents on Sonnet, ~$1-2 on Opus.

Run:  python backtesting/llm_chart_eval.py [N] [model] [SYMBOL]
      e.g. python backtesting/llm_chart_eval.py 36 claude-sonnet-4-6 MNQ
"""

import os
import sys
import io
import json
import base64

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import mplfinance as mpf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import ANTHROPIC_API_KEY
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import (
    load_symbol, scan_sweep_atr, INSTRUMENT_SPECS, ROLL_BARS,
)
from backtesting.exit_experiment import _sim

WINDOW    = 70          # M5 bars of history shown in the chart (no future bars)
R_LABEL   = 2.0         # outcome label: did a 2R trade win?
CUTOFF    = "2026-02-01"  # only setups after the model's training cutoff

SYSTEM = (
    "You are an expert intraday futures price-action / Smart-Money-Concepts analyst. "
    "You are shown a 5-minute candlestick chart (EMA20, EMA50, session VWAP overlaid; "
    "the dashed horizontal line is a prior liquidity level that was just swept) and a "
    "structured context block. The proposed trade is a sweep-reversal in the stated "
    "direction, targeting +2R before a -1R stop. Judge ONLY from what is visible and "
    "given -- no future information. Respond with STRICT JSON and nothing else: "
    '{"go": true|false, "confidence": 0.0-1.0, "reason": "<=20 words"}. '
    "go=true means you expect it to hit +2R before the stop."
)


def _render_b64(sl):
    """Render an OHLC slice to a base64 PNG candlestick chart (dates stripped)."""
    d = sl.copy()
    d.index = pd.to_datetime(d["time"])
    d = d.rename(columns={"open": "Open", "high": "High", "low": "Low",
                          "close": "Close", "volume": "Volume"})
    aps = [
        mpf.make_addplot(d["ema20"], color="#1f77b4", width=0.8),
        mpf.make_addplot(d["ema50"], color="#ff7f0e", width=0.8),
        mpf.make_addplot(d["vwap_session"], color="#888888", width=0.8, linestyle="--"),
    ]
    level = float(d["roll_hi"].iloc[-1]) if d["Close"].iloc[-1] < d["roll_hi"].iloc[-1] \
            else float(d["roll_lo"].iloc[-1])
    fig, axes = mpf.plot(d, type="candle", style="charles", addplot=aps,
                         hlines=dict(hlines=[level], colors=["#d62728"], linestyle="--", linewidths=1),
                         returnfig=True, figsize=(6.4, 4.0), volume=False,
                         tight_layout=True, xrotation=0)
    for ax in axes:
        ax.set_xticklabels([]); ax.set_xlabel("")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=80, bbox_inches="tight")
    matplotlib.pyplot.close(fig)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _context(row, sig, atr):
    et_min = int(row["et_minute"]); hh, mm = et_min // 60, et_min % 60
    bias = "BULLISH" if bool(row.get("tf_h4_bullish")) else (
           "BEARISH" if bool(row.get("tf_h4_bearish")) else "NEUTRAL")
    risk = abs(sig["entry_px"] - sig["stop_px"])
    return (
        "Proposed direction: %s\n"
        "Session time (ET): %02d:%02d\n"
        "H4 bias: %s   H4 RSI: %.0f\n"
        "M5 RSI: %.0f\n"
        "ATR(M5): %.4f\n"
        "Entry vs VWAP: %+.2f ATR\n"
        "Stop distance: %.2f ATR\n"
    ) % (sig["direction"], hh, mm, bias, float(row.get("h4_rsi", 50)),
         float(row.get("rsi14", 50)), atr,
         float(row.get("dist_vwap_pts", 0)) / atr, risk / atr)


def _call(client, model, img_b64, ctx):
    msg = client.messages.create(
        model=model, max_tokens=300, system=SYSTEM,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64",
             "media_type": "image/png", "data": img_b64}},
            {"type": "text", "text": "Context:\n" + ctx + "\nReturn the JSON verdict."},
        ]}],
    )
    txt = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
    if txt.startswith("```"):
        txt = txt.strip("`").split("\n", 1)[-1].rsplit("```", 1)[0]
    s, e = txt.find("{"), txt.rfind("}")
    return json.loads(txt[s:e + 1])


def main():
    N     = int(sys.argv[1]) if len(sys.argv) > 1 else 36
    model = sys.argv[2] if len(sys.argv) > 2 else "claude-sonnet-4-6"
    sym   = sys.argv[3] if len(sys.argv) > 3 else "MNQ"

    spec = INSTRUMENT_SPECS[sym]
    data = load_symbol(sym)
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    df["time"] = pd.to_datetime(df["time"])

    # Candidate setups after the training cutoff.
    cutoff = pd.Timestamp(CUTOFF)
    atrs = df["atr14"].values
    setups, last_i = [], -999
    for i in range(WINDOW + 5, len(df)):
        if df["time"].iloc[i] < cutoff:
            continue
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        t = _sim(df, i, sig, spec, float(atrs[i]), R_LABEL)
        if not t:
            continue
        setups.append((i, sig, float(atrs[i]), 1 if t["reason"] == "TP" else 0, t["pnl"]))
        last_i = i

    if not setups:
        print("No post-cutoff setups for %s" % sym); return
    # Even sample of up to N.
    step = max(1, len(setups) // N)
    sample = setups[::step][:N]
    base_wr = 100.0 * np.mean([s[3] for s in sample])
    print("=" * 68)
    print("  LLM CHART-ANALYSIS EDGE TEST  --  %s  model=%s" % (sym, model))
    print("  %d setups sampled (post-%s), baseline win rate = %.1f%%" % (
        len(sample), CUTOFF, base_wr))
    print("=" * 68)

    import anthropic
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    rec = []  # (go, conf, outcome, pnl)
    for k, (i, sig, atr, outcome, pnl) in enumerate(sample):
        try:
            img = _render_b64(df.iloc[i - WINDOW + 1:i + 1])
            v = _call(client, model, img, _context(df.iloc[i], sig, atr))
            go = bool(v.get("go")); conf = float(v.get("confidence", 0.5))
        except Exception as e:
            print("  [%2d] call/parse error: %s" % (k, str(e)[:60])); continue
        rec.append((go, conf, outcome, pnl))
        print("  [%2d] LLM go=%-5s conf=%.2f  | actual=%s" % (
            k, str(go), conf, "WIN" if outcome else "loss"))

    if not rec:
        print("  no scored calls"); return
    go_arr   = np.array([r[0] for r in rec])
    conf_arr = np.array([r[1] for r in rec])
    out_arr  = np.array([r[2] for r in rec])
    pnl_arr  = np.array([r[3] for r in rec])

    def _wr(mask): return (100.0 * out_arr[mask].mean()) if mask.any() else float("nan")
    def _exp(mask): return pnl_arr[mask].mean() if mask.any() else float("nan")

    print("-" * 68)
    print("  scored: %d   baseline WR %.1f%%  baseline exp $%+.1f/trade" % (
        len(rec), 100.0 * out_arr.mean(), pnl_arr.mean()))
    print("  LLM GO   (n=%d): WR %.1f%%  exp $%+.1f/trade" % (
        go_arr.sum(), _wr(go_arr), _exp(go_arr)))
    print("  LLM NOGO (n=%d): WR %.1f%%  exp $%+.1f/trade" % (
        (~go_arr).sum(), _wr(~go_arr), _exp(~go_arr)))
    try:
        from sklearn.metrics import roc_auc_score
        auc = roc_auc_score(out_arr, conf_arr) if len(set(out_arr)) > 1 else float("nan")
    except Exception:
        auc = float("nan")
    print("  confidence-vs-outcome AUC = %.3f  (0.50 = no skill)" % auc)
    edge = (go_arr.sum() >= 8 and _exp(go_arr) > pnl_arr.mean() and
            (auc > 0.53 or _wr(go_arr) > 100.0 * out_arr.mean() + 5))
    print("  VERDICT: %s" % ("LLM shows edge on this sample -- worth a bigger, costlier test"
                             if edge else "no edge from the LLM on this sample"))
    print("  (small-sample screen -- treat as directional, not proof)")


if __name__ == "__main__":
    main()
