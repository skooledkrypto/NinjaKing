"""
alpaca_crypto.py -- FREE spot-crypto OHLCV from Alpaca, in the exact shape the
backtest harness expects (same dict as run_multi_instrument.load_symbol).

Why: Alpaca gives free crypto history with NO API key (v1beta3 crypto/us/bars),
6+ years, slash-notation symbols (BTC/USD, ETH/USD). This lets us screen our
strategies on 24/7 crypto at $0 -- a cheap way to hunt for added frequency /
new edges without a futures data provider. (Alpaca has NO futures -- see memory
alpaca-evaluation-2026-07-13 -- so this is crypto-only.)

Design choices:
  * Fetch each timeframe DIRECTLY (5Min/1Hour/4Hour) instead of pulling 1-minute
    and resampling -- crypto is 24/7 so 1-min history is enormous; direct fetch is
    far lighter and Alpaca supports these bar sizes natively.
  * Convert Alpaca's UTC timestamps -> America/New_York, then drop tz (naive), so
    the kill-zone / session / VWAP logic in precompute_indicators lines up with the
    futures convention (_resample_nt8 also returns ET-naive). Crypto trades 24/7 so
    the ET session gate is only meaningful for the "equity-hours" screen variant.
  * Cache each (symbol, timeframe) pull to backtesting/.cache so re-runs are instant.

Public:  load_crypto(symbol, start, end, force_refresh=False) -> dict like load_symbol
         (keys: df_m5, df_h1, df_h4, n_files, span) or None on failure.

ASCII only, os.path, heavy comments (Connor is learning).
"""
import os
import time as _time

import requests
import pandas as pd

_BASE = "https://data.alpaca.markets/v1beta3/crypto/us/bars"
_CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "backtesting", ".cache")
# Map our internal timeframe -> Alpaca bar string.
_TF = {"M5": "5Min", "H1": "1Hour", "H4": "4Hour"}


def _cache_path(symbol, tf_key):
    safe = symbol.replace("/", "").upper()
    return os.path.join(_CACHE, "crypto_%s_%s.csv" % (safe, tf_key))


def _fetch_tf(symbol, tf_key, start, end):
    """Pull one timeframe of bars from Alpaca (paginated) -> ET-naive OHLCV DataFrame.
    Columns: time, open, high, low, close, volume (oldest->newest)."""
    tf_alpaca = _TF[tf_key]
    rows, token = [], None
    while True:
        params = {"symbols": symbol, "timeframe": tf_alpaca,
                  "start": start, "end": end, "limit": 10000, "sort": "asc"}
        if token:
            params["page_token"] = token
        r = requests.get(_BASE, params=params, timeout=30)
        if r.status_code != 200:
            raise RuntimeError("Alpaca %s %s -> HTTP %d: %s"
                               % (symbol, tf_alpaca, r.status_code, r.text[:160]))
        data = r.json()
        bars = data.get("bars", {}).get(symbol, [])
        rows.extend(bars)
        token = data.get("next_page_token")
        if not token:
            break
        _time.sleep(0.15)   # be polite to the free endpoint
    if not rows:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows)
    # Alpaca bar keys: t(time) o h l c v (vw, n ignored). Convert UTC -> ET-naive.
    df["time"] = (pd.to_datetime(df["t"], utc=True)
                    .dt.tz_convert("America/New_York").dt.tz_localize(None))
    df = df.rename(columns={"o": "open", "h": "high", "l": "low",
                            "c": "close", "v": "volume"})
    df = df[["time", "open", "high", "low", "close", "volume"]]
    df = df.sort_values("time").drop_duplicates(subset=["time"]).reset_index(drop=True)
    return df


def _get_tf(symbol, tf_key, start, end, force_refresh):
    os.makedirs(_CACHE, exist_ok=True)
    path = _cache_path(symbol, tf_key)
    if os.path.exists(path) and not force_refresh:
        df = pd.read_csv(path)
        df["time"] = pd.to_datetime(df["time"])
        # Coverage check: the cache is keyed only by (symbol, timeframe), so a cache
        # written for a SHORTER window must not silently satisfy a wider request.
        # Refetch if the cached span does not cover [start, end] (7-day tolerance for
        # the ET/UTC offset and the newest incomplete bar).
        want_s = pd.to_datetime(start); want_e = pd.to_datetime(end)
        tol = pd.Timedelta(days=7)
        if not df.empty and df["time"].iloc[0] <= want_s + tol and df["time"].iloc[-1] >= want_e - tol:
            return df
        # else fall through and refetch the full requested window
    df = _fetch_tf(symbol, tf_key, start, end)
    if not df.empty:
        df.to_csv(path, index=False)
    return df


def load_crypto(symbol, start="2022-01-01", end="2026-07-10", force_refresh=False):
    """Return {df_m5, df_h1, df_h4, n_files, span} for a crypto symbol (e.g. 'BTC/USD'),
    matching run_multi_instrument.load_symbol so the same screen/walk-forward can run."""
    try:
        df_m5 = _get_tf(symbol, "M5", start, end, force_refresh)
        df_h1 = _get_tf(symbol, "H1", start, end, force_refresh)
        df_h4 = _get_tf(symbol, "H4", start, end, force_refresh)
    except Exception as e:
        print("  load_crypto(%s) failed: %s" % (symbol, str(e)))
        return None
    if df_m5 is None or df_m5.empty:
        return None
    return {
        "df_m5": df_m5, "df_h1": df_h1, "df_h4": df_h4,
        "n_files": 1,
        "span": (str(df_m5["time"].iloc[0])[:10], str(df_m5["time"].iloc[-1])[:10]),
    }


if __name__ == "__main__":
    # Smoke test: pull a little BTC data and report shape.
    d = load_crypto("BTC/USD", start="2026-05-01", end="2026-07-01")
    if d:
        print("BTC/USD  M5=%d  H1=%d  H4=%d  span=%s" %
              (len(d["df_m5"]), len(d["df_h1"]), len(d["df_h4"]), d["span"]))
        print(d["df_m5"].tail(3).to_string())
