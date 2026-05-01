"""
Signal Writer -- writes trade orders for NT8 execution via file bridge.

Paper mode (PAPER_TRADING=True):
  Returns immediately with status=PAPER, fill_price=entry_price.
  No files written. Python manages position tracking directly.

Live mode (PAPER_TRADING=False):
  Sprint 9 only. Requires NinjaKingStrategy.cs (not NinjaKingBridge.cs).
  NinjaKingBridge is a data-only indicator and cannot execute orders.
  Until Sprint 9, live mode logs a warning and returns a simulated fill.

db_path is accepted but ignored (kept for API compatibility).
"""

import logging
import os
import uuid
from datetime import datetime

import pytz

log     = logging.getLogger("ninjakng.signal_writer")
EASTERN = pytz.timezone("America/New_York")


def _shared_dir():
    from config import BASE_DIR
    return os.path.join(BASE_DIR, "shared")



def write_signal(
    direction,
    contracts,
    entry_price,
    stop_loss,
    tp1,
    tp2,
    tp3,
    paper_trading=True,
    db_path=None,
    instrument=None,
):
    """
    Submit an order signal.

    direction:    "LONG" or "SHORT"
    contracts:    number of MNQ contracts
    entry_price:  desired entry price
    stop_loss:    stop loss price
    tp1, tp2, tp3: take profit levels
    paper_trading: True = simulate fill immediately (no NT8 required)

    Returns dict: signal_id, status, fill_price, error
    """
    from config import PAPER_TRADING, INSTRUMENT

    live = not (paper_trading if paper_trading is not None else PAPER_TRADING)
    inst = instrument or INSTRUMENT

    signal_id = "NK_%s" % uuid.uuid4().hex[:16].upper()

    result = {
        "signal_id":  signal_id,
        "status":     "PENDING" if live else "PAPER",
        "fill_price": entry_price,
        "error":      None,
    }

    log.info(
        "Signal: %s %s x%d entry=%.2f sl=%.2f [%s]",
        direction, inst, contracts, entry_price, stop_loss, result["status"]
    )

    # Paper mode: immediate simulated fill -- no files needed
    if not live:
        log.info("Paper trade simulated: %s fill=%.2f", signal_id, entry_price)
        return result

    # Live mode: Sprint 9 only -- NinjaKingStrategy.cs required
    # NinjaKingBridge.cs is data-only and cannot execute orders.
    log.warning(
        "LIVE MODE: Manual execution required -- "
        "NinjaKingStrategy.cs not yet implemented (Sprint 9). "
        "Signal %s %s x%d entry=%.2f sl=%.2f",
        signal_id, direction, contracts, entry_price, stop_loss
    )
    result["status"]     = "PAPER"
    result["fill_price"] = entry_price
    result["error"]      = "Live execution requires Sprint 9 NinjaKingStrategy.cs"
    return result


def get_signal_status(signal_id, db_path=None):
    """Return status of a signal (paper mode: always PAPER)."""
    return {"status": "PAPER", "fill_price": None, "fill_time": None, "error_msg": None}
