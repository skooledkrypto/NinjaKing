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
        commission_rt=1.40,     # TradeDay round-turn $/contract -- subtracted from journaled P&L so it is NET (matches the real account)
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        benchmark_exp_r=0.22,   # validated WF expectancy -- reflections compare live trades to this
        enabled=True,  nt8_ready=True,     # chart already running
        note="DEMOTED 2026-07-17: trailing-6mo expectancy went NEGATIVE (2026: -0.05R over 72 "
             "trades vs +0.30R in 2024/25) while every other root improved. Held at 1-contract "
             "validation size until edge_decay shows a positive quarter. 2024-25 WF was robust.",
    ),
    "MYM": dict(
        name="MYM", desc="Micro E-mini Dow ($0.50 x index)",
        point_value=0.50,       # $0.50 per index point; 1 tick (1.0) = $0.50
        tick_size=1.0,
        commission_rt=1.40,     # TradeDay round-turn $/contract (net-P&L match)
        stop_scale=2.0, r_target=3.0, max_contracts=5,   # raised 2026-07-17: 0.25% sizing needs ~5 (median risk ~$25/ct)
        benchmark_exp_r=0.26,   # validated WF expectancy -- reflections compare live trades to this
        enabled=True, nt8_ready=True,      # verified 2026-07-13: bridge feeding, heartbeat ENABLED
        note="WF t=+3.38, +$12.5/trade. LIVE-verified: mym_m5.csv fresh, state_MYM ok. "
             "2026 expectancy +0.33R (healthy).",
    ),
    "MGC": dict(
        name="MGC", desc="Micro Gold (10 troy oz)",
        point_value=10.0,       # $10 per $1.00/oz move; 1 tick (0.10) = $1.00
        tick_size=0.10,
        commission_rt=1.40,     # TradeDay round-turn $/contract (net-P&L match)
        stop_scale=2.0, r_target=3.0, max_contracts=2,   # raised 2026-07-17 (median risk ~$76/ct; 0.25% budget = 1-2)
        benchmark_exp_r=0.28,   # validated WF expectancy -- reflections compare live trades to this
        enabled=True, nt8_ready=True,      # verified 2026-07-13: bridge feeding, heartbeat ENABLED
        note="WF t=+2.55, 5/5 folds, +$31/trade (2.5x crude's edge). LIVE-verified: mgc_m5.csv fresh. "
             "2026 expectancy +0.41R -- BEST in book. Old thin-data REJECT verdict is superseded.",
    ),
    "MHG": dict(
        name="MHG", desc="Micro Copper (2,500 lb)",
        point_value=2500.0,     # $2,500 per $1.00/lb move; 1 tick (0.0005) = $1.25
        tick_size=0.0005,
        commission_rt=1.40,     # TradeDay round-turn $/contract (net-P&L match)
        stop_scale=2.0, r_target=3.0, max_contracts=2,   # median risk ~$44/ct; 0.25% budget = 2-3
        benchmark_exp_r=0.30,   # validated WF expectancy -- reflections compare live trades to this
        enabled=False, nt8_ready=True,     # BENCHED 2026-07-31: edge_decay recent-40%% window is
        # NEGATIVE (exp -$11.5/trade, PF 0.88, 2026Q2 -$49.5/trade) -- the validated rotation rule
        # says sit out and re-validate on the next data refresh before trading it live again.
        note="WF t=+3.19, +$19.5/trade. BENCHED 2026-07-31 by edge_decay (recent window dead); "
             "re-run edge_decay on fresh data before re-enabling.",
    ),
    "SIL": dict(
        name="SIL", desc="Micro Silver (1,000 troy oz) -- BIG contract (~$280 risk/trade)",
        point_value=1000.0,     # $1,000 per $1.00/oz move; 1 tick (0.005) = $5.00
        tick_size=0.005,
        commission_rt=1.40,     # TradeDay round-turn $/contract (net-P&L match)
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        benchmark_exp_r=0.22,   # validated WF expectancy -- reflections compare live trades to this
        enabled=True, nt8_ready=False,     # ENABLED 2026-07-17 (Connor approved book widening):
        # sized by the MAX_SINGLE_TRADE_RISK_PCT 1-contract allowance -- setups wider than
        # 0.35% of account are auto-skipped, so only its tighter half trades.
        note="WF t=+2.39, 5/5 folds, +$155/trade; 2026 expectancy +0.61R (strongest recent). "
             "Median risk ~$166/ct -> trades via the 0.35% single-trade allowance, cap 1.",
    ),

    "MBT": dict(
        name="MBT", desc="Micro Bitcoin (0.1 BTC)",
        point_value=0.10,       # $0.10 per $1.00 BTC move; 1 tick (5.0) = $0.50
        tick_size=5.0,
        commission_rt=2.50,     # crypto RT is higher (net-P&L match)
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        benchmark_exp_r=0.48,   # from its validation note (+$20/trade on ~$42 risk)
        enabled=False, nt8_ready=True,     # BENCHED 2026-07-31: edge_decay recent-40%% window is the
        # WORST on the book (exp -$46.0/trade, PF 0.49; 3 of last 4 quarters negative). Also its
        # H4 feed is currently starved (28 bars). Sit out; re-validate before re-enabling.
        note="WF t=+2.40, +$20/trade. BENCHED 2026-07-31 by edge_decay (recent window dead, "
             "PF 0.49); re-run edge_decay on fresh data before re-enabling.",
    ),

    # --- ROBUST in BACKTEST but FLAGGED / NOT enabled (deliberate off) ---
    "MES": dict(
        name="MES", desc="Micro E-mini S&P ($5 x index)",
        point_value=5.0, tick_size=0.25,
        commission_rt=1.40,     # TradeDay round-turn $/contract (net-P&L match)
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        benchmark_exp_r=0.16,   # validated WF expectancy -- reflections compare live trades to this
        enabled=True, nt8_ready=True,      # 2026-07-19: strategy heartbeat live BUT the Bridge
        # indicator is NOT writing mes_*.csv (files 21 days stale). Safe to leave True: build_df's
        # 10-min freshness gate blocks it until the Bridge is added to the MES chart, then it
        # auto-activates. VALIDATION mode (cap 1).
        note="Backtest-robust w/ new exit (WF t=+2.04, +$18.7/tr); 2026 +0.38R. VALIDATION cap 1 -- "
             "prior REAL live failure was under the old exit; measure real fills before scaling. "
             "2026-07-19: WAITING on Bridge indicator (mes_m5.csv stale).",
    ),
    "MNQ": dict(
        name="MNQ", desc="Micro E-mini Nasdaq ($2 x index)",
        point_value=2.0, tick_size=0.25,
        commission_rt=1.40,     # TradeDay round-turn $/contract (net-P&L match)
        stop_scale=2.0, r_target=3.0, max_contracts=1,
        benchmark_exp_r=0.21,   # validated WF expectancy -- reflections compare live trades to this
        enabled=False, nt8_ready=True,     # BENCHED 2026-07-31: edge_decay recent-40%% window is
        # NEGATIVE (exp -$11.8/trade, PF 0.90; 2026Q1+Q2 both negative) -- consistent with the
        # 'most likely to decay first' flag below. Bridge (legacy m5/h1/h4.csv) stays live for data.
        note="Backtest-robust w/ new exit (WF t=+2.54). BENCHED 2026-07-31 by edge_decay (recent "
             "window dead); re-run edge_decay on fresh data before re-enabling.",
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
# Raised 2->3 on 2026-07-17: at cap 2 the widened book skipped ~25% of its setups in
# backtest; 3 concurrent at 0.25%/trade = ~0.75% aggregate, well inside the $800 day-stop.
MAX_CONCURRENT_POSITIONS = 3


def enabled_instruments():
    """Return specs that are enabled AND flagged nt8_ready (chart running)."""
    return [s for s in INSTRUMENTS.values() if s["enabled"] and s["nt8_ready"]]
