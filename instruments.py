"""
instruments.py -- registry of live-tradeable instruments for the multi-instrument runner.

ONLY instruments whose sweep edge survives REALISTIC transaction costs OUT-OF-SAMPLE with
the wider-stop/3R exit belong here (see shared/reports/exit_validation_2026-07-13.md and the
micro-economics check). Everything else (grains, rates, FX, and M2K at micro commissions)
was rejected and is intentionally absent.

point_value = USD per 1.0 move in the instrument's quoted price. This is the SIZING
MULTIPLIER -- a wrong value is the bug that blows an eval, so each is annotated with its
contract math. tick_size is informational. stop_scale/r_target are the validated exit.
'enabled' gates what the runner actually trades; 'nt8_ready' flags whether its NT8 chart
(NinjaKingBridge + NinjaKingStrategy writing <inst>_m5.csv / state_<inst>.txt) is set up.

To add an instrument to tonight's session: set up its NT8 chart, set nt8_ready + enabled True.
"""

INSTRUMENTS = {
    # --- VERIFIED cost-robust, eval-sized (micros). Trade these. ---
    "MCL": dict(
        name="MCL", desc="Micro WTI crude (100 bbl)",
        point_value=100.0,      # $100 per $1.00/bbl move; 1 tick (0.01) = $1
        tick_size=0.01,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=True,  nt8_ready=True,     # chart already running
        note="WF t=+2.10, +0.21R under real costs w/ 2x/3R exit. Live-wired since 2026-07-12.",
    ),
    "MYM": dict(
        name="MYM", desc="Micro E-mini Dow ($0.50 x index)",
        point_value=0.50,       # $0.50 per index point; 1 tick (1.0) = $0.50
        tick_size=1.0,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=True, nt8_ready=True,      # verified 2026-07-13: bridge feeding, heartbeat ENABLED
        note="WF t=+3.38, +$12.5/trade. LIVE-verified: mym_m5.csv fresh, state_MYM ok.",
    ),
    "MGC": dict(
        name="MGC", desc="Micro Gold (10 troy oz)",
        point_value=10.0,       # $10 per $1.00/oz move; 1 tick (0.10) = $1.00
        tick_size=0.10,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=True, nt8_ready=True,      # verified 2026-07-13: bridge feeding, heartbeat ENABLED
        note="WF t=+2.55, 5/5 folds, +$31/trade (2.5x crude's edge). LIVE-verified: mgc_m5.csv fresh.",
    ),
    "MHG": dict(
        name="MHG", desc="Micro Copper (2,500 lb)",
        point_value=2500.0,     # $2,500 per $1.00/lb move; 1 tick (0.0005) = $1.25
        tick_size=0.0005,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=True, nt8_ready=False,     # BROKEN 2026-07-13: chart has NO DATA (no mhg_m5.csv,
        # no state file) though the strategy loaded. NinjaTrader data-feed issue for MHG -- fix the
        # data subscription / reload the copper contract, confirm bars show, THEN set nt8_ready=True.
        note="WF t=+3.19, +$19.5/trade. HELD OFF: MHG chart feed is dead (no bars). Fix NT8 data first.",
    ),
    "SIL": dict(
        name="SIL", desc="Micro Silver (1,000 troy oz) -- BIG contract (~$280 risk/trade)",
        point_value=1000.0,     # $1,000 per $1.00/oz move; 1 tick (0.005) = $5.00
        tick_size=0.005,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=False, nt8_ready=False,    # validated but HIGH per-trade risk -- enable deliberately
        note="WF t=+2.39, 5/5 folds, +$155/trade BUT ~$280 risk/trade (14% of $2k DD). "
             "High reward + high risk -- enable deliberately and size carefully.",
    ),

    "MBT": dict(
        name="MBT", desc="Micro Bitcoin (0.1 BTC)",
        point_value=0.10,       # $0.10 per $1.00 BTC move; 1 tick (5.0) = $0.50
        tick_size=5.0,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=True, nt8_ready=False,
        note="WF t=+2.40, +$20/trade, ~$42 risk/trade. Revives with new exit. TradeDay ALLOWS crypto, "
             "BUT NT8 has NO MBT DATA FEED (2026-07-13, same as MHG) -- can't chart/execute. BLOCKED until "
             "CME crypto market data is enabled on the NT8 data connection. Edge is ready; data is not.",
    ),

    # --- ROBUST in BACKTEST but FLAGGED / NOT enabled (deliberate off) ---
    "MES": dict(
        name="MES", desc="Micro E-mini S&P ($5 x index)",
        point_value=5.0, tick_size=0.25,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=False, nt8_ready=False,
        note="Backtest-robust w/ new exit (WF t=+2.04, +$18.7/tr) BUT the sweep FAILED prior REAL "
             "live tests on MES/MNQ. Re-test with real-fill measurement before trusting -- do NOT blind-enable.",
    ),
    "MNQ": dict(
        name="MNQ", desc="Micro E-mini Nasdaq ($2 x index)",
        point_value=2.0, tick_size=0.25,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=False, nt8_ready=False,
        note="Backtest-robust w/ new exit (WF t=+2.54, +$28.8/tr, 13.7/mo) BUT failed prior REAL live "
             "tests. Most HFT-saturated market -- backtest edge most likely to evaporate on real fills. Re-test first.",
    ),

    # --- ROBUST but NOT enabled (here for record; deliberate off) ---
    "HO": dict(
        name="HO", desc="Heating oil FULL (42,000 gal) -- NO micro exists",
        point_value=42000.0,    # $42,000 per $1.00/gal; 1 tick (0.0001) = $4.20
        tick_size=0.0001,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=False, nt8_ready=False,
        note="WF t=+4.08 (strongest edge) BUT full-size: ~$400-800 risk/contract -- big for a $50k eval. "
             "Enable only deliberately with that risk in mind.",
    ),
    "M2K": dict(
        name="M2K", desc="Micro Russell 2000 ($5 x index)",
        point_value=5.0,
        tick_size=0.10,
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        enabled=False, nt8_ready=False,
        note="REJECTED at micro economics (WF t=+1.46 < 1.5; commission eats the edge). Do NOT enable.",
    ),
}

# Account-level guard: cap simultaneous open positions across ALL instruments so aggregate
# risk stays bounded even if several fire at once (TradeDay DD is account-wide, not per-inst).
MAX_CONCURRENT_POSITIONS = 2


def enabled_instruments():
    """Return specs that are enabled AND flagged nt8_ready (chart running)."""
    return [s for s in INSTRUMENTS.values() if s["enabled"] and s["nt8_ready"]]
