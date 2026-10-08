"""
News filter -- blocks trading 2 minutes before and after
high-impact economic events that cause unpredictable moves.

Hard-coded for 2026 based on the standard Fed/BLS release schedule.
Update NEWS_EVENTS each quarter.

Usage:
    from data.news_filter import is_news_blackout, get_next_news_event
"""

import logging
from datetime import datetime, timedelta

import pytz

log     = logging.getLogger("ninjakng.news")
EASTERN = pytz.timezone("America/New_York")


# ------------------------------------------------------------------
# HIGH IMPACT NEWS CALENDAR 2026
# Format: (year, month, day, hour, minute, event_name)
# All times Eastern
# Update quarterly -- these are the standard Fed/BLS schedule dates
# ------------------------------------------------------------------
NEWS_EVENTS = [
    # FOMC meetings (decision day, 2:00 PM ET)
    (2026, 1, 29, 14, 0,  "FOMC"),
    (2026, 3, 19, 14, 0,  "FOMC"),
    (2026, 5, 7,  14, 0,  "FOMC"),
    (2026, 6, 17, 14,  0, "FOMC"),          # June 17: rate decision 14:00 ET
    (2026, 6, 17, 14, 30, "FOMC_PRESSER"), # June 17: Chair Warsh presser 14:30 ET
    (2026, 7, 30, 14, 0,  "FOMC"),
    (2026, 9, 17, 14, 0,  "FOMC"),
    (2026, 11, 5, 14, 0,  "FOMC"),
    (2026, 12, 17, 14, 0, "FOMC"),

    # CPI releases (8:30 AM ET, second or third week of month)
    (2026, 1, 15, 8, 30,  "CPI"),
    (2026, 2, 12, 8, 30,  "CPI"),
    (2026, 3, 12, 8, 30,  "CPI"),
    (2026, 4, 14, 8, 30,  "CPI"),
    (2026, 5, 13, 8, 30,  "CPI"),
    (2026, 6, 11, 8, 30,  "CPI"),
    (2026, 7, 14, 8, 30,  "CPI"),
    (2026, 8, 13, 8, 30,  "CPI"),
    (2026, 9, 11, 8, 30,  "CPI"),
    (2026, 10, 15, 8, 30, "CPI"),
    (2026, 11, 12, 8, 30, "CPI"),
    (2026, 12, 11, 8, 30, "CPI"),

    # NFP Non-Farm Payrolls (first Friday of month, 8:30 AM ET)
    (2026, 1, 9,  8, 30,  "NFP"),
    (2026, 2, 6,  8, 30,  "NFP"),
    (2026, 3, 6,  8, 30,  "NFP"),
    (2026, 4, 3,  8, 30,  "NFP"),
    (2026, 5, 1,  8, 30,  "NFP"),
    (2026, 6, 5,  8, 30,  "NFP"),
    (2026, 7, 10, 8, 30,  "NFP"),
    (2026, 8, 7,  8, 30,  "NFP"),
    (2026, 9, 4,  8, 30,  "NFP"),
    (2026, 10, 2, 8, 30,  "NFP"),
    (2026, 11, 6, 8, 30,  "NFP"),
    (2026, 12, 4, 8, 30,  "NFP"),

    # GDP (first revision, 8:30 AM ET, end of month)
    (2026, 1, 29, 8, 30,  "GDP"),
    (2026, 4, 29, 8, 30,  "GDP"),
    (2026, 7, 30, 8, 30,  "GDP"),
    (2026, 10, 29, 8, 30, "GDP"),

    # PPI (day after CPI, 8:30 AM ET)
    (2026, 1, 16, 8, 30,  "PPI"),
    (2026, 2, 13, 8, 30,  "PPI"),
    (2026, 3, 13, 8, 30,  "PPI"),
    (2026, 4, 15, 8, 30,  "PPI"),
    (2026, 5, 14, 8, 30,  "PPI"),
    (2026, 6, 12, 8, 30,  "PPI"),
    (2026, 7, 15, 8, 30,  "PPI"),
    (2026, 8, 14, 8, 30,  "PPI"),
    (2026, 9, 12, 8, 30,  "PPI"),
    (2026, 10, 16, 8, 30, "PPI"),
    (2026, 11, 13, 8, 30, "PPI"),
    (2026, 12, 12, 8, 30, "PPI"),

    # Retail Sales (mid-month, 8:30 AM ET -- Tier 1 market mover)
    (2026, 1, 16, 8, 30,  "RETAIL_SALES"),
    (2026, 2, 13, 8, 30,  "RETAIL_SALES"),
    (2026, 3, 13, 8, 30,  "RETAIL_SALES"),
    (2026, 4, 15, 8, 30,  "RETAIL_SALES"),
    (2026, 5, 15, 8, 30,  "RETAIL_SALES"),
    (2026, 6, 16, 8, 30,  "RETAIL_SALES"),
    (2026, 7, 15, 8, 30,  "RETAIL_SALES"),
    (2026, 8, 14, 8, 30,  "RETAIL_SALES"),
    (2026, 9, 15, 8, 30,  "RETAIL_SALES"),
    (2026, 10, 15, 8, 30, "RETAIL_SALES"),
    (2026, 11, 13, 8, 30, "RETAIL_SALES"),
    (2026, 12, 15, 8, 30, "RETAIL_SALES"),
]


def _build_event_datetimes():
    """Convert news event tuples to aware Eastern datetime objects."""
    events = []
    for y, mo, d, h, mi, name in NEWS_EVENTS:
        try:
            naive = datetime(y, mo, d, h, mi)
            aware = EASTERN.localize(naive)
            events.append((aware, name))
        except Exception:
            pass
    return events


_EVENT_DATETIMES = _build_event_datetimes()
BLACKOUT_MINUTES = 2


def is_news_blackout(dt_et=None):
    """
    Return (blackout: bool, event_name: str or None, minutes_to_event: int).
    blackout=True means do not open new trades.
    Also blocks 2 minutes after event to let volatility settle.
    """
    if dt_et is None:
        dt_et = datetime.now(pytz.utc).astimezone(EASTERN)
    elif dt_et.tzinfo is None:
        dt_et = EASTERN.localize(dt_et)

    window = timedelta(minutes=BLACKOUT_MINUTES)

    for event_time, name in _EVENT_DATETIMES:
        diff = (event_time - dt_et).total_seconds() / 60.0
        if -BLACKOUT_MINUTES <= diff <= BLACKOUT_MINUTES:
            return True, name, int(diff)

    return False, None, 0


def get_next_news_event(dt_et=None):
    """
    Return (event_name, event_time, minutes_away) for the next upcoming event.
    Returns None if no events found in next 7 days.
    """
    if dt_et is None:
        dt_et = datetime.now(pytz.utc).astimezone(EASTERN)
    elif dt_et.tzinfo is None:
        dt_et = EASTERN.localize(dt_et)

    cutoff = dt_et + timedelta(days=7)
    upcoming = [
        (t, n) for t, n in _EVENT_DATETIMES
        if dt_et < t <= cutoff
    ]

    if not upcoming:
        return None

    upcoming.sort(key=lambda x: x[0])
    event_time, name = upcoming[0]
    minutes_away = int((event_time - dt_et).total_seconds() / 60)
    return name, event_time, minutes_away


def get_news_status():
    """Return a status dict for dashboard display."""
    blackout, event_name, mins_to_event = is_news_blackout()
    next_event = get_next_news_event()

    return {
        "blackout":        blackout,
        "event_name":      event_name,
        "mins_to_event":   mins_to_event,
        "next_event_name": next_event[0] if next_event else None,
        "next_event_mins": next_event[2] if next_event else None,
    }
