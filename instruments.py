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
        enabled=False, nt8_ready=False,    # NEEDS NT8 chart set up (bridge + strategy)
        note="WF t=+3.38, +0.33R under real costs w/ 2x/3R exit -- strongest micro. Enable once chart is up.",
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
