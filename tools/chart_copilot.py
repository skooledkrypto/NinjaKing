"""
Chart Copilot -- show it a chart, get a structured trade read.

This is a DISCRETIONARY ANALYSIS AID for a human trader, not an automated signal.
You show it a chart image (a screenshot you save, or an auto-rendered recent chart)
and it returns: what's happening, a directional read, a concrete entry/stop/target,
key levels, and the single biggest risk to the idea -- using Claude's vision + a
strong model. It also does deterministic position-size math for your account.

HONEST GUARDRAIL (baked into the output):
  We measured Claude reading 39 of your real 2026 charts -> its directional calls
  were right at COIN-FLIP rate (AUC 0.474). So its DIRECTION is a second opinion,
  not a forecast. Use it for structure/discipline/levels/journaling. Do NOT size up
  because it sounds confident -- it always sounds confident. Size by FIXED risk only.

Usage:
  python tools/chart_copilot.py path\\to\\screenshot.png
  python tools/chart_copilot.py --render MNQ        (auto-render recent bars)
  python tools/chart_copilot.py --render MCL --model claude-sonnet-4-6

ASCII only.
"""

import os
import sys
import io
import json
import base64

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import (ANTHROPIC_API_KEY, ACCOUNT_BALANCE, RISK_PCT,
                    MNQ_POINT_VALUE, MES_POINT_VALUE, NQ_POINT_VALUE)

DEFAULT_MODEL = "claude-opus-4-8"   # strongest model; ~cents per call, occasional use

POINT_VALUES = {"MNQ": MNQ_POINT_VALUE, "MES": MES_POINT_VALUE, "NQ": NQ_POINT_VALUE,
                "MCL": 100.0, "MGC": 10.0, "M6A": 10000.0, "M6B": 6250.0, "MBT": 0.10}

SYSTEM = (
    "You are a professional intraday futures trading analyst. You are shown a price "
    "chart image. Read it carefully and give a disciplined, concrete read. Be decisive "
    "but honest about uncertainty. First write a short analysis (structure, trend, "
    "key levels, what price is doing). Then output a fenced ```json block with EXACTLY "
    "these keys: direction ('LONG'|'SHORT'|'NONE'), entry (number|null), stop "
    "(number|null), target (number|null), confidence (0.0-1.0), key_levels (list of "
    "numbers), main_risk (string, <=25 words). Base entry/stop/target on visible price "
    "structure. If there is no clean setup, direction='NONE'."
)


def load_image_b64(path):
    from PIL import Image
    with Image.open(path) as im:
        fmt = (im.format or "PNG").lower()
    media = "image/jpeg" if fmt in ("jpg", "jpeg") else "image/png"
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii"), media


def render_recent_b64(symbol, bars=80):
    """Auto-render the most recent `bars` M5 candles for `symbol` from backtest data."""
    import matplotlib
    matplotlib.use("Agg")
    import mplfinance as mpf
    import pandas as pd
    from backtesting.strategy_research import precompute_indicators
    from backtesting.run_multi_instrument import load_symbol, ROLL_BARS

    data = load_symbol(symbol)
    if not data:
        raise SystemExit("No data files for %s in backtesting/" % symbol)
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    sl = df.iloc[-bars:].copy()
    sl.index = pd.to_datetime(sl["time"])
    sl = sl.rename(columns={"open": "Open", "high": "High", "low": "Low",
                            "close": "Close", "volume": "Volume"})
    aps = [mpf.make_addplot(sl["ema20"], color="#1f77b4", width=0.8),
           mpf.make_addplot(sl["ema50"], color="#ff7f0e", width=0.8),
           mpf.make_addplot(sl["vwap_session"], color="#888", width=0.8, linestyle="--")]
    fig, _ = mpf.plot(sl, type="candle", style="charles", addplot=aps, returnfig=True,
                      figsize=(7, 4.2), volume=False, tight_layout=True,
                      title="%s M5 (last %d bars)" % (symbol, bars))
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=90, bbox_inches="tight")
    matplotlib.pyplot.close(fig)
    return base64.b64encode(buf.getvalue()).decode("ascii"), "image/png"


def analyze(img_b64, media, model):
    import anthropic
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    msg = client.messages.create(
        model=model, max_tokens=900, system=SYSTEM,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media, "data": img_b64}},
            {"type": "text", "text": "Analyze this chart and give your read + the JSON block."},
        ]}],
    )
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    idea = {}
    if "```" in text:
        seg = text.split("```")[1]
        seg = seg[4:] if seg.lower().startswith("json") else seg
        try:
            idea = json.loads(seg)
        except Exception:
            pass
    return text, idea


def risk_calc(symbol, entry, stop):
    if entry is None or stop is None:
        return None
    pv = POINT_VALUES.get(symbol.upper(), MNQ_POINT_VALUE)
    risk_pts = abs(float(entry) - float(stop))
    if risk_pts <= 0:
        return None
    risk_dollars = ACCOUNT_BALANCE * RISK_PCT
    contracts = max(0, int(risk_dollars // (risk_pts * pv)))
    return {"risk_pts": risk_pts, "per_contract": risk_pts * pv,
            "risk_budget": risk_dollars, "contracts": min(contracts, 5)}


def main():
    args = sys.argv[1:]
    model = DEFAULT_MODEL
    if "--model" in args:
        i = args.index("--model"); model = args[i + 1]; del args[i:i + 2]

    symbol = "MNQ"
    if args and args[0] == "--render":
        symbol = args[1] if len(args) > 1 else "MNQ"
        img_b64, media = render_recent_b64(symbol)
        print("  Rendered recent %s chart." % symbol)
    elif args:
        path = args[0]
        symbol = os.path.basename(path).split(".")[0].split()[0].upper()
        if symbol not in POINT_VALUES:
            symbol = "MNQ"
        img_b64, media = load_image_b64(path)
    else:
        print(__doc__); return

    print("=" * 70)
    print("  CHART COPILOT  (model=%s, instrument=%s)" % (model, symbol))
    print("  *** Directional call tested COIN-FLIP (AUC 0.474) on your charts. ***")
    print("  *** Use as a second opinion. Size by FIXED risk, not its confidence. ***")
    print("=" * 70)

    text, idea = analyze(img_b64, media, model)
    # cp1252-safe: the model may emit em-dashes / smart quotes; strip to ASCII so
    # printing never crashes on Windows.
    print(text.strip().encode("ascii", "replace").decode("ascii"))

    rc = risk_calc(symbol, idea.get("entry"), idea.get("stop"))
    if rc:
        print("\n  --- Position sizing (%s, %.1f%% risk of $%.0f) ---" % (
            symbol, RISK_PCT * 100, ACCOUNT_BALANCE))
        print("  Stop distance : %.2f pts  (=$%.2f/contract)" % (rc["risk_pts"], rc["per_contract"]))
        print("  Risk budget   : $%.2f" % rc["risk_budget"])
        print("  Size          : %d contract(s)  [fixed-risk; NOT scaled by AI confidence]" % rc["contracts"])
    print("\n  Reminder: this is a discipline/analysis aid. The edge is YOUR execution")
    print("  and risk management -- not the model's forecast.")


if __name__ == "__main__":
    main()
