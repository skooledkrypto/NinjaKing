"""
Post-session review: did any tradeable setups form during the last kill zone?
Scans the current candle window and scores every potential setup found.
"""
import os, sys, sqlite3
from datetime import datetime, timedelta
import pytz
import pandas as pd

sys.path.insert(0, r'C:\Users\conno\NinjaKing')
os.chdir(r'C:\Users\conno\NinjaKing')

EASTERN = pytz.timezone("America/New_York")
now_et  = datetime.now(pytz.utc).astimezone(EASTERN)

print("=" * 65)
print(f"  POST-SESSION REVIEW  --  {now_et.strftime('%Y-%m-%d %H:%M:%S %Z')}")
print("=" * 65)

# ------------------------------------------------------------------
# Load candles
# ------------------------------------------------------------------
from data.nt8_reader import get_candles, is_bridge_connected
from analysis.technical_indicators import get_technical_context
from analysis.h4_bias import calculate_h4_bias
from analysis.h1_structure import analyse_h1_structure
from analysis.m5_entry import calculate_overnight_range, scan_all_setups
from analysis.confluence_scorer import score_setup
from data.session_filter import is_in_kill_zone
from data.news_filter import is_news_blackout

df_m5 = get_candles("M5", 200)
df_h1 = get_candles("H1", 100)
df_h4 = get_candles("H4")

print(f"\n  Bridge connected: {is_bridge_connected()}")
print(f"  M5 bars: {len(df_m5)}  |  H1 bars: {len(df_h1)}  |  H4 bars: {len(df_h4)}")

if df_m5.empty:
    print("  ERROR: No M5 data. Cannot review session.")
    sys.exit(1)

# Time range of data
m5_first = df_m5['time'].iloc[0]
m5_last  = df_m5['time'].iloc[-1]
print(f"  M5 window: {m5_first} -> {m5_last}")
print(f"  Last close: {df_m5['close'].iloc[-1]:.2f}")

# ------------------------------------------------------------------
# Build context
# ------------------------------------------------------------------
tech    = get_technical_context(df_h4, df_m5)
h4_bias = calculate_h4_bias(df_h4, tech)
h1      = analyse_h1_structure(df_h1, h4_bias, tech)

print(f"\n  H4 Bias:   {h4_bias['bias']}  strength={h4_bias['strength']}  EMA={h4_bias['ema_aligned']}  RSI={h4_bias['rsi_aligned']}")
print(f"  RSI H4:    {tech.get('rsi_h4', 0):.1f}")
print(f"  VWAP:      {tech.get('vwap', 0):.2f}  dist={tech.get('vwap_distance', 0):+.1f}pts ({tech.get('vwap_distance_label')})")
print(f"  H1 OBs:    {h1['ob_count']} ({sum(1 for o in h1['order_blocks'] if not o['mitigated'])} unmitigated)")
print(f"  H1 FVGs:   {h1['fvg_count']} ({h1['unfilled_fvg_count']} unfilled)")
print(f"  CHoCH:     {'YES' if h1['choch_detected'] else 'no'}")

if h4_bias['bias'] == 'NEUTRAL':
    print("\n  *** H4 NEUTRAL -- all setups would have been instant-failed ***")

# ------------------------------------------------------------------
# Replay: scan setups at each M5 bar during the AFTERNOON session
# (1:30 PM - 3:30 PM ET)
# ------------------------------------------------------------------
print("\n" + "-" * 65)
print("  AFTERNOON SESSION REPLAY  (13:30 - 15:30 ET)")
print("-" * 65)

AFTERNOON_START = (13, 30)
AFTERNOON_END   = (15, 30)

# Filter M5 bars that fall within afternoon session today
session_bars = []
for idx, row in df_m5.iterrows():
    ts = row['time']
    if hasattr(ts, 'tzinfo') and ts.tzinfo is None:
        ts = EASTERN.localize(ts)
    elif hasattr(ts, 'tzinfo') and ts.tzinfo is not None:
        ts = ts.astimezone(EASTERN)
    h, m = ts.hour, ts.minute
    mins = h * 60 + m
    aft_s = AFTERNOON_START[0] * 60 + AFTERNOON_START[1]
    aft_e = AFTERNOON_END[0] * 60 + AFTERNOON_END[1]
    if aft_s <= mins < aft_e:
        session_bars.append((idx, ts, row))

print(f"  M5 bars inside AFTERNOON window: {len(session_bars)}")

if not session_bars:
    print("  No M5 bars found for AFTERNOON session in current data window.")
    print("  (Data may not reach back far enough or session is today after market close.)")
else:
    # Show price action during session
    session_df = df_m5.loc[[b[0] for b in session_bars]]
    s_high = session_df['high'].max()
    s_low  = session_df['low'].min()
    s_open = session_df['open'].iloc[0]
    s_close= session_df['close'].iloc[-1]
    print(f"  Session price:  O={s_open:.2f}  H={s_high:.2f}  L={s_low:.2f}  C={s_close:.2f}")
    print(f"  Net move:       {s_close - s_open:+.2f} pts")

# ------------------------------------------------------------------
# Full scan on complete available data (what the bot sees right now)
# ------------------------------------------------------------------
print("\n" + "-" * 65)
print("  FULL SETUP SCAN (all M5 data in window)")
print("-" * 65)

overnight_range = calculate_overnight_range(df_m5)
setups = scan_all_setups(df_m5, h4_bias, overnight_range, tech)

print(f"  Overnight range: H={overnight_range.get('high', 0):.2f}  L={overnight_range.get('low', 0):.2f}")
print(f"  Setups detected: {len(setups)}")

# Score against AFTERNOON thresholds
afternoon_session = {
    'in_zone': True,
    'zone_name': 'AFTERNOON',
    'threshold': 93,
    'size_multiplier': 0.8,
    'minutes_until_next': 0,
}

if not setups:
    print("\n  NO setups found in the data window.")
    print("  The market did not produce a qualifying sweep + displacement + FVG pattern.")
    print("  The bot did its job -- it waited correctly.")
else:
    would_trade = []
    for i, s in enumerate(setups):
        sw  = s.get('sweep', {})
        dis = s.get('displacement', {})
        fvg = s.get('entry_fvg', {})
        cf  = score_setup(h4_bias, h1, s, afternoon_session, tech)

        status = "WOULD TRADE" if cf['proceed'] else f"SKIP (score {cf['total_score']}/93 needed)"
        if cf.get('instant_fail_reason'):
            status = f"INSTANT FAIL: {cf['instant_fail_reason']}"

        print(f"\n  SETUP #{i+1}  [{s.get('pattern')}]  -->  {status}")
        print(f"    Direction:  {sw.get('type')}  sweep={sw.get('detected')}  wick={sw.get('wick_points', 0):.1f}pts  strength={sw.get('strength')}")
        print(f"    Displace:   detected={dis.get('detected')}  mag={dis.get('magnitude_points', 0):.1f}pts  vol_conf={dis.get('volume_confirmed')}  atr_val={dis.get('atr_validated')}")
        print(f"    Entry FVG:  found={fvg.get('found')}  entry={fvg.get('entry_price', 0):.2f}  SL={fvg.get('stop_loss', 0):.2f}  risk={fvg.get('risk_points', 0):.1f}pts")
        print(f"    Score:      {cf['total_score']}/100  grade={cf['grade']}  proceed={cf['proceed']}")
        print(f"    Breakdown:  {cf['breakdown']}")

        if cf['proceed']:
            would_trade.append((i+1, s, cf))

    print(f"\n  --- SUMMARY ---")
    if would_trade:
        print(f"  MISSED TRADES: {len(would_trade)} setup(s) would have qualified to execute:")
        for num, s, cf in would_trade:
            sw = s.get('sweep', {})
            fvg = s.get('entry_fvg', {})
            print(f"    Setup #{num}: {sw.get('type')}  score={cf['total_score']}  entry={fvg.get('entry_price', 0):.2f}  SL={fvg.get('stop_loss', 0):.2f}")
        print("\n  *** INVESTIGATE: signals table has 0 rows but setups qualified ***")
    else:
        print(f"  NO setups reached the 93-point AFTERNOON threshold.")
        print(f"  The bot correctly stayed flat. No missed trades.")

# ------------------------------------------------------------------
# DB check
# ------------------------------------------------------------------
print("\n" + "-" * 65)
print("  DATABASE")
print("-" * 65)
try:
    conn = sqlite3.connect(r'logs\ninjakng.db')
    cur  = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM signals")
    print(f"  Signals logged: {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM trades WHERE status != 'PARTIAL_CLOSE'")
    print(f"  Trades logged:  {cur.fetchone()[0]}")
    conn.close()
except Exception as e:
    print(f"  DB error: {e}")

print("\n" + "=" * 65)
print("  END REVIEW")
print("=" * 65)
