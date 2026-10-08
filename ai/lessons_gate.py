"""
ai/lessons_gate.py -- SHADOW lessons gate: the reflection loop talking back to the
live bot at ENTRY time, without touching the trigger.

How the learning loop closes (added 2026-07-30, after 07-30's MES losses repeated
the exact 07-21 setup and nobody noticed until after the fact):

  1. mcl_reflect.py groups every closed trade by its full setup SIGNATURE
     (instrument|direction|session|vwap_side|regime) and flags signatures that
     have ONLY ever lost (>=2 losses, 0 wins) -> shared/reports/reflections/
     avoid_list.json.
  2. run_multi calls shadow_check() right before sending each live signal. On a
     match it prints a loud LESSON-MATCH advisory and appends a line here to
     shared/reports/reflections/shadow_gate.log -- but the trade IS STILL TAKEN.
  3. Over time shadow_gate.log becomes the honest scorecard: how would the
     lessons gate have done if it were real? Only if that record (plus a proper
     backtest) says "it helps" does a signature ever become an actual filter.

Why shadow-only: AI/heuristics on the trigger were tested every way and rejected
(see memory adaptive-trader-pivot); the deterministic sweep IS the validated edge.
A 2-3 trade losing signature is very plausibly noise -- acting on it live would be
exactly the over-reactive tinkering the edge-findings memo warns about. So the
gate observes, records, and shuts up.

ASCII only, os.path, heavy comments (Connor is learning).
"""
import os
import json
from datetime import datetime

import pytz

import config

EASTERN = pytz.timezone("America/New_York")

_REFLECT_DIR = os.path.join(config.BASE_DIR, "shared", "reports", "reflections")
_AVOID_PATH  = os.path.join(_REFLECT_DIR, "avoid_list.json")
_SHADOW_LOG  = os.path.join(_REFLECT_DIR, "shadow_gate.log")

# mtime-cached so the 10s scan loop isn't re-parsing JSON all day.
_cache = {"mtime": None, "sigs": {}}


def signature(instrument, direction, session, vwap_side, regime):
    """Must build the signature EXACTLY like mcl_reflect._sig_of does, or the
    lookup silently never matches."""
    return "|".join([
        (instrument or "?").upper(),
        (direction or "?").upper(),
        session or "?",
        vwap_side or "?",
        regime or "?",
    ])


def _load():
    """Return {signature: entry} from avoid_list.json (cached by mtime). A missing
    or unreadable file just means 'no lessons yet' -- never an error the trade
    loop has to care about."""
    try:
        mtime = os.path.getmtime(_AVOID_PATH)
    except OSError:
        return {}
    if _cache["mtime"] == mtime:
        return _cache["sigs"]
    try:
        with open(_AVOID_PATH, "r", encoding="utf-8") as f:
            body = json.load(f)
        sigs = {e["signature"]: e for e in body.get("signatures", []) if e.get("signature")}
    except Exception:
        sigs = {}
    _cache["mtime"] = mtime
    _cache["sigs"] = sigs
    return sigs


def shadow_check(instrument, direction, session, vwap_side, regime):
    """Called by run_multi right before a live entry. Returns the matched avoid-list
    entry (dict) if this setup is a flagged repeating loser, else None. On a match,
    also appends a scorecard line to shadow_gate.log so we can later measure what
    the gate WOULD have saved. Fully fail-safe: never raises into the trade loop."""
    try:
        sig = signature(instrument, direction, session, vwap_side, regime)
        hit = _load().get(sig)
        if not hit:
            return None
        ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        try:
            os.makedirs(_REFLECT_DIR, exist_ok=True)
            with open(_SHADOW_LOG, "a", encoding="utf-8") as f:
                # One line per would-skip: when, what, and the record that flagged it.
                # Filling in how the trade ACTUALLY went (journal by entry time) is
                # the later analysis step that scores the gate.
                f.write("%s|WOULD_SKIP|%s|losses=%d/%d|total_r=%.2f|%s\n"
                        % (ts, sig, hit.get("losses", 0), hit.get("n", 0),
                           hit.get("total_r", 0.0), hit.get("confidence", "?")))
        except OSError:
            pass
        return hit
    except Exception:
        return None
