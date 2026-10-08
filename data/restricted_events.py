"""
Restricted events gate -- TradeDay compliance.

TradeDay requires the account to be FLAT during high-impact events listed on
their dashboard. This module enforces that via two mechanisms:

  1. is_restricted_blackout(): blocks new entries during the buffer window.
     Fail-safe: any exception returns BLOCKED (True), never ALLOWED.

  2. get_approaching_event(): returns approaching event details so the
     trading loop can write flatten_requested.txt before the window opens.

  3. write_flatten_request(): writes shared/signals/flatten_requested.txt
     which NT8 CS polls in OnBarUpdate to close open positions natively.

Event list lives in config.RESTRICTED_EVENTS (config-editable).
Buffer window is config.RESTRICTED_EVENT_BUFFER_MINUTES (default 15 min).
"""

import logging
import os
from datetime import datetime

import pytz

log     = logging.getLogger("ninjakng.restricted_events")
EASTERN = pytz.timezone("America/New_York")


def _shared_dir():
    from config import BASE_DIR
    return os.path.join(BASE_DIR, "shared")


def _get_events():
    """Return list of (event_time_aware, name) from config.RESTRICTED_EVENTS."""
    from config import RESTRICTED_EVENTS
    events = []
    for y, mo, d, h, mi, name in RESTRICTED_EVENTS:
        try:
            aware = EASTERN.localize(datetime(y, mo, d, h, mi))
            events.append((aware, name))
        except Exception:
            pass
    return events


def is_restricted_blackout(dt_et=None):
    """
    Return (blocked: bool, reason: str).
    blocked=True if dt_et falls within ±BUFFER_MINUTES of a restricted event.
    Fail-safe: returns (True, reason) on any exception — never silently allows.
    """
    try:
        from config import RESTRICTED_EVENT_BUFFER_MINUTES
        if dt_et is None:
            dt_et = datetime.now(pytz.utc).astimezone(EASTERN)
        elif dt_et.tzinfo is None:
            dt_et = EASTERN.localize(dt_et)

        buf = RESTRICTED_EVENT_BUFFER_MINUTES
        for event_time, name in _get_events():
            diff_min = (event_time - dt_et).total_seconds() / 60.0
            if -buf <= diff_min <= buf:
                if diff_min >= 0:
                    return True, "%s in %.0f min — entries blocked (TradeDay compliance)" % (name, diff_min)
                else:
                    return True, "%s %.0f min ago — entries blocked (post-event buffer)" % (name, abs(diff_min))

        return False, ""
    except Exception as e:
        log.error("restricted_events.is_restricted_blackout error — %s — BLOCKING as fail-safe", str(e))
        return True, "Restricted events check error — blocking as fail-safe: %s" % str(e)


def get_approaching_event(dt_et=None):
    """
    Return (name, event_time, minutes_away) if a restricted event falls within
    BUFFER_MINUTES in the future. Returns None if no event is approaching.
    Fail-safe: returns None on exception (caller handles gracefully).
    """
    try:
        from config import RESTRICTED_EVENT_BUFFER_MINUTES
        if dt_et is None:
            dt_et = datetime.now(pytz.utc).astimezone(EASTERN)
        elif dt_et.tzinfo is None:
            dt_et = EASTERN.localize(dt_et)

        buf = RESTRICTED_EVENT_BUFFER_MINUTES
        upcoming = []
        for event_time, name in _get_events():
            mins = (event_time - dt_et).total_seconds() / 60.0
            if 0 < mins <= buf:
                upcoming.append((event_time, name, mins))

        if not upcoming:
            return None

        upcoming.sort(key=lambda x: x[0])
        event_time, name, mins = upcoming[0]
        return name, event_time, mins
    except Exception as e:
        log.warning("restricted_events.get_approaching_event error — %s", str(e))
        return None


def write_flatten_request():
    """
    Write shared/signals/flatten_requested.txt.
    NT8 CS polls for this file in OnBarUpdate and closes any open position.
    Python writes it proactively before a restricted event window opens.
    """
    try:
        sig_dir = os.path.join(_shared_dir(), "signals")
        os.makedirs(sig_dir, exist_ok=True)
        path = os.path.join(sig_dir, "flatten_requested.txt")
        ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "w") as f:
            f.write(ts)
        log.info("flatten_requested.txt written at %s", ts)
    except Exception as e:
        log.error("restricted_events.write_flatten_request failed — %s", str(e))
