"""
Diagnose why no signals fired overnight.
Checks bridge connection, candle data, session windows, and runs a full signal scan.
"""
import os, sys, sqlite3
from datetime import datetime
import pytz

sys.path.insert(0, r'C:\Users\conno\NinjaKing')
os.chdir(r'C:\Users\conno\NinjaKing')

EASTERN = pytz.timezone("America/New_York")
now_et  = datetime.now(pytz.utc).astimezone(EASTERN)

print("=" * 60)
print(f"  NINJAKNG DIAGNOSTICS  --  {now_et.strftime('%Y-%m-%d %H:%M:%S %Z')}")
print("=" * 60)

# ------------------------------------------------------------------
# 1. Bridge connection check
# ------------------------------------------------------------------
print("\n[1] BRIDGE FILES")
candle_dir = r'shared\candles'
for fname in ['m5.csv', 'h1.csv', 'h4.csv']:
    path = os.path.join(candle_dir, fname)
    if os.path.exists(path):
        mtime      = os.path.getmtime(path)
        age_min    = (datetime.now().timestamp() - mtime) / 60
        size       = os.path.getsize(path)
        import pandas as pd
        try:
            df = pd.read_csv(path)
            rows = len(df)
        except Exception:
            rows = "ERR"
        print(f"  {fname}: {rows} rows, {size} bytes, age {age_min:.1f} min")
    else:
        print(f"  {fname}: MISSING")

from data.nt8_reader import is_bridge_connected
print(f"\n  is_bridge_connected(): {is_bridge_connected()}")

# ------------------------------------------------------------------
# 2. Current session status
# ------------------------------------------------------------------
print("\n[2] SESSION STATUS")
from data.session_filter import is_in_kill_zone, get_session_info
ki  = is_in_kill_zone()
inf = get_session_info()
print(f"  In kill zone:     {ki['in_zone']}")
print(f"  Zone name:        {ki['zone_name']}")
print(f"  Threshold:        {ki['threshold']}")
print(f"  Next zone:        {ki.get('next_zone_name','?')} in {ki['minutes_until_next']} min")
print(f"  Weekday:          {now_et.strftime('%A')} ({now_et.weekday()})")

# ------------------------------------------------------------------
# 3. News blackout check
# ------------------------------------------------------------------
print("\n[3] NEWS FILTER")
from data.news_filter import is_news_blackout, get_next_news_event
blackout, event, mins = is_news_blackout()
print(f"  Blackout active:  {blackout}  ({event}, {mins} min)")
nxt = get_next_news_event()
if nxt:
    print(f"  Next event:       {nxt[0]} in {nxt[2]} min  ({nxt[1].strftime('%Y-%m-%d %H:%M %Z')})")

# ------------------------------------------------------------------
# 4. Candle data quality
# ------------------------------------------------------------------
print("\n[4] CANDLE DATA")
from data.nt8_reader import get_candles
import pandas as pd

for tf in ['M5', 'H1', 'H4']:
    df = get_candles(tf)
    if df.empty:
        print(f"  {tf}: EMPTY")
        continue
    first_ts = df['time'].iloc[0] if 'time' in df.columns else 'N/A'
    last_ts  = df['time'].iloc[-1] if 'time' in df.columns else 'N/A'
    print(f"  {tf}: {len(df)} bars | {first_ts} -> {last_ts}")
    if 'close' in df.columns:
        print(f"      Last close: {df['close'].iloc[-1]:.2f}  |  "
              f"Range H={df['high'].max():.2f} L={df['low'].min():.2f}")

# ------------------------------------------------------------------
# 5. H4 Bias
# ------------------------------------------------------------------
print("\n[5] H4 BIAS")
from analysis.technical_indicators import get_technical_context
from analysis.h4_bias import calculate_h4_bias

df_m5 = get_candles("M5", 200)
df_h1 = get_candles("H1", 100)
df_h4 = get_candles("H4")

if not df_h4.empty and not df_m5.empty:
    tech    = get_technical_context(df_h4, df_m5)
    h4_bias = calculate_h4_bias(df_h4, tech)
    print(f"  Bias:      {h4_bias.get('bias')}  (strength {h4_bias.get('strength')})")
    print(f"  EMA align: {h4_bias.get('ema_aligned')}  |  RSI align: {h4_bias.get('rsi_aligned')}")
    print(f"  RSI H4:    {tech.get('rsi_h4', 0):.1f}")
    print(f"  VWAP:      {tech.get('vwap', 0):.2f}  dist {tech.get('vwap_distance', 0):+.1f} pts ({tech.get('vwap_distance_label')})")
    if h4_bias.get('bias') == 'NEUTRAL':
        print("  *** INSTANT FAIL -- H4 NEUTRAL kills all setups ***")
else:
    print("  Insufficient candle data to calculate bias")
    h4_bias = None
    tech    = None

# ------------------------------------------------------------------
# 6. H1 Structure
# ------------------------------------------------------------------
print("\n[6] H1 STRUCTURE")
if not df_h1.empty and h4_bias:
    from analysis.h1_structure import analyse_h1_structure
    h1 = analyse_h1_structure(df_h1, h4_bias, tech)
    print(f"  OBs:        {h1['ob_count']}  (unmitigated: {sum(1 for o in h1['order_blocks'] if not o['mitigated'])})")
    print(f"  FVGs:       {h1['fvg_count']}  (unfilled: {h1['unfilled_fvg_count']})")
    print(f"  CHoCH:      {'YES' if h1['choch_detected'] else 'no'}")
    if h1.get('best_ob'):
        ob = h1['best_ob']
        print(f"  Best OB:    {ob['type']}  H={ob['high']:.2f} L={ob['low']:.2f}  strength={ob['strength']}")
else:
    print("  Insufficient data")
    h1 = None

# ------------------------------------------------------------------
# 7. M5 Setups scan
# ------------------------------------------------------------------
print("\n[7] M5 SETUPS SCAN")
if not df_m5.empty and h4_bias:
    from analysis.m5_entry import calculate_overnight_range, scan_all_setups
    from analysis.confluence_scorer import score_setup
    from data.session_filter import is_in_kill_zone

    overnight_range = calculate_overnight_range(df_m5)
    setups          = scan_all_setups(df_m5, h4_bias, overnight_range, tech)
    session_info    = is_in_kill_zone()

    print(f"  Overnight range: H={overnight_range.get('high', 0):.2f}  L={overnight_range.get('low', 0):.2f}")
    print(f"  Setups found:    {len(setups)}")

    if not setups:
        print("  No M5 setups detected in current data window")
    else:
        for i, s in enumerate(setups):
            sw  = s.get('sweep', {})
            dis = s.get('displacement', {})
            fvg = s.get('entry_fvg', {})
            h1_local = h1 if h1 else {}
            cf  = score_setup(h4_bias, h1_local, s, session_info, tech)
            print(f"\n  SETUP #{i+1}  pattern={s.get('pattern')}  dir={sw.get('type')}")
            print(f"    Sweep:    detected={sw.get('detected')}  wick={sw.get('wick_points', 0):.1f}pts  strength={sw.get('strength')}")
            print(f"    Displ:    detected={dis.get('detected')}  mag={dis.get('magnitude_points', 0):.1f}pts  vol={dis.get('volume_confirmed')}  atr={dis.get('atr_validated')}")
            print(f"    FVG:      found={fvg.get('found')}  entry={fvg.get('entry_price', 0):.2f}  sl={fvg.get('stop_loss', 0):.2f}")
            print(f"    Score:    {cf['total_score']}/100  grade={cf['grade']}  proceed={cf['proceed']}")
            if cf.get('instant_fail_reason'):
                print(f"    FAIL:     {cf['instant_fail_reason']}")
            print(f"    Breakdown: {cf['breakdown']}")
else:
    print("  Insufficient data")

# ------------------------------------------------------------------
# 8. Database signal history
# ------------------------------------------------------------------
print("\n[8] DATABASE HISTORY")
db_path = r'logs\ninjakng.db'
try:
    conn = sqlite3.connect(db_path)
    cur  = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM signals")
    print(f"  Total signals logged: {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM trades WHERE status != 'PARTIAL_CLOSE'")
    print(f"  Total trades logged:  {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM daily_stats")
    print(f"  Daily stat rows:      {cur.fetchone()[0]}")
    cur.execute("SELECT session_date, daily_pnl, updated_at FROM account_state ORDER BY updated_at DESC LIMIT 3")
    for row in cur.fetchall():
        print(f"  account_state: date={row[0]}  pnl=${row[1]:.2f}  at={row[2]}")
    conn.close()
except Exception as e:
    print(f"  DB error: {e}")

print("\n" + "=" * 60)
print("  END DIAGNOSTICS")
print("=" * 60)
