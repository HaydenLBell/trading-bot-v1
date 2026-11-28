"""Exchange trading sessions (via the maintained ``exchange_calendars`` library)."""

from __future__ import annotations

import datetime as dt
from functools import lru_cache

import pandas as pd

# exchange_calendars defaults to only ~20 years of history; our data goes back further.
_CALENDAR_START = "1990-01-01"


@lru_cache(maxsize=4)
def _calendar(name: str):  # type: ignore[no-untyped-def]
    import exchange_calendars as xc

    return xc.get_calendar(name, start=_CALENDAR_START)


def sessions(calendar_name: str, start: dt.date, end: dt.date) -> pd.DatetimeIndex:
    """Trading sessions from ``start`` to ``end`` inclusive, as tz-naive dates named ``date``."""
    calendar = _calendar(calendar_name)
    first = max(pd.Timestamp(start), calendar.first_session)
    last = min(pd.Timestamp(end), calendar.last_session)
    if first > last:
        return pd.DatetimeIndex([], name="date")
    result = pd.DatetimeIndex(calendar.sessions_in_range(first, last))
    if result.tz is not None:
        result = result.tz_localize(None)
    result.name = "date"
    return result
