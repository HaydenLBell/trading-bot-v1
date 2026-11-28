"""Yahoo Finance daily data via ``yfinance``.

``yfinance`` is free but unofficial: Yahoo can rate-limit or change things
without notice. That is why data is downloaded once into the local cache and
tests never use the network.

Note on adjustment: we request ``auto_adjust=False`` so ``close`` is the price
that actually traded (Yahoo still adjusts it for splits, which are rare for
ETFs; the validator warns if one appears). Dividends come back as a separate
column and are kept separately.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pandas as pd

from tradebot.data.source import BAR_COLUMNS, RawHistory
from tradebot.errors import DataError

_YAHOO_COLUMNS = {
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Volume": "volume",
}


def normalise_yahoo_frame(ticker: str, frame: pd.DataFrame, metadata: dict[str, Any]) -> RawHistory:
    """Turn a ``yfinance`` history frame into a ``RawHistory``.

    Kept separate from the network call so it can be tested offline.
    """
    if frame.empty:
        raise DataError("Yahoo returned no data for " + ticker + " (is the ticker right?)")
    currency = metadata.get("currency")
    if not currency:
        raise DataError("Yahoo did not report a currency for " + ticker)

    missing = [name for name in _YAHOO_COLUMNS if name not in frame.columns]
    if missing:
        raise DataError("Yahoo data for " + ticker + " is missing columns: " + ", ".join(missing))

    # Yahoo timestamps daily bars at midnight exchange time; keep just the date.
    index = pd.DatetimeIndex(frame.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    dates = index.normalize()
    dates.name = "date"

    prices = frame[list(_YAHOO_COLUMNS)].rename(columns=_YAHOO_COLUMNS)
    prices.index = dates
    prices = prices[list(BAR_COLUMNS)].astype("float64")

    dividends = _event_column(frame, "Dividends", dates)
    splits = _event_column(frame, "Stock Splits", dates)
    return RawHistory(ticker, str(currency), prices, dividends, splits)


def _event_column(frame: pd.DataFrame, column: str, dates: pd.DatetimeIndex) -> pd.Series:
    if column not in frame.columns:
        values = pd.Series(0.0, index=dates)
    else:
        values = pd.Series(frame[column].to_numpy(dtype="float64"), index=dates)
    values = values[values != 0.0]
    values.name = "amount"
    values.index.name = "date"
    return values


class YahooSource:
    """``DataSource`` backed by Yahoo Finance."""

    name = "yahoo"

    def fetch(self, ticker: str, start: dt.date, end: dt.date | None) -> RawHistory:
        import yfinance as yf  # imported here so the rest of the system never needs it

        # yfinance's end date is exclusive; ours is inclusive.
        end_exclusive = None if end is None else end + dt.timedelta(days=1)
        handle = yf.Ticker(ticker)
        try:
            frame = handle.history(
                start=start.isoformat(),
                end=None if end_exclusive is None else end_exclusive.isoformat(),
                interval="1d",
                actions=True,
                auto_adjust=False,
                repair=False,  # we do our own, logged, repairs in validate.py
                raise_errors=True,
            )
            metadata = handle.history_metadata
        except Exception as exc:  # yfinance raises many exception types
            raise DataError("download failed for " + ticker + ": " + str(exc)) from exc
        return normalise_yahoo_frame(ticker, frame, metadata)
