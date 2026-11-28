"""The data source interface. Everything above this layer is source-agnostic."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Protocol

import pandas as pd

PRICE_COLUMNS = ("open", "high", "low", "close")
BAR_COLUMNS = (*PRICE_COLUMNS, "volume")


@dataclass(frozen=True)
class RawHistory:
    """Daily history exactly as a source reported it, before any cleaning.

    - ``prices``: index is a tz-naive ``DatetimeIndex`` of exchange dates named
      ``date``; columns are ``BAR_COLUMNS``; prices are in ``currency`` units.
    - ``dividends``: per-share amounts on ex-dates, in the source's units.
    - ``splits``: split ratios on effective dates (empty for most ETFs).
    """

    ticker: str
    currency: str  # as reported, e.g. "GBp" (pence) or "GBP" (pounds)
    prices: pd.DataFrame
    dividends: pd.Series
    splits: pd.Series


class DataSource(Protocol):
    """Anything that can supply daily history for a ticker."""

    name: str

    def fetch(self, ticker: str, start: dt.date, end: dt.date | None) -> RawHistory:
        """Return daily history from ``start`` to ``end`` inclusive (``None`` = latest)."""
        ...


def empty_event_series() -> pd.Series:
    """An empty dividends/splits series with the right index type."""
    return pd.Series([], index=pd.DatetimeIndex([], name="date"), dtype="float64", name="amount")
