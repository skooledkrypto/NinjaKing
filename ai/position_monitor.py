"""
ai/position_monitor.py -- AI OBSERVER for open positions (ADVISORY ONLY).

WHAT THIS IS
    A lightweight Claude call that watches ONE open position and returns a terse,
    one-line risk read for the console/log. A second pair of eyes for Connor.

WHAT THIS IS NOT (read this before wiring it anywhere)
    It is an OBSERVER, never a trigger. It does NOT open, close, size, or modify a
    trade. NT8 manages the stop/target natively; the settled project decision is
    that AI does NOT belong on the trade trigger (see memory adaptive-trader-pivot
    / edge-findings -- tested every way, rejected by evidence). This module only
    *comments* so a human has extra context; it never returns an action.

GATING / COST
    * No ANTHROPIC_API_KEY or AI_MONITOR_ENABLED=False  -> no-op (returns None).
    * Uses AI_MONITOR_MODEL (Haiku -- cheapest/fastest) with a tiny token cap.
    * The caller (run_multi) throttles to AI_MONITOR_INTERVAL_SECS per position.

ASCII only, heavy comments (Connor is learning).
"""
import logging

log = logging.getLogger("ninjakng.position_monitor")

# Module-level client -- created once, reused (avoids a new HTTP pool per call).
_client = None


def _get_client():
    global _client
    if _client is None:
        from config import ANTHROPIC_API_KEY
        import anthropic
        _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    return _client


SYSTEM_PROMPT = (
    "You are a risk observer for a single live futures position on a $50k prop "
    "evaluation account. You do NOT place, close, size, or modify trades -- the "
    "platform manages the stop and target natively, and that is not your job. Your "
    "ONLY job is to give the trader a terse, honest second read on RISK right now: "
    "is price stalling, rolling over, approaching the stop, extended/exhausted, or "
    "still working? Point out what you actually see in the numbers. Do NOT tell them "
    "to close or hold and do NOT hedge with disclaimers -- just surface the read. "
    "Answer as ONE line, 30 words max, no preamble, no markdown."
)


def _build_prompt(p):
    """Render the position dict into a compact prompt."""
    lines = [
        "OPEN POSITION -- one-line risk read, please.",
        "Instrument:  %s" % p.get("instrument", "?"),
        "Direction:   %s" % p.get("direction", "?"),
        "Entry:       %.4f" % float(p.get("entry", 0.0)),
        "Stop:        %.4f" % float(p.get("stop", 0.0)),
        "Target:      %.4f" % float(p.get("tp", 0.0)),
        "Current:     %.4f" % float(p.get("current", 0.0)),
        "Unrealized:  $%.0f (%.2fR)" % (float(p.get("pnl_usd", 0.0)), float(p.get("pnl_r", 0.0))),
        "ATR(M5):     %.4f" % float(p.get("atr", 0.0)),
    ]
    bars = p.get("recent_bars")
    if bars:
        lines.append("Recent M5 bars (open,high,low,close), oldest first:")
        lines.extend("  " + str(b) for b in bars)
    return "\n".join(lines)


def observe(position):
    """
    Return a one-line risk read (str) for an open position, or None if the monitor
    is unavailable/disabled/errored. NEVER raises -- a monitor failure must never
    disturb the trade loop.

    position: dict with keys instrument, direction, entry, stop, tp, current,
              pnl_usd, pnl_r, atr, and optional recent_bars (list).
    """
    from config import ANTHROPIC_API_KEY, AI_MONITOR_MODEL

    if not ANTHROPIC_API_KEY:
        return None
    try:
        client = _get_client()
    except Exception as e:  # missing anthropic pkg, bad key object, etc.
        log.warning("position_monitor: client init failed -- %s", str(e))
        return None

    try:
        resp = client.messages.create(
            model=AI_MONITOR_MODEL,
            max_tokens=120,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": _build_prompt(position)}],
        )
        txt = "".join(
            getattr(b, "text", "") for b in resp.content
            if getattr(b, "type", "") == "text"
        ).strip()
        return txt or None
    except Exception as e:
        log.warning("position_monitor: API call failed -- %s", str(e))
        return None
