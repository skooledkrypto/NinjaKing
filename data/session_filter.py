import pytz
from datetime import datetime

# Eastern Time zone (handles EST/EDT DST automatically)
EASTERN = pytz.timezone("America/New_York")


def get_eastern_time():
    """Return current datetime in Eastern Time (EST or EDT)."""
    return datetime.now(pytz.utc).astimezone(EASTERN)


def get_current_session():
    """
    Return the active kill zone session name or None.

    Sessions (Eastern Time):
      LONDON    -- 03:00-05:00 ET (secondary)
      PRE_NY    -- 06:30-09:30 ET (pre-market, validated 75.1% WR, threshold 92)
      NY_OPEN   -- 09:30-11:30 ET (primary)
      AFTERNOON -- 13:30-15:30 ET (optional, higher threshold)

    Returns string session name or None if no session active.
    """
    from config import (
        LONDON_OPEN_START, LONDON_OPEN_END,
        PRE_NY_START, PRE_NY_END, PRE_NY_SESSION_ENABLED,
        NY_OPEN_START, NY_OPEN_END,
        AFTERNOON_START, AFTERNOON_END,
        AFTERNOON_SESSION_ENABLED,
    )

    now = get_eastern_time()

    # Skip weekends -- futures closed
    if now.weekday() >= 5:
        return None

    # Convert current time to minutes-since-midnight for easy comparison
    current_minutes = now.hour * 60 + now.minute

    def to_min(t):
        return t[0] * 60 + t[1]

    london_s = to_min(LONDON_OPEN_START)
    london_e = to_min(LONDON_OPEN_END)
    pre_ny_s = to_min(PRE_NY_START)
    pre_ny_e = to_min(PRE_NY_END)
    ny_s     = to_min(NY_OPEN_START)
    ny_e     = to_min(NY_OPEN_END)
    aft_s    = to_min(AFTERNOON_START)
    aft_e    = to_min(AFTERNOON_END)

    if london_s <= current_minutes < london_e:
        return "LONDON"

    if PRE_NY_SESSION_ENABLED and pre_ny_s <= current_minutes < pre_ny_e:
        return "PRE_NY"

    if ny_s <= current_minutes < ny_e:
        return "NY_OPEN"

    if AFTERNOON_SESSION_ENABLED and aft_s <= current_minutes < aft_e:
        return "AFTERNOON"

    return None


def is_kill_zone_active():
    """Return True if any kill zone is currently active."""
    return get_current_session() is not None


def get_confluence_threshold():
    """Return the required confluence score for the current session."""
    from config import (
        CONFLUENCE_THRESHOLD_NY,
        CONFLUENCE_THRESHOLD_PRE_NY,
        CONFLUENCE_THRESHOLD_AFTERNOON,
    )
    session = get_current_session()
    if session == "AFTERNOON":
        return CONFLUENCE_THRESHOLD_AFTERNOON
    if session == "PRE_NY":
        return CONFLUENCE_THRESHOLD_PRE_NY
    return CONFLUENCE_THRESHOLD_NY


def get_session_size_multiplier():
    """Return position size multiplier for the current session."""
    from config import AFTERNOON_SIZE_MULTIPLIER, PRE_NY_SIZE_MULTIPLIER
    session = get_current_session()
    if session == "AFTERNOON":
        return AFTERNOON_SIZE_MULTIPLIER
    if session == "PRE_NY":
        return PRE_NY_SIZE_MULTIPLIER
    return 1.0


def get_session_info():
    """
    Return a dict summarising current session state.
    Used by dashboard and test_connections.
    """
    from config import (
        LONDON_OPEN_START, LONDON_OPEN_END,
        PRE_NY_START, PRE_NY_END, PRE_NY_SESSION_ENABLED,
        NY_OPEN_START, NY_OPEN_END,
        AFTERNOON_START, AFTERNOON_END,
        AFTERNOON_SESSION_ENABLED,
        MFFU_FLAT_CLOSE_HOUR, MFFU_FLAT_CLOSE_MINUTE,
    )

    now     = get_eastern_time()
    session = get_current_session()
    active  = session is not None

    current_minutes = now.hour * 60 + now.minute

    def to_min(t):
        return t[0] * 60 + t[1]

    london_s  = to_min(LONDON_OPEN_START)
    pre_ny_s  = to_min(PRE_NY_START)
    ny_s      = to_min(NY_OPEN_START)
    aft_s     = to_min(AFTERNOON_START)
    flat      = MFFU_FLAT_CLOSE_HOUR * 60 + MFFU_FLAT_CLOSE_MINUTE

    # Find the closest upcoming kill zone across all enabled sessions
    candidates = [
        ((london_s - current_minutes) % (24 * 60), "LONDON"),
        ((ny_s     - current_minutes) % (24 * 60), "NY_OPEN"),
    ]
    if PRE_NY_SESSION_ENABLED:
        candidates.append(((pre_ny_s - current_minutes) % (24 * 60), "PRE_NY"))
    if AFTERNOON_SESSION_ENABLED:
        candidates.append(((aft_s - current_minutes) % (24 * 60), "AFTERNOON"))
    candidates.sort()
    mins_to_next, next_zone = candidates[0]

    mins_to_flat = (flat - current_minutes) % (24 * 60)

    return {
        "time_et":              now.strftime("%H:%M:%S %Z"),
        "date":                 now.strftime("%Y-%m-%d"),
        "weekday":              now.strftime("%A"),
        "session":              session if session else "INACTIVE",
        "active":               active,
        "threshold":            get_confluence_threshold(),
        "size_multiplier":      get_session_size_multiplier(),
        "mins_to_next_session": mins_to_next,
        "next_session_name":    next_zone,
        "mins_to_flat":         mins_to_flat if active else None,
        "is_weekend":           now.weekday() >= 5,
    }


def is_flat_close_time():
    """
    Return True if it is at or past the forced flat-close time (4:00 PM ET).
    The bot must close all positions before this time.
    """
    from config import MFFU_FLAT_CLOSE_HOUR, MFFU_FLAT_CLOSE_MINUTE
    now = get_eastern_time()
    flat_minutes = MFFU_FLAT_CLOSE_HOUR * 60 + MFFU_FLAT_CLOSE_MINUTE
    current_minutes = now.hour * 60 + now.minute
    return current_minutes >= flat_minutes


def is_in_kill_zone(timestamp=None):
    """
    Return a dict describing kill zone status at the given time.

    timestamp: datetime-like or None (uses current ET time)
    Returns:
        in_zone:            bool
        zone_name:          str ("NY_OPEN" / "PRE_NY" / "LONDON" / "AFTERNOON" / "INACTIVE")
        threshold:          int (90 / 92 / 93 depending on session)
        size_multiplier:    float (1.0 or 0.8)
        minutes_until_next: int (minutes until next kill zone opens)
    """
    from config import (
        LONDON_OPEN_START, LONDON_OPEN_END,
        PRE_NY_START, PRE_NY_END, PRE_NY_SESSION_ENABLED,
        PRE_NY_SIZE_MULTIPLIER,
        NY_OPEN_START, NY_OPEN_END,
        AFTERNOON_START, AFTERNOON_END,
        AFTERNOON_SESSION_ENABLED,
        CONFLUENCE_THRESHOLD_NY,
        CONFLUENCE_THRESHOLD_PRE_NY,
        CONFLUENCE_THRESHOLD_AFTERNOON,
        AFTERNOON_SIZE_MULTIPLIER,
    )

    if timestamp is None:
        now = get_eastern_time()
    else:
        if hasattr(timestamp, "tzinfo") and timestamp.tzinfo is not None:
            now = timestamp.astimezone(EASTERN)
        else:
            now = EASTERN.localize(timestamp) if hasattr(EASTERN, "localize") else timestamp

    # Weekends -- no kill zones
    if now.weekday() >= 5:
        return {
            "in_zone": False, "zone_name": "INACTIVE",
            "threshold": CONFLUENCE_THRESHOLD_NY,
            "size_multiplier": 1.0,
            "minutes_until_next": 0,
        }

    current_minutes = now.hour * 60 + now.minute

    def to_min(t):
        return t[0] * 60 + t[1]

    london_s  = to_min(LONDON_OPEN_START)
    london_e  = to_min(LONDON_OPEN_END)
    pre_ny_s  = to_min(PRE_NY_START)
    pre_ny_e  = to_min(PRE_NY_END)
    ny_s      = to_min(NY_OPEN_START)
    ny_e      = to_min(NY_OPEN_END)
    aft_s     = to_min(AFTERNOON_START)
    aft_e     = to_min(AFTERNOON_END)

    zone_name = "INACTIVE"
    in_zone   = False
    threshold = CONFLUENCE_THRESHOLD_NY
    size_mult = 1.0

    if london_s <= current_minutes < london_e:
        zone_name = "LONDON"
        in_zone   = True
    elif PRE_NY_SESSION_ENABLED and pre_ny_s <= current_minutes < pre_ny_e:
        zone_name = "PRE_NY"
        in_zone   = True
        threshold = CONFLUENCE_THRESHOLD_PRE_NY
        size_mult = PRE_NY_SIZE_MULTIPLIER
    elif ny_s <= current_minutes < ny_e:
        zone_name = "NY_OPEN"
        in_zone   = True
    elif AFTERNOON_SESSION_ENABLED and aft_s <= current_minutes < aft_e:
        zone_name = "AFTERNOON"
        in_zone   = True
        threshold = CONFLUENCE_THRESHOLD_AFTERNOON
        size_mult = AFTERNOON_SIZE_MULTIPLIER

    # Find the closest upcoming kill zone. Modulo pushes zones that already
    # started today to ~24h away so the minimum always points to the next open.
    candidates = [
        ((london_s - current_minutes) % (24 * 60), "LONDON"),
        ((ny_s     - current_minutes) % (24 * 60), "NY_OPEN"),
    ]
    if PRE_NY_SESSION_ENABLED:
        candidates.append(((pre_ny_s - current_minutes) % (24 * 60), "PRE_NY"))
    if AFTERNOON_SESSION_ENABLED:
        candidates.append(((aft_s - current_minutes) % (24 * 60), "AFTERNOON"))

    candidates.sort()
    mins_until_next, next_zone_name = candidates[0]

    return {
        "in_zone":            in_zone,
        "zone_name":          zone_name,
        "threshold":          threshold,
        "size_multiplier":    size_mult,
        "minutes_until_next": mins_until_next,
        "next_zone_name":     next_zone_name,
    }


def get_orb_window(timestamp=None):
    """
    Return True if current ET time is within the Opening Range Breakout window
    (09:30 to 09:35 EST) -- the first 5-minute bar after NY open.
    The ORB range is locked at 09:35.

    timestamp: datetime or None (uses current ET time)
    """
    if timestamp is None:
        now = get_eastern_time()
    else:
        if hasattr(timestamp, "tzinfo") and timestamp.tzinfo is not None:
            now = timestamp.astimezone(EASTERN)
        else:
            now = EASTERN.localize(timestamp) if hasattr(EASTERN, "localize") else timestamp

    current_minutes = now.hour * 60 + now.minute
    orb_start = 9 * 60 + 30   # 09:30
    orb_end   = 9 * 60 + 35   # 09:35
    return orb_start <= current_minutes < orb_end
