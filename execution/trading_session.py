"""Weekend rules for autonomous trading, plus the one clock they use.

The rules are pure functions of the UTC time passed in. Callers read
utc_now() through this module, so tests can pin the clock in one place.

FX closes Friday 17:00 New York, which is 21:00 UTC in summer and 22:00
UTC in winter. The fixed UTC times below are safe in both seasons, so no
time zone database is needed.

A stop cannot protect a position while the market is closed: price can
reopen far beyond it. So new entries stop on Friday afternoon, and any
position still open is closed before the market shuts.
"""

from datetime import datetime, timezone

FRIDAY_ENTRY_CUTOFF_HOUR_UTC = 16
FRIDAY_FLATTEN_HOUR_UTC = 20
SUNDAY_REOPEN_HOUR_UTC = 23

_FRIDAY = 4
_SATURDAY = 5
_SUNDAY = 6


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(now_utc) -> datetime:
    if not isinstance(now_utc, datetime) or now_utc.utcoffset() is None:
        raise ValueError("now_utc must be a timezone-aware datetime")
    return now_utc.astimezone(timezone.utc)


def new_entries_allowed(now_utc) -> bool:
    """False from Friday 16:00 UTC until Sunday 23:00 UTC."""
    now = _as_utc(now_utc)
    day = now.weekday()
    if day == _FRIDAY:
        return now.hour < FRIDAY_ENTRY_CUTOFF_HOUR_UTC
    if day == _SATURDAY:
        return False
    if day == _SUNDAY:
        return now.hour >= SUNDAY_REOPEN_HOUR_UTC
    return True


def must_flatten_for_weekend(now_utc) -> bool:
    """True on Friday from 20:00 UTC, while the market can still fill."""
    now = _as_utc(now_utc)
    return now.weekday() == _FRIDAY and now.hour >= FRIDAY_FLATTEN_HOUR_UTC
